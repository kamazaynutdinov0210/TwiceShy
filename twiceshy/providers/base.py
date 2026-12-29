"""Provider interface. Providers are the only code that touches the outside world, and only the
executor calls them. Each provider must offer a way to ask "did this intent already happen?"."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ActionRequest:
    action_id: str
    sandbox_id: str
    type: str
    intent_key: str
    amount_minor: int | None
    currency: str | None
    payload: dict

    @classmethod
    def from_action(cls, a: dict) -> "ActionRequest":
        return cls(action_id=str(a["id"]), sandbox_id=str(a["sandbox_id"]), type=a["type"],
                   intent_key=a["intent_key"], amount_minor=a["amount_minor"],
                   currency=a["currency"], payload=a["payload"])


class ProviderUnknown(Exception):
    """We do not know whether the change happened (timeout, dropped connection, 5xx)."""


class ProviderRateLimited(Exception):
    """The provider refused before doing anything (429). Safe to retry later with the same key."""

    def __init__(self, message: str = "rate limited", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderRejected(Exception):
    """The provider definitely did not and will not do this (validation error, over-refund)."""


class ProviderUnavailable(Exception):
    """A lookup could not answer. We still do not know."""


class ProviderMismatch(ProviderUnavailable):
    """The provider holds a record for this intent key, but not the change we asked for: another amount or
    currency, or a refund that failed or was canceled. Asking again gives the same answer and sending again
    is not safe, so a person decides."""


class Provider(Protocol):
    name: str

    def execute(self, req: ActionRequest, timeout: float) -> str:
        """Perform the change. Returns the provider's reference id."""

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        """Find the change by intent key. Returns its reference, or None if confirmed absent.
        Raises ProviderUnavailable if it cannot tell, and ProviderMismatch if the record it finds is not
        the change we asked for."""

    def records(self, req: ActionRequest, timeout: float) -> list[str]:
        """Every record the provider holds for this intent key (not refunds that failed or were canceled).
        Used by the duplicate audit after success: more than one means the change happened more than once.
        Raises ProviderUnavailable if it cannot tell."""
