import hashlib, importlib.metadata, json, re
from datetime import timedelta
from typing import Any

from fastapi import HTTPException

_VERSION = "0.1.25"
_SLOTS = ("A1", "B1", "B2")
_STATES = frozenset({"ready", "busy", "disconnected", "revoked", "unsupported"})
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ARGV = ["/opt/relay/bin/static-check"]


class Lane:

    def __init__(self, client: Any, tenant: str, pool: str, worker: str, generation: int,
                 grant: str, image: str, machines: dict, authorize: Any) -> None:
        self._client = client
        self.tenant, self.pool, self.worker, self.grant = tenant, pool, worker, grant
        for name, value in (("tenant", tenant), ("pool", pool), ("worker", worker), ("grant", grant)):
            if not (isinstance(value, str) and _SLUG.fullmatch(value)):
                raise ValueError(f"invalid {name}")
        if not (isinstance(generation, int) and not isinstance(generation, bool) and generation > 0):
            raise ValueError("invalid generation")
        self.generation = generation
        if not (isinstance(image, str) and _SHA256.fullmatch(image)):
            raise ValueError("invalid image")
        self.image = image
        if not (isinstance(machines, dict) and set(machines) == set(_SLOTS)):
            raise ValueError("machines must map exactly A1, B1, B2")
        ids = [machines[s] for s in _SLOTS]
        if not (all(isinstance(i, str) and i for i in ids) and len(set(ids)) == 3):
            raise ValueError("machine ids must be distinct non-empty strings")
        self._machines = dict(zip(_SLOTS, ids))
        if not callable(authorize):
            raise ValueError("authorize must be callable")
        self._authorize = authorize

    def pin(self) -> dict:
        canonical = json.dumps(self._machines, sort_keys=True, separators=(",", ":"))
        return {"kind": "virtax", "pool": self.pool, "worker": self.worker, "generation": self.generation,
                "grant": self.grant, "image": self.image, "allocation": hashlib.sha256(canonical.encode()).hexdigest()}

    def _authorization(self) -> str:
        try:
            state = self._authorize()
        except Exception:
            return "disconnected"
        return state if isinstance(state,str) and state in _STATES else "unsupported"

    def status(self) -> str:
        try:
            if importlib.metadata.version("virtax") != _VERSION:
                return "unsupported"
        except Exception:
            return "unsupported"
        state = self._authorization()
        if state != "ready":
            return state
        from .native import _boot, _running
        disks: set = set()
        for slot, machine_id in self._machines.items():
            try:
                vm = self._client.machine.get(machine_id)
            except Exception:
                return "disconnected"
            try:
                _running(vm)
            except Exception:
                return "busy"
            try:
                disk = _boot(vm)
            except Exception:
                return "unsupported"
            labels = getattr(vm, "labels", None)
            labels = labels if isinstance(labels, dict) else {}
            expected = {
                "relay-pool": self.pool,
                "relay-slot": slot,
                "relay-image": self.image,
                "relay-grant": self.grant,
                "relay-tenant": self.tenant,
                "relay-generation": str(self.generation),
            }

            if (getattr(vm, "id", None) != machine_id or getattr(vm, "on", None) != self.worker
                    or not isinstance(disk, str) or disk in disks
                    or any(labels.get(k) != v for k, v in expected.items())):
                return "unsupported"
            disks.add(disk)
        return "ready"

    def require(self, pin: Any) -> None:
        if not isinstance(pin, dict) or pin != self.pin():
            raise HTTPException(409, "lane pin mismatch")
        if self.status() != "ready":
            raise HTTPException(409, "lane not ready")

    def open(self, pin: Any, step: str) -> Any:
        self.require(pin)
        if step not in self._machines:
            raise HTTPException(409, "invalid step")
        return self._client.inside.exec(self._machines[step], list(_ARGV),
                                        user="relay", timeout=timedelta(seconds=420))


def configure(service, lane):
    if not isinstance(lane, Lane) or lane.tenant != "atlas":
        raise HTTPException(409, "invalid binding")
    if getattr(service, "task_lane", None) is not None or getattr(service, "_started", False):
        raise HTTPException(409, "invalid binding")
    service.task_lane = lane
    return lane
