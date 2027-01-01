"""Project-scoped Point capture and child VM startup through a trusted Virtax adapter."""

from datetime import datetime

from . import development, monitor, retention
from .catalog import environment
from .identity import require
from .lifecycle import point, retain
from .monitor import investigation_receipt

ENV_KINDS = {
    "fork": {"task"},
    "resume": {"task"},
    "restore": {"task", "preview"},
    "preview": {"preview"},
    "preview_resume": {"preview"},
    "qa": {"qa"},
    "reproduce": {"integration"},
    "investigate": {"investigation"},
}
WORKLOADS = {"fork", "preview", "qa", "investigate", "reproduce"}
DISKS = {"boot", "postgres", "redis"}
# Workloads may run application code, so they cannot supply operator or platform fields.
OUTPUTS = {
    "fork": {"plan", "writes", "exploration", "live_preview"},
    "preview": {"url", "digest_candidate", "members_only"},
    "qa": {"report"},
    "reproduce": {"report"},
}


def _same(left, right):
    return isinstance(left, str) and bool(left) and left == right


class Points:
    def __init__(self, database, platform, workloads):
        self.database, self.platform, self.workloads = database, platform, workloads

    def _context(self, db, op):
        require(op["kind"] == "capture" or op["kind"] in ENV_KINDS)
        env = environment(db, op["project_id"], op["environment_id"], internal=True)
        require(env and _same(env["id"], op["environment_id"]) and env["generation"] == op["generation"])
        if op["kind"] == "capture":
            return env, None
        require(env["kind"] in ENV_KINDS[op["kind"]])
        snapshot = point(db, op["project_id"], op["intent"]["point_id"])
        require(snapshot and _same(snapshot["id"], op["intent"]["point_id"]))
        # Fails closed if the internal environment record has no source_point.
        require(
            _same(env.get("source_point"), snapshot["id"])
            and _same(env["revision_id"], snapshot["revision_id"])
        )
        return env, snapshot

    def _read(self, op):
        with self.database.connect() as db, db.transaction():
            return self._context(db, op)

    def _checkpoint(self, op, env, result):
        require(
            isinstance(result, dict)
            and _same(result.get("operation_id"), op["id"])
            and result.get("point_id")
        )
        manifest, at = result.get("manifest"), result.get("captured_at")
        require(isinstance(manifest, dict) and manifest.get("memory") and manifest.get("ready") is True)
        require(
            _same(manifest.get("environment_id"), op["environment_id"])
            and _same(manifest.get("revision_id"), env["revision_id"])
            and manifest.get("generation") == env["generation"]
        )
        require(isinstance(manifest.get("disks"), dict) and set(manifest["disks"]) == DISKS)
        require(isinstance(at, datetime) and at.utcoffset() is not None)
        return {
            "operation_id": op["id"],
            "point_id": result["point_id"],
            "manifest": manifest,
            "captured_at": at.isoformat(),
        }

    def _machine(self, op, env, result):
        require(isinstance(result, dict) and _same(result.get("operation_id"), op["id"]))
        require(
            _same(result.get("point_id"), op["intent"]["point_id"])
            and _same(result.get("environment_id"), op["environment_id"])
            and result.get("generation") == env["generation"]
        )
        require(
            result.get("ready") is True
            and result.get("isolated") is True
            and result.get("production_access") is False
            and result.get("machine_id")
        )
        return result["machine_id"]

    def _receipt(self, op, external_id, point_id, extra):
        return {
            **extra,
            "operation_id": op["id"],
            "digest": op["digest"],
            "generation": op["generation"],
            "external_id": external_id,
            "point_id": point_id,
        }

    def _captured(self, op, env, result):
        captured = self._checkpoint(op, env, result)
        return self._receipt(op, captured["point_id"], captured["point_id"], captured)

    def _finish(self, op, env, machine_id, workload, checkpoint=None):
        extra = {}
        if op["kind"] == "investigate":
            require(isinstance(workload, (tuple, list)) and len(workload) == 3)
            source, observed, node = workload
            require(_same(observed.get("machine_id"), machine_id))
            extra = investigation_receipt(op, source, observed, node)
        elif op["kind"] in WORKLOADS:
            require(isinstance(workload, dict))
            extra = {key: value for key, value in workload.items() if key in OUTPUTS[op["kind"]]}
            if op["kind"] == "fork":
                require({"plan", "writes", "exploration"} <= extra.keys())
                checkpoint = self._checkpoint(op, env, checkpoint)
                require(not _same(checkpoint["point_id"], op["intent"]["point_id"]))
                extra.update(checkpoint=checkpoint, before_point=checkpoint["point_id"])
            else:
                require(extra.get("url" if op["kind"] == "preview" else "report") is not None)
        extra.update(ready=True, isolated=True, production_access=False)
        return self._receipt(op, machine_id, op["intent"]["point_id"], extra)

    def apply(self, op, guard):
        guard()
        env, snapshot = self._read(op)
        if op["kind"] == "capture":
            return self._captured(op, env, self.platform.capture(op, guard))
        machine_id = self._machine(op, env, self.platform.fork(op, snapshot, guard))
        checkpoint = None
        if op["kind"] == "fork":
            guard()
            checkpoint = self.platform.checkpoint(op, machine_id, guard)
            self._checkpoint(op, env, checkpoint)
        workload = None
        if op["kind"] in WORKLOADS:
            env, _ = self._read(op)  # Recheck currency before starting any work.
            run = self.workloads.diagnose if op["kind"] == "investigate" else self.workloads.run
            guard()
            workload = run(op, machine_id, guard)
        return self._finish(op, env, machine_id, workload, checkpoint)

    def lookup(self, op):
        env, _ = self._read(op)
        result = self.platform.lookup(op)
        if result is None:
            return None
        if op["kind"] == "capture":
            return self._captured(op, env, result)
        machine_id = self._machine(op, env, result)
        workload = result.get("workload")
        # An existing VM with no verified outcome is not "absent"; raise to avoid a rerun.
        require(op["kind"] not in WORKLOADS or workload is not None)
        checkpoint = self.platform.checkpoint(op, machine_id) if op["kind"] == "fork" else None
        return self._finish(op, env, machine_id, workload, checkpoint)

    def project(self, db, op, receipt):
        env, _ = self._context(db, op)
        require(
            _same(receipt.get("operation_id"), op["id"])
            and receipt.get("digest") == op["digest"]
            and receipt.get("generation") == op["generation"]
            and receipt.get("external_id")
        )
        if op["kind"] == "capture":
            require(_same(receipt["external_id"], receipt.get("point_id")))
        else:
            require(_same(receipt.get("point_id"), op["intent"]["point_id"]))
        if op["kind"] in {"capture", "fork"}:
            checkpoint = receipt if op["kind"] == "capture" else receipt["checkpoint"]
            at = datetime.fromisoformat(checkpoint["captured_at"])
            verified = self._checkpoint(op, env, {**checkpoint, "captured_at": at})
            if op["kind"] == "fork":
                require(_same(receipt.get("before_point"), verified["point_id"]))
            retain(
                db,
                op["project_id"],
                op["environment_id"],
                verified["point_id"],
                verified["manifest"],
                at,
            )
        if op["kind"] in {"capture", "investigate"}:
            return monitor.project(db, op, receipt)
        if op["kind"] == "restore":
            return retention.project(db, op, receipt)
        if op["kind"] == "reproduce":
            from .reproduction import project

            return project(db, op, receipt)
        if op["kind"] == "preview_resume":
            from .preview_power import project

            return project(db, op, receipt)
        return development.project(db, op, receipt)
