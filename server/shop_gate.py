"""One-shot, permit-gated authorization gate for the shop auto form.

A single FormGate subclass that arms exactly once per permit, only when the
presented snapshot, field, stage, approver and agent pair all match, and only
while the monotonic deadline is still valid. The permit itself is never stored
in cleartext -- only its SHA-256 digest and an absolute monotonic deadline.
"""

import hashlib
import hmac
import threading
import time

import fastapi

from . import shop_auto
from .catalog_source import digest
from .form_broker import FormGate

_PERMIT_TTL_SECONDS = 1800.0
_DENY_MESSAGE = "A valid one-use local permit is required"


def _deny() -> None:
    raise fastapi.HTTPException(403, _DENY_MESSAGE)


class OneShot(FormGate):
    """FormGate that authorizes a single shopAuto transaction per permit."""

    def __init__(self, service, pair, permit: str):
        super().__init__(service)
        if not pair.check():
            raise ValueError("invalid agent pair")
        self.agents = pair
        self.auto = shop_auto.snapshot()
        if not isinstance(permit, str) or len(permit) < 32:
            raise ValueError("permit must be a string of at least 32 characters")
        self.__permit_digest = hashlib.sha256(permit.encode("utf-8")).hexdigest()
        self.__deadline = time.monotonic() + _PERMIT_TTL_SECONDS
        self.__spent = False
        self.__lock = threading.Lock()

    def arm(self, stream_id, v, supplied: str):
        """Arm the underlying FormGate once, if every condition holds."""
        with self.__lock:
            if self.__spent or time.monotonic() >= self.__deadline:
                _deny()
            if not supplied:
                _deny()
            if self.auto != v.get("snapshot"):
                _deny()
            if v.get("field_id") != "shopAuto":
                _deny()
            if not v.get("approved_by"):
                _deny()
            if v.get("stage") != "approved":
                _deny()
            if v.get("agents") != self.agents.public():
                _deny()
            if not self.agents.check():
                _deny()
            supplied_digest = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(supplied_digest, self.__permit_digest):
                _deny()
            # Irrevocable spend: the permit is consumed even if the
            # transaction that follows fails for any reason.
            self.__spent = True
            return super().authorize(stream_id, v["digest"])

    def available(self) -> bool:
        """True while the permit is unspent and unexpired."""
        with self.__lock:
            return not self.__spent and time.monotonic() < self.__deadline

    def authorize(self, stream_id, digest):
        """Deny every authorization that did not come through arm()."""
        _deny()


def offer(service, actor):
    """Describe the shopAuto one-shot offering for the atlas owner."""
    gate = getattr(service, "app_gate", None)
    if not isinstance(gate, OneShot):
        return {}
    if getattr(actor, "tenant", None) != "atlas":
        return {}
    if getattr(actor, "role", None) != "owner":
        return {}
    return {
        "shop_auto": {
            "available": gate.available(),
            "source_ref": digest(gate.auto),
            "snapshot": gate.auto,
        }
    }
