# server/hub/response.py
"""Guarded recovery to approved revisions only.

Assumes the caller commits revision and generation changes from the receipt,
so the environment row stays unchanged while apply() runs.
"""

from ..hub_host import HostIntent
from ..hub_recovery import RecoveryCoordinator
from . import monitor
from .identity import require
from .runtime import Journal

_APPROVED = """exists(select 1 from hub_deployment d
 where d.project_id=e.project_id and d.environment_id=e.id
 and d.status='deployed' and d.approval is not null
 and d.approval <> 'null'::jsonb and d.revision_id=%s)"""

_CURRENT = f"""select 1 from hub_environment e
 join hub_production_write w
 on w.environment_id=e.id and w.generation=e.generation
 where e.id=%s and e.project_id=%s and e.generation=%s
 and e.revision_id=%s and w.operation_id=%s and e.kind='production'
 and {_APPROVED} and {_APPROVED}"""


class Recovery:
    project = staticmethod(monitor.project)

    def __init__(self, database, backend_for, policy):
        self.database, self.backend_for, self.policy = database, backend_for, policy

    def _authorized(self, op, target):
        current = op["intent"]["revision_id"]
        params = (
            op["environment_id"],
            op["project_id"],
            op["generation"],
            current,
            op["id"],
            current,
            target,
        )
        with self.database.connect() as db:
            return db.execute(_CURRENT, params).fetchone() is not None

    def _journal(self, op, check):
        key = f"recovery/{op['environment_id']}/{op['id']}"
        return Journal(self.database, op, key, check)

    @staticmethod
    def _stored(op, state):
        result = state.get("operations", {}).get(op["id"], {}).get("result")
        expected = {
            "operation_id": op["id"],
            "digest": op["digest"],
            "external_id": "recovery/" + op["id"],
        }
        if result and all(result.get(k) == v for k, v in expected.items()):
            return dict(result)
        return None

    @staticmethod
    def _receipt(op, revision, generation, succeeded=False):
        return {
            "operation_id": op["id"],
            "digest": op["digest"],
            "project_id": op["project_id"],
            "environment_id": op["environment_id"],
            "generation": op["generation"],
            "external_id": "recovery/" + op["id"],
            "recovery": "succeeded" if succeeded else "intervention",
            "revision_id": revision,
            "writer_generation": generation,
        }

    def lookup(self, op):
        return self._stored(op, self._journal(op, lambda: True).state)

    def apply(self, op, guard):
        require(op["kind"] == "recover")
        guard()
        current = op["intent"]["revision_id"]
        target = current

        def check():
            guard()
            require(self._authorized(op, target))
            return True

        journal = self._journal(op, check)
        if stored := self._stored(op, journal.state):
            return stored
        intervention = self._receipt(op, current, op["generation"])
        if journal.state:  # An earlier attempt has an unknown outcome.
            return intervention
        check()

        identity = (op["project_id"], op["environment_id"], op["generation"], op["actor_id"], "guarded")
        parent = HostIntent(op["id"], *identity)

        def record(_intent, event, state):
            journal(parent, event, state)

        def finish(receipt):
            operations = journal.state.setdefault("operations", {})
            operations.setdefault(op["id"], {})["result"] = receipt
            record(parent, "result", journal.state)
            return dict(receipt)

        # Persist before any effect so that a crash is never replayed.
        journal.state["response"] = {"digest": op["digest"]}
        record(parent, "started", journal.state)

        policy = self.policy(op)
        action, revision = policy.get("action"), policy.get("revision_id")
        eligible = bool(revision) and (
            (action == "restart" and revision == current and bool(policy.get("formats")))
            or (action == "rollback" and revision != current and bool(policy.get("formats")))
            or (action == "takeover" and revision == current and bool(policy.get("target_host")))
        )
        if not eligible or not self._authorized(op, revision):
            return finish(intervention)
        target = revision
        check()

        backend = self.backend_for((op["project_id"], op["environment_id"]))
        journal.state.update(
            generation=op["generation"],
            host_id=backend.current_host(),
            revision_id=current,
            phase="active",
        )
        journal.state.setdefault("operations", {})
        record(parent, "seeded", journal.state)
        engine = RecoveryCoordinator(
            backend, state=journal.state, guard=lambda *_: check(), journal=record
        )

        if action == "takeover":
            host = policy["target_host"]
            if host == journal.state["host_id"]:
                return finish(intervention)
            check()
            fence = HostIntent(op["id"] + ".fence", *identity)
            if engine.fence(fence, host).get("status") != "fenced":
                return finish(intervention)
            check()
            result = engine.takeover(parent, host, target, backend.evidence())
        else:
            check()
            result = engine.recover(parent, action, target, policy["formats"])

        generation = op["generation"] + (action == "takeover")
        if (
            result.get("status") not in ("recovered", "active")
            or result.get("revision_id") != target
            or result.get("generation") != generation
        ):
            return finish(intervention)
        return finish(
            dict(
                self._receipt(op, target, generation, True),
                host_id=result.get("host_id", journal.state["host_id"]),
            )
        )
