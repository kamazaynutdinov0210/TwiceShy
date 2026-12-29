"""Stripe TEST-MODE refund provider (raw HTTP, form-encoded, per https://docs.stripe.com/api/refunds).

Status: tested against mocked Stripe responses only. It has NOT been run against real Stripe; the
README says so until the owner runs it with their own test key.

  * Refuses any key that does not start with sk_test_ or rk_test_.
  * The intent key is sent as the Idempotency-Key header AND as metadata[intent_key], so a lost
    reply can be found later by listing the charge's refunds.
  * 429 and 409 (a concurrent request with the same idempotency key) mean "nothing happened yet,
    try again later with the same key". 5xx, timeouts and dropped connections mean "unknown":
    the executor reconciles before trying again.
  * A refund counts as done only if its amount and currency are the ones we asked for and Stripe has not
    marked it failed or canceled. Stripe may still be processing it (pending): that is accepted, not settled.
    A refund that fails later than the duplicate audit is not noticed, because there is no webhook."""
import httpx

from ..config import STRIPE_TEST_PREFIXES, ConfigError
from .base import (ActionRequest, ProviderMismatch, ProviderRateLimited, ProviderRejected,
                   ProviderUnavailable, ProviderUnknown)

STRIPE_API = "https://api.stripe.com"
STRIPE_VERSION = "2026-12-16.endive"
NOT_REFUNDED = ("failed", "canceled")     # refund statuses that mean the customer did not get the money


class StripeRefundProvider:
    name = "stripe-test"

    def __init__(self, secret_key: str | None, *, transport: httpx.BaseTransport | None = None,
                 max_pages: int = 10):
        if not secret_key or not secret_key.startswith(STRIPE_TEST_PREFIXES):
            raise ConfigError("Stripe provider needs a test-mode key (sk_test_ or rk_test_)")
        self.max_pages = max_pages
        self.http = httpx.Client(base_url=STRIPE_API, auth=(secret_key, ""), transport=transport,
                                 headers={"Stripe-Version": STRIPE_VERSION})

    @staticmethod
    def _target(payment_ref: str) -> dict:
        return {"payment_intent": payment_ref} if payment_ref.startswith("pi_") else {"charge": payment_ref}

    def execute(self, req: ActionRequest, timeout: float) -> str:
        form = {**self._target(req.payload["payment_ref"]), "amount": str(req.amount_minor),
                "reason": "requested_by_customer", "metadata[intent_key]": req.intent_key,
                "metadata[action_id]": req.action_id}
        try:
            r = self.http.post("/v1/refunds", data=form, timeout=timeout,
                               headers={"Idempotency-Key": req.intent_key})
        except httpx.TimeoutException as e:
            raise ProviderUnknown("Stripe timed out") from e
        except httpx.HTTPError as e:
            raise ProviderUnknown(f"Stripe connection error: {type(e).__name__}") from e
        if r.status_code == 200:
            refund = r.json()
            if refund.get("status") in NOT_REFUNDED:
                raise ProviderRejected(f"Stripe refund {refund['id']} is {refund['status']}: no money was refunded")
            wrong = _mismatch(refund, req)
            if wrong:   # never expected. Not taken as done: the executor looks it up, and a person decides
                raise ProviderUnknown(f"Stripe answered with refund {refund['id']}, but {wrong}")
            return refund["id"]
        err = _error(r)
        if r.status_code in (429, 409):
            retry = r.headers.get("Retry-After")
            raise ProviderRateLimited(f"Stripe {r.status_code}: {err}",
                                      retry_after=float(retry) if retry and retry.isdigit() else None)
        if r.status_code >= 500:
            raise ProviderUnknown(f"Stripe {r.status_code}: {err}")
        # 400 invalid request / idempotency_error, 401, 402, 403, 404: Stripe definitely did not refund.
        raise ProviderRejected(f"Stripe {r.status_code}: {err}")

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        bad = None
        for refund in self._matching(req, timeout):
            wrong = _mismatch(refund, req)
            if wrong is None:
                return refund["id"]  # the first good match is enough: stop paging
            bad = bad or f"Stripe holds refund {refund['id']} for this intent key, but {wrong}"
        if bad:
            raise ProviderMismatch(bad)
        return None

    def records(self, req: ActionRequest, timeout: float) -> list[str]:
        return [r["id"] for r in self._matching(req, timeout) if r.get("status") not in NOT_REFUNDED]

    def _matching(self, req: ActionRequest, timeout: float):
        """Refunds on the charge whose metadata carries this intent key, page by page."""
        params = {**self._target(req.payload["payment_ref"]), "limit": "100"}
        for _ in range(self.max_pages):
            try:
                r = self.http.get("/v1/refunds", params=params, timeout=timeout)
            except httpx.HTTPError as e:
                raise ProviderUnavailable(f"Stripe lookup failed: {type(e).__name__}") from e
            if r.status_code != 200:
                raise ProviderUnavailable(f"Stripe lookup {r.status_code}: {_error(r)}")
            page = r.json()
            for refund in page.get("data", []):
                if (refund.get("metadata") or {}).get("intent_key") == req.intent_key:
                    yield refund
            if not page.get("has_more") or not page.get("data"):
                return
            params["starting_after"] = page["data"][-1]["id"]
        raise ProviderUnavailable("too many refunds to search")


def _mismatch(refund: dict, req: ActionRequest) -> str | None:
    """Why this refund is not the one we asked for, or None if it is."""
    if refund.get("status") in NOT_REFUNDED:
        return f"its status is {refund['status']}"
    got = (refund.get("amount"), str(refund.get("currency")).upper())
    if got != (req.amount_minor, req.currency):
        return f"it is for {got[0]} {got[1]}, not {req.amount_minor} {req.currency}"
    return None


def _error(r: httpx.Response) -> str:
    try:
        e = r.json().get("error", {})
        return f"{e.get('type', '')}/{e.get('code', '')}: {str(e.get('message', ''))[:150]}"
    except ValueError:
        return "no error body"
