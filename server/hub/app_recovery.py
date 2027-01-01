"""Application-only production recovery on the existing host and data volumes."""

from subprocess import SubprocessError

from ..hub_host import HostingError
from ..hub_recovery import RecoveryError
from .identity import Problem, require
from .runtime import _deployed, _manifest

RUNTIME_FAILURES = (HostingError, OSError, SubprocessError)


def observe(runtime, manifest, scope):
    """Read the active service set again on both dispatch and lost-reply lookup."""
    require(tuple(runtime.scope) == scope)
    try:
        target = runtime.target(manifest)
        require(runtime.read_route() == target)
        actual = runtime.inspect(manifest)
        require(
            _deployed(actual, manifest)
            and actual["target"] == target == runtime.read_route()
            and tuple(runtime.scope) == scope
        )
    except (*RUNTIME_FAILURES, Problem, KeyError, ValueError):
        return None
    pid, eid, gen = scope
    return dict(actual, project_id=pid, environment_id=eid, generation=gen, revision_id=manifest["id"])


class ApplicationBackend:
    """One operation, one pinned source and destination. Never provision or migrate."""

    def __init__(self, database, runtime_for, op, policy, guard):
        self.scope = (op["project_id"], op["environment_id"])
        self.binding = (*self.scope, op["generation"])
        self.guard = guard
        self.rid = policy["revision_id"]
        self.action = policy["action"]
        self.operation = op["id"]
        with database.connect() as db:
            self.service = require(
                db.execute(
                    """SELECT s.name FROM hub_incident i JOIN hub_service s
                ON s.id=i.service_id AND s.project_id=i.project_id
                WHERE i.id=%s AND i.project_id=%s AND i.environment_id=%s
                AND i.incident_version=%s AND i.status<>'closed'""",
                    (op["intent"]["incident_id"], *self.scope, op["intent"]["revision_id"]),
                ).fetchone()
            )["name"]
            self.old = _manifest(db, self.scope[0], op["intent"]["revision_id"])
            self.new = _manifest(db, self.scope[0], self.rid)
        self.runtime = runtime_for(self.binding)
        require(tuple(self.runtime.scope) == self.binding)
        self.source = self.runtime.target(self.old)
        self.target = self.runtime.target(self.new)
        self.actual = None
        self.alert = None
        self.declared = policy.get("formats")

    def current_host(self):
        return self.runtime.recovery_host()

    def current_machine(self):
        return self.runtime.current_machine()

    def _check(self, op, target):
        self.guard()
        require(
            op.operation_id == self.operation
            and (op.project_id, op.environment_id, op.generation) == self.binding
            and tuple(self.runtime.scope) == self.binding
            and self.runtime.read_route() == target
        )

    def formats(self):
        allowed = ("api",) if self.action == "rollback" else ("api", "web", "worker", "cron")
        if self.service not in allowed:
            return {}
        changed = {
            key
            for key in self.old["services"].keys() | self.new["services"].keys()
            if self.old["services"].get(key) != self.new["services"].get(key)
        }
        if changed != ({"api"} if self.action == "rollback" else set()):
            return {}
        try:
            live = self.runtime.recovery_formats(self.old, self.new)
        except RUNTIME_FAILURES:
            return {}
        return live if live == self.declared else {}

    def healthy(self, revision_id):
        if revision_id != self.rid or self.action != "rollback":
            return False
        self.guard()
        rt = self.runtime
        require(tuple(rt.scope) == self.binding)
        try:
            if rt.read_route() != self.source:
                return False
            # prepare() is for deployments and can run migrations.
            rt.start(self.new, "api")
            rt.health(self.new)
            return True
        except RUNTIME_FAILURES:
            return False

    def application_only(self, op, action, revision_id):
        require(action == self.action and revision_id == self.rid)
        rt = self.runtime
        self._check(op, self.source)
        try:
            if action == "restart":
                before = rt.started(self.service)
                self._check(op, self.source)
                rt.restart(self.service)
                if rt.started(self.service) == before:
                    return
            else:
                # Drain active API writes, then recheck the actual pending formats.
                # The gateway must reject an expired or replaced pause at the switch.
                deadline = rt.pause_recovery(self.source)
                if not deadline or not self.formats():
                    return
                self._check(op, self.source)
                rt.switch(self.source, self.target, deadline=deadline)
            self._check(op, self.target)
            self.actual = observe(rt, self.new, self.binding)
            if self.actual and action == "rollback":
                self._check(op, self.target)
                rt.discard(self.source)
        except RUNTIME_FAILURES:
            self.actual = None

    def business(self, revision_id):
        return self.actual is not None and self.rid == revision_id

    def halt(self, op):
        self.guard()
        require(tuple(self.runtime.scope) == self.binding and op.operation_id == self.operation)
        try:
            route = self.runtime.read_route()
            if route not in (self.source, self.target):
                raise RecoveryError("Unexpected application route")
            self.runtime.hold(route)
        except RUNTIME_FAILURES as exc:
            raise RecoveryError("Application hold unconfirmed") from exc

    def notify(self, reason):
        # The driver persists this with the incident in the same transaction.
        self.alert = reason
