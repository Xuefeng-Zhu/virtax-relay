import copy
import hashlib
import hmac
import threading
import time

from fastapi import HTTPException

from .catalog_source import digest
from .form_broker import FormGate


class Gate(FormGate):
    def __init__(self, service, pair, permit, projects):
        super().__init__(service)
        self.agents = pair
        if pair.check() is not True:
            raise ValueError("pair check failed")
        if not isinstance(permit, str) or len(permit) < 32:
            raise ValueError("permit must be a string of length >= 32")
        self._expected = hashlib.sha256(permit.encode()).digest()
        self._until = time.monotonic() + 1800
        self._spent = False
        self._mu = threading.RLock()
        if not 1 <= len(projects) <= 10:
            raise ValueError("projects must contain 1..10 items")
        self.projects = {}
        for p in projects:
            key = digest(p)
            if key in self.projects:
                raise ValueError("duplicate project")
            self.projects[key] = copy.deepcopy(p)

    def available(self) -> bool:
        return bool(not self._spent and time.monotonic() < self._until)

    def resolve(self, actor, source_ref):
        if (
            getattr(actor, "tenant", None) != "atlas"
            or getattr(actor, "role", None) != "owner"
            or not self.available()
            or source_ref not in self.projects
        ):
            raise HTTPException(403, "forbidden")
        return copy.deepcopy(self.projects[source_ref])

    def arm(self, actor, v, stream_id, supplied):
        try:
            with self._mu:
                if not isinstance(v, dict):
                    raise ValueError("forbidden")
                snapshot = self.resolve(actor, v["source_ref"])
                if not isinstance(v.get("snapshot"), dict) or snapshot != v["snapshot"]:
                    raise ValueError("forbidden")
                if v.get("field_id") != "publicNext":
                    raise ValueError("forbidden")
                if v.get("stage") != "approved":
                    raise ValueError("forbidden")
                if not v.get("approved_by"):
                    raise ValueError("forbidden")
                if self.agents.public() != v.get("agents"):
                    raise ValueError("forbidden")
                if not self.agents.check():
                    raise ValueError("forbidden")
                if not isinstance(supplied, str):
                    raise ValueError("forbidden")
                if not hmac.compare_digest(self._expected, hashlib.sha256(supplied.encode()).digest()):
                    raise ValueError("forbidden")
                self._spent = True
                return super().authorize(stream_id, v["digest"])
        except Exception:
            raise HTTPException(403, "forbidden")

    def authorize(self, *args, **kwargs):
        raise HTTPException(403, "forbidden")


def offer(service, actor):
    gate = getattr(service, "app_gate", None)
    if (
        not isinstance(gate, Gate)
        or getattr(actor, "tenant", None) != "atlas"
        or getattr(actor, "role", None) != "owner"
    ):
        return {}
    return {
        "next_flow": {
            "available": gate.available(),
            "projects": [
                {
                    "repo": p["repo"],
                    "revision": p["revision"],
                    "branch": p["branch"],
                    "root": p["root"],
                    "next": p["next"],
                    "source_ref": source_ref,
                    "paths": p["editable"],
                    "lock": p["lock"],
                    "files": len(p["files"]),
                    "license": "MIT",
                }
                for source_ref, p in gate.projects.items()
            ],
        }
    }
