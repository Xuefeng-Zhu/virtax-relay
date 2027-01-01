"""Host operations share a durable provider journal, approval fence and actual route read-back."""

from psycopg.types.json import Jsonb

from ..hub_host import HostIntent, HostManager
from .catalog import environment, record
from .identity import require
from .jobs import enqueue
from .operations import release_binding


def provision(db, access, key, eid, revision_id):
    """Initial install is limited to an empty, nonproduction runtime."""
    env = environment(db, access.project_id, eid, lock=True)
    require(
        env["kind"] == "development_base" and env["status"] == "unconfigured",
        409,
        "target",
        "An empty Development Base is required",
    )
    require(
        db.execute(
            "SELECT 1 FROM hub_revision WHERE id=%s AND project_id=%s", (revision_id, access.project_id)
        ).fetchone()
    )
    oid = enqueue(db, access, key, "provision", eid, {"revision_id": revision_id})
    db.execute("UPDATE hub_environment SET status='queued' WHERE id=%s", (eid,))
    return oid


def assert_release(db, op):
    approval = op["intent"]
    row = record(db, op["project_id"], "deployments", approval["target"], lock=True)
    binding = release_binding(
        db, row["project_id"], row["service_id"], row["environment_id"], row["revision_id"]
    )
    require(
        binding == approval["binding"] == row["binding"]
        and row["approval"] == approval
        and row["status"] == "queued"
        and approval["actor"] == op["actor_id"]
        and row["environment_id"] == op["environment_id"]
        and db.execute(
            """SELECT 1 FROM hub_production_write WHERE environment_id=%s AND generation=%s
            AND operation_id=%s""",
            (row["environment_id"], op["generation"], op["id"]),
        ).fetchone(),
        409,
        "stale",
        "Release authority changed",
    )
    return binding


class Journal:
    def __init__(self, database, op, scope, guard):
        self.database = database
        self.op, self.scope, self.guard = op, scope, guard
        self.params = (op["project_id"], scope)
        with database.connect() as db:
            row = db.execute(
                "SELECT state,version FROM hub_external_state WHERE project_id=%s AND scope=%s",
                self.params,
            ).fetchone()
        self.version = row["version"] if row else None
        self.state = row["state"] if row else {}

    def __call__(self, intent, event, state):
        require(intent.operation_id == self.op["id"])
        self.guard()
        with self.database.connect() as db, db.transaction():
            if self.version is None:
                row = db.execute(
                    """INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,%s)
                    ON CONFLICT DO NOTHING RETURNING version""",
                    (*self.params, Jsonb(state)),
                ).fetchone()
            else:
                row = db.execute(
                    """UPDATE hub_external_state SET state=%s,version=version+1
                    WHERE project_id=%s AND scope=%s AND version=%s RETURNING version""",
                    (Jsonb(state), *self.params, self.version),
                ).fetchone()
            self.version = require(row, 409, "stale", "Provider journal changed")["version"]
            db.execute(
                """INSERT INTO hub_audit(actor_id,project_id,event,object_id)
                VALUES (%s,%s,%s,%s)""",
                (self.op["actor_id"], self.op["project_id"], event, self.op["id"]),
            )


class Hosting:
    def __init__(self, database, runtime_for):
        self.database, self.runtime_for = database, runtime_for

    def apply(self, op, guard):
        def permitted():
            guard()
            if op["kind"] == "deploy":
                with self.database.connect() as db, db.transaction():
                    assert_release(db, op)
            return True

        permitted()
        pid, eid, gen = op["project_id"], op["environment_id"], op["generation"]
        scope = (pid, eid, gen)
        rid = (op["intent"]["binding"] if op["kind"] == "deploy" else op["intent"])["revision_id"]
        with self.database.connect() as db:
            manifest = require(
                db.execute(
                    "SELECT manifest FROM hub_revision WHERE id=%s AND project_id=%s", (rid, pid)
                ).fetchone()
            )["manifest"]
        journal = Journal(self.database, op, f"hosting/{eid}/{gen}", permitted)
        host = HostManager(
            self.runtime_for(scope), state=journal.state, journal=journal, guard=lambda *_: permitted()
        )
        # The opaque lease itself never enters persistent provider state.
        intent = HostIntent(op["id"], *scope, op["actor_id"], "guarded")
        require(op["kind"] in ("provision", "deploy"))
        actual = (
            host.deploy(intent, manifest) if op["kind"] == "deploy" else host.ensure(intent, manifest)
        )
        return self.receipt(op, actual)

    @staticmethod
    def receipt(op, actual):
        return {
            "operation_id": op["id"],
            "generation": op["generation"],
            "digest": op["digest"],
            "external_id": actual["target"],
            "actual": actual,
        }

    def lookup(self, op):
        # Inspection only. A switch with no committed receipt requires route and health checks.
        pid, eid, gen = op["project_id"], op["environment_id"], op["generation"]
        runtime = self.runtime_for((pid, eid, gen))
        rid = (op["intent"]["binding"] if op["kind"] == "deploy" else op["intent"])["revision_id"]
        with self.database.connect() as db:
            rev = require(
                db.execute(
                    "SELECT manifest FROM hub_revision WHERE id=%s AND project_id=%s", (rid, pid)
                ).fetchone()
            )["manifest"]
        if runtime.read_route() != runtime.target(rev):
            return None
        actual = runtime.inspect(rev)
        if actual["target"] != runtime.target(rev) or runtime.read_route() != actual["target"]:
            return None
        return self.receipt(
            op, dict(actual, revision_id=rev["id"], generation=gen, environment_id=eid, project_id=pid)
        )

    @staticmethod
    def project(db, op, receipt):
        actual = receipt["actual"]
        pid, eid = op["project_id"], op["environment_id"]
        env = environment(db, pid, eid, lock=True)
        require(
            actual["ready"] is True
            and actual["tls"] is True
            and actual["generation"] == env["generation"]
            and actual["environment_id"] == eid
            and actual["project_id"] == pid
            and receipt["external_id"] == actual["target"]
        )
        if op["kind"] == "deploy":
            binding = assert_release(db, op)
            rejected = bool(actual.get("rejected"))
            rid = binding["from_version" if rejected else "revision_id"]
            db.execute(
                """UPDATE hub_deployment SET status=%s,version=version+1,updated_at=now() WHERE id=%s""",
                ("rejected" if rejected else "deployed", op["intent"]["target"]),
            )
            db.execute("DELETE FROM hub_production_write WHERE operation_id=%s", (op["id"],))
        else:
            require(env["kind"] == "development_base")
            rid = op["intent"]["revision_id"]
        rev = require(
            db.execute(
                "SELECT manifest FROM hub_revision WHERE id=%s AND project_id=%s", (rid, pid)
            ).fetchone()
        )["manifest"]
        require(actual["revision_id"] == rev["id"] and set(actual["services"]) == set(rev["services"]))
        # A crash after switching may leave a "before:switch" record. Advance the
        # provider projection with the same transaction as the verified receipt.
        scope = f"hosting/{eid}/{env['generation']}"
        journal = require(
            db.execute(
                "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s FOR UPDATE",
                (pid, scope),
            ).fetchone()
        )["state"]
        require(journal["scope"] == [pid, eid, env["generation"]])
        pending = require(journal["operations"].get(op["id"]))
        if "result" not in pending:
            pending["result"] = actual
            journal["revision"] = rev
            db.execute(
                """UPDATE hub_external_state SET state=%s,version=version+1
                WHERE project_id=%s AND scope=%s""",
                (Jsonb(journal), pid, scope),
            )
        else:
            require(journal["revision"] == rev, 409, "stale", "Provider revision changed")
        services = {
            r["name"]: r["id"]
            for r in db.execute("SELECT id,name FROM hub_service WHERE project_id=%s", (pid,))
        }
        require(set(actual["services"]) == set(services), 409, "missing", "Service inventory changed")
        observed = {}
        for name, status in actual["services"].items():
            require(status["ready"] is True)
            sid = services[name]
            observed[sid] = {
                "status": "ready",
                "health": "healthy",
                "version": status["version"],
                "dependencies": [
                    {"service_id": services[dep], "kind": "declared"}
                    for dep in rev["services"][name]["depends_on"]
                ],
            }
            db.execute(
                """INSERT INTO hub_log(project_id,service_id,environment_id,generation,version,message)
                VALUES (%s,%s,%s,%s,%s,'Readiness confirmed')""",
                (pid, sid, eid, env["generation"], status["version"]),
            )
        db.execute(
            """UPDATE hub_environment SET observed=%s,revision_id=%s,status='ready',updated_at=now()
            WHERE project_id=%s AND id=%s""",
            (Jsonb(observed), rid, pid, eid),
        )
        db.execute(
            """UPDATE hub_incident SET production_version=%s,resolved=false,version=version+resolved::int
            WHERE project_id=%s AND status<>'closed' AND environment_id=%s
            AND production_version IS DISTINCT FROM %s""",
            (rid, pid, eid, rid),
        )
