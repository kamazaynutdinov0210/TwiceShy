"""Fault injection around any provider. Used by tests, the scoreboard and the Break-it screen.

faults (a dict, or a callable returning one per request) may contain:
  lose_reply: int            provider does the work, then the reply is lost (raises ProviderUnknown)
  timeout_before_send: int   request never reaches the provider (raises ProviderUnknown)
  rate_limit: int            provider answers 429 without doing anything
  reject: int                provider definitively refuses
  unexpected_error: int      an unclassified exception before sending
  lookup_down: bool          lookups cannot answer
  delay: float               seconds to sleep before each call
  late_reply: int            refunds only: the request is held back and reaches the provider late, after
                             the caller got no reply in time (raises ProviderUnknown). It lands late_after
                             seconds later (a timer), or, when late_after is None, just before the next
                             execute call on this provider. Messages are left alone: the outbox has no
                             idempotency keys, so a late message would be a second message whatever the
                             caller does.
Integer faults count down by one each time they fire.

Instead of a dict, faults may be a source object with fire(req, key) -> bool, flag(req, key) -> bool,
number(req, key) -> float and note(req, key, effect, **detail) (see twiceshy.switches.SandboxFaults:
per-visitor switches in the DB). With a dict, on_late(req, effect, detail) is told when a held request lands.
"""
import threading
import time
from dataclasses import dataclass

from .base import (ActionRequest, ProviderRateLimited, ProviderRejected, ProviderUnavailable,
                   ProviderUnknown)


@dataclass(frozen=True)
class Call:
    op: str
    intent_key: str


class FaultyProvider:
    def __init__(self, inner, faults, *, late_after: float | None = None, on_late=None):
        self.inner = inner
        self.name = inner.name
        self._faults = faults
        self._lock = threading.Lock()
        self.calls: list[Call] = []
        self.late_after = late_after
        self.on_late = on_late
        self.threads: list[threading.Thread] = []    # timers of held requests (late_after mode)
        self._held: list[tuple[ActionRequest, float]] = []   # (request, timeout), next-call mode

    def _get(self, req):
        if hasattr(self._faults, "fire"):
            return _SourceView(self._faults, req)
        return self._faults(req) if callable(self._faults) else self._faults

    def _fire(self, faults, key: str) -> bool:
        if isinstance(faults, _SourceView):
            return faults.fire(key)
        with self._lock:
            n = faults.get(key, 0)
            if n and n > 0:
                faults[key] = n - 1
                return True
        return False

    def execute(self, req: ActionRequest, timeout: float) -> str:
        self._land_held()
        faults = self._get(req)
        with self._lock:
            self.calls.append(Call("execute", req.intent_key))
        if faults.get("delay"):
            time.sleep(faults["delay"])
        if req.type == "refund" and self._fire(faults, "late_reply"):
            self._hold(req, timeout, faults)
            raise ProviderUnknown("injected: no reply in time; the request is still on its way to the provider")
        if self._fire(faults, "timeout_before_send"):
            raise ProviderUnknown("injected: timeout before the request was sent")
        if self._fire(faults, "unexpected_error"):
            raise RuntimeError("injected: unexpected error")
        if self._fire(faults, "rate_limit"):
            raise ProviderRateLimited("injected: 429 Too Many Requests", retry_after=0)
        if self._fire(faults, "reject"):
            raise ProviderRejected("injected: provider rejected the request")
        ref = self.inner.execute(req, timeout)
        if self._fire(faults, "lose_reply"):
            raise ProviderUnknown("injected: reply lost after the provider succeeded")
        return ref

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        faults = self._get(req)
        with self._lock:
            self.calls.append(Call("lookup", req.intent_key))
        if faults.get("lookup_down"):
            raise ProviderUnavailable("injected: provider lookup unavailable")
        return self.inner.lookup(req, timeout)

    def records(self, req: ActionRequest, timeout: float) -> list[str] | None:
        """None if the wrapped provider cannot list records (the audit then skips the action)."""
        inner = getattr(self.inner, "records", None)
        if inner is None:
            return None
        faults = self._get(req)
        with self._lock:
            self.calls.append(Call("records", req.intent_key))
        if faults.get("lookup_down"):
            raise ProviderUnavailable("injected: provider lookup unavailable")
        return inner(req, timeout)

    # ------------------------------------------------------------------ late_reply

    def _hold(self, req: ActionRequest, timeout: float, faults) -> None:
        if self.late_after is None:
            with self._lock:
                self._held.append((req, timeout))
            return
        t = threading.Thread(target=self._land_later, args=(req, timeout, faults), daemon=True,
                             name=f"late-{req.intent_key[:8]}")
        self.threads.append(t)
        t.start()

    def _land_later(self, req, timeout, faults) -> None:
        time.sleep(self.late_after)
        self._land(req, timeout, faults, f"{self.late_after:g} s late")

    def _land_held(self) -> None:
        with self._lock:
            held, self._held = self._held, []
        for req, timeout in held:
            self._land(req, timeout, self._get(req), "late, just before the next request to it")

    def _land(self, req, timeout, faults, when: str) -> None:
        """The held request reaches the provider. Its answer goes nowhere: the caller stopped waiting."""
        with self._lock:
            self.calls.append(Call("late", req.intent_key))
        try:
            self.inner.execute(req, timeout)
            outcome = "the provider accepted it"
        except Exception as e:
            outcome = f"the provider refused it ({type(e).__name__}: {e})"
        records = None
        try:
            records = len(self.inner.records(req, timeout)) if hasattr(self.inner, "records") else None
        except Exception:
            pass
        effect = f"the held {req.type} request reached the provider {when}; {outcome}"
        if records is not None:
            effect += f"; the provider holds {records} {req.type}{'s' if records != 1 else ''} for this idempotency key"
        detail = {"late_arrival": True, "provider_records": records}
        if isinstance(faults, _SourceView) and hasattr(faults.source, "note"):
            faults.source.note(req, "late_reply", effect, **detail)
        elif self.on_late is not None:
            self.on_late(req, effect, detail)


class _SourceView:
    """Adapts a fault source object to the dict-style reads used above."""

    def __init__(self, source, req):
        self.source, self.req = source, req

    def fire(self, key: str) -> bool:
        return self.source.fire(self.req, key)

    def get(self, key: str, default=None):
        if key == "delay":
            return self.source.number(self.req, key) or default
        return self.source.flag(self.req, key) or default
