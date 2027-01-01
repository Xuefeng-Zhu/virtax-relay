"""Policy for reconciling compensating writes from a transactional outbox."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

_DIGEST = re.compile(r"[0-9a-f]{64}")
_STATES = ("pending", "checking", "unknown", "completed")


@dataclass(frozen=True)
class Decision:
    action: str
    state: str
    receipt: dict | None = None


def next_effect(
    *,
    expected_scope: str,
    approved_scope: str,
    active: bool,
    state: str,
    key: str,
    receipt: dict | None = None,
) -> Decision:
    """Decide the next effect for one outbox row without performing any I/O.

    The caller owns all PostgreSQL transactions. It must lock the row (for
    example with SELECT ... FOR UPDATE) or use a compare-and-set on its state,
    and evaluate current ownership in that same transaction. For a "send"
    decision it must persist "checking" and COMMIT before the external write.
    If that commit fails or its outcome is unclear, it must not send. A crash
    after the commit leaves "checking", which only permits a lookup.

    Invalid scope, owner flag, state or key values raise ValueError. A receipt
    is untrusted data and an invalid one yields "hold" instead of raising.
    Completed rows always yield "done", whatever the current authorization.
    """
    if not isinstance(expected_scope, str):
        raise ValueError("expected_scope must be a string")
    for name, value in (("approved_scope", approved_scope), ("key", key)):
        if not isinstance(value, str) or not _DIGEST.fullmatch(value):
            raise ValueError(f"{name} must be a lower-case 64-hex digest")
    if type(active) is not bool:
        raise ValueError("active must be a bool")
    if not isinstance(state, str) or state not in _STATES:
        raise ValueError("unknown persisted state")
    if state == "completed":
        return Decision("done", state)
    if not active or expected_scope != approved_scope:
        return Decision("hold", state)
    if state == "pending":
        return Decision("send", "checking") if receipt is None else Decision("hold", state)
    if receipt is None:
        return Decision("lookup", state)
    if (
        isinstance(receipt, dict)
        and isinstance(receipt.get("key"), str)
        and receipt["key"] == key
        and receipt.get("applied") is True
    ):
        return Decision("done", "completed", {"key": key, "applied": True})
    return Decision("hold", "unknown")


def reconcile_batch(
    items: Iterable[dict],
    lookup: Callable[[str], dict | None],
    save: Callable[[str, str, dict | None], None],
    still_authorized: Callable[[], bool],
) -> bool:
    """Reconcile attempted rows by lookup only and never send a write.

    Return True only if every row is completed or was settled by this call.
    A timeout, connection error or missing receipt saves "unknown" and stops.

    The caller owns the transaction. save() must not commit independently of
    it. still_authorized() and save() must observe and update locked or
    version-checked rows, so that ownership cannot change between the two.
    The save callback should reject a stale update that would overwrite a
    completed row. Unexpected exceptions propagate so the caller can roll back.
    """
    settled = True
    for item in items:
        try:
            fields = {name: item[name] for name in ("expected_scope", "approved_scope", "state", "key")}
        except (KeyError, TypeError) as error:
            raise ValueError("malformed outbox item") from error
        decision = next_effect(**fields, active=still_authorized())
        if decision.action == "done":
            continue
        if decision.action != "lookup":
            settled = False
            continue
        try:
            receipt = lookup(fields["key"])
        except (TimeoutError, ConnectionError):
            receipt = None
        active = still_authorized()
        result = next_effect(**fields, active=active, receipt=receipt)
        if not active:
            return False
        if receipt is None:
            save(fields["key"], "unknown", None)
            return False
        save(fields["key"], result.state, result.receipt)
        settled = settled and result.state == "completed"
    return settled
