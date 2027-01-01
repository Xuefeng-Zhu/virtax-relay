# server/hub/response.py
"""Guarded recovery to approved revisions only.

Assumes the caller commits revision and generation changes from the receipt,
so the environment row stays unchanged while apply() runs.
"""

from psycopg.types.json import Jsonb

from ..hub_host import HostIntent
from ..hub_recovery import RecoveryCoordinator, RecoveryError
from . import monitor
from .app_recovery import ApplicationBackend, observe
from .identity import require
from .runtime import Journal, _manifest, check_allocation

_APPROVED = """exists(select 1 from hub_deployment d
 where d.project_id=e.project_id and d.environment_id=e.id
 and d.status='deployed' and d.approval is not null
 and d.approval <> 'null'::jsonb and d.revision_id=%s)"""

_CURRENT = f"""select 1 from hub_environment e
 join hub_production_write w
 on w.environment_id=e.id and w.generation=e.generation
 where e.id=%s and e.project_id=%s and e.generation=%s
 and e.revision_id=%s and w.operation_id=%s and e.kind='production'
 and (e.observed->'allocation') IS NOT DISTINCT FROM %s::jsonb
 and {_APPROVED} and {_APPROVED}"""


class Recovery:
    project = staticmethod(monitor.project)

    def __init__(self, database, backend_for, policy, *, inventory=None, application_runtime=None):
        self.database, self.backend_for, self.policy = database, backend_for, policy
        self.inventory = inventory
        self.application_runtime = application_runtime

    def _authorized(self, op, target):
        current = op["intent"]["revision_id"]
        params = (
            op["environment_id"],
            op["project_id"],
            op["generation"],
            current,
            op["id"],
            Jsonb(op["intent"]["allocation"]) if "allocation" in op["intent"] else None,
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
        # Older journals put the receipt in the coordinator's result slot.
        result = state.get("response", {}).get("receipt")
        if result is None:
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
        result = self._stored(op, self._journal(op, lambda: True).state)
        if result and "actual" in result:
            if not self.application_runtime or not self._authorized(op, result["revision_id"]):
                return None
            scope = (op["project_id"], op["environment_id"], op["generation"])
            with self.database.connect() as db:
                manifest = _manifest(db, scope[0], result["revision_id"])
            runtime = self.application_runtime(scope)
            if (
                result["writer_generation"] != scope[2]
                or runtime.recovery_host() != result["host_id"]
                or result.get("allocation") != op["intent"].get("allocation")
                or (
                    result.get("allocation")
                    and (
                        self.inventory is None
                        or self.inventory(op, runtime.current_machine()) != result["allocation"]
                    )
                )
                or observe(runtime, manifest, scope) != result["actual"]
            ):
                return None
        elif result and result["recovery"] == "succeeded":
            generation = result["writer_generation"]
            takeover = generation != op["generation"]
            allocated = bool(op["intent"].get("allocation"))
            if (
                type(generation) is not int
                or generation != op["generation"] + int(takeover)
                or (takeover and result["revision_id"] != op["intent"]["revision_id"])
                or allocated != bool(result.get("allocation"))
                or not self._authorized(op, result["revision_id"])
            ):
                return None
            if not (takeover or allocated):
                return result
            backend = self.backend_for((op["project_id"], op["environment_id"]))
            try:
                writer = backend.writer()
                if (
                    backend.scope != (op["project_id"], op["environment_id"])
                    or writer != (generation, result["host_id"])
                    or type(writer[0]) is not int
                    or backend.current_host() != result["host_id"]
                ):
                    return None
                if allocated and (
                    self.inventory is None
                    or self.inventory(dict(op, generation=generation), backend.current_machine())
                    != result["allocation"]
                ):
                    return None
            except (OSError, RecoveryError):
                return None
        return result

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
        if self._stored(op, journal.state):
            return require(self.lookup(op))
        intervention = self._receipt(op, current, op["generation"])
        if journal.state:  # An earlier attempt has an unknown outcome.
            return intervention
        check()

        identity = (op["project_id"], op["environment_id"], op["generation"], op["actor_id"], "guarded")
        parent = HostIntent(op["id"], *identity)

        def record(_intent, event, state):
            journal(parent, event, state)

        def finish(receipt):
            # Preserve the coordinator's separate PG reconciliation and Redis gap findings.
            journal.state["response"]["receipt"] = receipt
            record(parent, "result", journal.state)
            return dict(receipt)

        # Persist before any effect so that a crash is never replayed.
        journal.state["response"] = {"digest": op["digest"]}
        record(parent, "started", journal.state)

        policy = self.policy(op)
        action, revision = policy.get("action"), policy.get("revision_id")
        application = self.application_runtime is not None and action in ("restart", "rollback")
        check_formats = application or bool(policy.get("formats"))
        eligible = bool(revision) and (
            (action == "restart" and revision == current and check_formats)
            or (action == "rollback" and revision != current and check_formats)
            or (action == "takeover" and revision == current and bool(policy.get("target_host")))
        )
        if not eligible or not self._authorized(op, revision):
            return finish(intervention)
        target = revision
        check()

        if application:
            backend = ApplicationBackend(self.database, self.application_runtime, op, policy, check)
        else:
            backend = self.backend_for((op["project_id"], op["environment_id"]))
        allocation = op["intent"].get("allocation")
        current_host = backend.current_host()
        if allocation:
            if self.inventory is None or current_host != allocation["host"]:
                return finish(intervention)
            if action == "takeover":
                target_id = backend.target_machine(policy["target_host"])
                expected = self.inventory(dict(op, generation=op["generation"] + 1), target_id)
                require(expected["vm"] == target_id and expected["host"] == policy["target_host"])
            else:
                expected = self.inventory(op, backend.current_machine())
            with self.database.connect() as db:
                check_allocation(db, op, allocation, fresh=False)
                if action == "takeover":
                    check_allocation(db, op, expected, fresh=True)
            if action != "takeover" and expected != allocation:
                return finish(intervention)
        journal.state.update(
            generation=op["generation"],
            host_id=current_host,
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
            formats = backend.formats() if application else policy.get("formats")
            result = engine.recover(parent, action, target, formats)

        generation = op["generation"] + (action == "takeover")
        if (
            result.get("status") not in ("recovered", "active")
            or result.get("revision_id") != target
            or result.get("generation") != generation
        ):
            if application and backend.alert:
                intervention["alert"] = backend.alert
            return finish(intervention)
        receipt = dict(
            self._receipt(op, target, generation, True),
            host_id=result.get("host_id", journal.state["host_id"]),
        )
        if application:
            receipt["actual"] = require(backend.actual)
        if allocation:
            check()
            receipt["allocation"] = self.inventory(
                dict(op, generation=generation), backend.current_machine()
            )
            require(receipt["allocation"] == expected and expected["host"] == receipt["host_id"])
        return finish(receipt)
