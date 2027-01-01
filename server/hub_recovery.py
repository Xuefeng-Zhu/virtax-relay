"""Single-environment recovery and release policy. All destination writes use a fenced backend."""

import copy
from concurrent.futures import ThreadPoolExecutor

from .hub_build import digest
from .hub_protection import ProtectionError, reconcile_orders, redis_gap, require_sync

CHANNELS = ("storage", "queue", "route", "external")
FORMATS = {"migration", "queue", "data"}


class RecoveryError(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise RecoveryError(message)


def compatible(formats):
    """An application-only fallback requires evidence for every live data format."""
    return (
        isinstance(formats, dict)
        and formats.keys() == FORMATS
        and all(
            isinstance(pair, list)
            and len(pair) == 2
            and isinstance(pair[0], str)
            and pair[0].strip()
            and pair[0] == pair[1]
            for pair in formats.values()
        )
    )


def verify_takeover(ev):
    """Join externally acknowledged rows before and after promotion to the actual standby records."""
    old, new = ev["before"], ev["after"]
    receipts = ev["receipts"]
    require(len(receipts) >= 2 and ev["confirmed"], "Missing confirmation ledger")
    require(old["receiver"] != new["receiver"], "No replacement standby")
    for sync, receiver, timeline, end in (
        (old, ev["receiver"], ev["timeline"], receipts[-2]),
        (new, ev["replacement"], ev["timeline"] + 1, receipts[-1]),
    ):
        require_sync(
            sync, receiver=receiver, timeline=timeline, system_id=ev["system_id"], through=end["lsn"]
        )
    initial = reconcile_orders(
        receipts[:-1], ev["recovered"], confirmed=ev["confirmed"], unknown=ev["unknown"]
    )
    protected = reconcile_orders(
        receipts, ev["replica"], confirmed=[*ev["confirmed"], ev["first_write"]], unknown=ev["unknown"]
    )
    require(initial["unacknowledged"] == protected["unacknowledged"], "Uncertain transactions changed")
    redis = ev["redis"]
    require(redis["mode"] in ("cache", "persistent"), "Unknown Redis mode")
    if redis["mode"] == "cache":
        require(redis["expected"] == redis["observed"] and redis["expected"], "Invalid cache rebuild")
        report = {"mode": "cache", "rebuilt": len(redis["observed"])}
    else:
        report = redis_gap(**redis["observation"])
    return {"takeover": initial, "protected": protected, "redis": report}


def plan_response(severity):
    if severity == "P0":
        return [["capture", "recover"], ["investigate"]]
    if severity == "P1":
        return [["recover"], ["capture"], ["investigate"]]
    if severity in {"P2", "P3"}:
        return [["capture"], ["manual-review"]]
    return [["manual-review"]]


def respond(severity, *, capture, recover, enqueue):
    """Capture only the local evidence. Expensive investigation runs on its own nonblocking queue."""

    def attempt(callback):
        try:
            return callback()
        except Exception:
            return "manual-review"

    if severity == "P0":
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(attempt, capture)
        pool.shutdown(wait=False)
        recovery = attempt(recover)
        evidence = future.result() if future.done() else "pending"
    elif severity == "P1":
        recovery = attempt(recover)
        evidence = attempt(capture)
    else:
        evidence = attempt(capture) if severity in {"P2", "P3"} else "manual-review"
        return {"capture": evidence, "recovery": "manual-review", "investigation": "manual-review"}
    return {"capture": evidence, "recovery": recovery, "investigation": attempt(enqueue)}


class RecoveryCoordinator:
    """One trusted serialized ledger per environment, separate from durable destination fences."""

    def __init__(self, backend, *, state, guard, journal):
        self.backend, self.state = backend, state
        self.guard, self.journal = guard, journal
        state.setdefault("operations", {})
        state.setdefault("approvals", {})

    def _check(self, op, action, target, approval_id=None):
        require(
            op.actor_id
            and op.operation_id
            and op.lease
            and type(op.generation) is int
            and op.generation > 0
            and self.backend.scope == (op.project_id, op.environment_id)
            and self.state["generation"] == op.generation,
            "Wrong environment or generation",
        )
        require(self.guard(op, action, target, approval_id) is True, "Missing or expired authorization")

    def _begin(self, op, action, target, approval_id=None, *, extra=None):
        self._check(op, action, target, approval_id)
        identity = digest(
            [
                op.project_id,
                op.environment_id,
                op.generation,
                op.actor_id,
                action,
                target,
                approval_id,
                extra,
            ]
        )
        operations = self.state["operations"]
        if op.operation_id in operations:
            row = operations[op.operation_id]
            require(row["identity"] == identity, "Changed operation inputs")
            return row
        require(
            all("result" in entry for entry in operations.values()),
            "Prior write requires reconciliation",
        )
        if approval_id:
            require(approval_id not in self.state["approvals"], "Approval already used")
            self.state["approvals"][approval_id] = op.operation_id
        row = {"identity": identity, "action": action, "target": target}
        operations[op.operation_id] = row
        self.journal(op, "before:" + action, self.state)
        return row

    def _finish(self, op, row, status, **details):
        row["result"] = {"status": status, "generation": self.state["generation"], **details}
        self.journal(op, "after:" + row["action"], self.state)
        return copy.deepcopy(row["result"])

    def _hold(self, op, row, reason, *, halt=True):
        # Persist the terminal decision before even the alert transport can fail.
        self.state["phase"] = "held"
        self.state["alert"] = reason
        row["alert_pending"] = True
        result = self._finish(op, row, "manual-review", reason=reason)
        if halt:
            self._check(op, row["action"], row["target"], row.get("approval_id"))
            try:
                self.backend.halt(op)
                if row["action"] in ("fence", "takeover") and self.backend.writer() is not None:
                    row["halt_unconfirmed"] = True
            except (OSError, RecoveryError):
                row["halt_unconfirmed"] = True
        self._check(op, row["action"], row["target"], row.get("approval_id"))
        try:
            self.backend.notify(reason)
        except (OSError, RecoveryError):
            pass
        else:
            row["alert_pending"] = False
        self.journal(op, "hold", self.state)
        return result

    def _fenced(self, op, target):
        expected = {"old_host": self.state["host_id"], "generation": op.generation, "target": target}
        for channel in CHANNELS:
            receipt = self.backend.witness(channel)
            if (
                receipt != {**expected, "channel": channel, "blocked": True}
                or receipt["blocked"] is not True
                or type(receipt["generation"]) is not int
            ):
                return False
        return self.backend.capacity(target) is True

    def _isolated(self, op, target):
        try:
            return self._fenced(op, target) and self.backend.writer() is None
        except (OSError, RecoveryError):
            return False

    def fence(self, op, target_host):
        require(target_host and target_host != self.state["host_id"], "Separate takeover host required")
        row = self._begin(op, "fence", target_host)
        if "result" in row:
            return copy.deepcopy(row["result"])
        self._check(op, "fence", target_host)
        try:
            self.backend.halt(op)
        except OSError:
            return self._hold(op, row, "Writer halt unconfirmed")
        try:
            reserved = self.backend.capacity(target_host)
        except (OSError, RecoveryError):
            reserved = False
        if reserved is not True:
            return self._hold(op, row, "No takeover capacity")
        for channel in CHANNELS:
            self._check(op, "fence", target_host)
            try:
                self.backend.block(op, channel, target_host)
            except (OSError, RecoveryError):
                return self._hold(op, row, "Isolation not confirmed")
        if not self._isolated(op, target_host):
            return self._hold(op, row, "Isolation not confirmed")
        self._check(op, "fence", target_host)
        self.state.update(phase="fenced", takeover_host=target_host)
        return self._finish(op, row, "fenced", target_host=target_host, channels=list(CHANNELS))

    def takeover(self, op, target_host, revision_id, evidence):
        require(
            self.state["phase"] == "fenced"
            and self.state.get("takeover_host") == target_host
            and self.state["revision_id"] == revision_id,
            "Takeover is not fenced for this approved revision",
        )
        row = self._begin(op, "takeover", revision_id, extra=target_host)
        if "result" in row:
            return copy.deepcopy(row["result"])
        dispatched = row.get("activation_requested", False)
        old = (op.generation, self.state["host_id"])
        try:
            report = verify_takeover(evidence)
            require(self.backend.healthy(revision_id) is True, "Business validation failed")
            require(self._fenced(op, target_host), "Expired reservation or fence")
            observed = self.backend.writer()
        except (RecoveryError, ProtectionError, KeyError, TypeError, ValueError, OSError):
            return self._hold(op, row, "Unverified protection or health", halt=not dispatched)
        if not dispatched:
            if observed is not None:
                return self._hold(op, row, "Unexpected active writer", halt=observed == old)
            # A restarted coordinator may only observe an earlier activation, never repeat it.
            row["activation_requested"] = True
            self.journal(op, "before:activate", self.state)
            if not self._isolated(op, target_host):
                return self._hold(op, row, "Isolation expired before activation")
            self._check(op, "takeover", revision_id)
            try:
                self.backend.activate(op, target_host, revision_id)
            except RecoveryError:
                return self._hold(op, row, "Activation refused", halt=False)
            except OSError:
                pass  # A lost reply may conceal a successful generation change.
            try:
                observed = self.backend.writer()
            except (OSError, RecoveryError):
                observed = None
        if observed != (op.generation + 1, target_host) or type(observed[0]) is not int:
            return self._hold(op, row, "Unconfirmed writer change", halt=observed == old)
        self._check(op, "takeover", revision_id)
        self.state.update(phase="active", generation=op.generation + 1, host_id=target_host)
        self.state.pop("takeover_host", None)
        self.state.pop("alert", None)
        return self._finish(op, row, "active", host_id=target_host, revision_id=revision_id, **report)

    def recover(self, op, action, revision_id, formats):
        require(action in ("restart", "rollback"), "Manual intervention required")
        require(self.state["phase"] == "active", "No active writer")
        if action == "restart":
            require(
                revision_id == self.state["revision_id"], "Restart cannot change application version"
            )
        row = self._begin(op, action, revision_id, extra=formats)
        if "result" in row:
            return copy.deepcopy(row["result"])
        if not compatible(formats) or (action == "rollback" and not self.backend.healthy(revision_id)):
            return self._hold(op, row, "Unknown migration, queue, data format or candidate health")
        self._check(op, action, revision_id)
        self.backend.application_only(op, action, revision_id)
        if not self.backend.business(revision_id):
            return self._hold(op, row, "Service recheck failed")
        self.state["revision_id"] = revision_id
        return self._finish(op, row, "recovered", revision_id=revision_id)

    def release(self, op, *, approval_id, source, target, formats):
        require(
            approval_id and source and target and source != target, "Specific release approval required"
        )
        require(self.state["phase"] == "active", "Writer is held")
        row = self._begin(op, "release", target, approval_id, extra=[source, formats])
        row["approval_id"] = approval_id
        if "result" in row:
            return copy.deepcopy(row["result"])
        current = self.backend.route()
        if current not in (source, target) or self.state["revision_id"] != source:
            return self._hold(op, row, "Unexpected live route or revision")
        if not compatible(formats):
            return self._finish(op, row, "rejected", route=current, reason="Incompatible formats")
        if current == source and not row.get("switch_requested"):
            if self.backend.healthy(target) is not True:
                return self._finish(op, row, "rejected", route=source, reason="Unhealthy candidate")
            row["switch_requested"] = True
            self.journal(op, "before:switch", self.state)
            self._check(op, "release", target, approval_id)
            try:
                self.backend.switch(op, source, target)
            except TimeoutError:
                pass
            current = self.backend.route()
        if not row.get("switch_requested"):
            return self._hold(op, row, "Unexpected route change outside the intent")
        if current == target:
            self._check(op, "release", target, approval_id)
            self.backend.drain(op, source)
            if self.backend.business(target) is True:
                self.state["revision_id"] = target
                return self._finish(op, row, "released", route=target)
            if self.backend.healthy(source) is not True:
                return self._hold(op, row, "No healthy fallback")
            self._check(op, "release", target, approval_id)
            self.backend.switch(op, target, source)
        if self.backend.route() == source and self.backend.business(source) is True:
            return self._finish(op, row, "retained", route=source)
        return self._hold(op, row, "No verified serving target")
