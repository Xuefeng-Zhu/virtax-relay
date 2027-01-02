"""Host operations share a durable provider journal, approval fence and actual route read-back."""

import re

from psycopg.types.json import Jsonb

from ..hub_build import revision
from ..hub_host import HostIntent, HostManager
from . import capacity
from .catalog import environment, record, request_review
from .development import note
from .identity import digest, require
from .jobs import enqueue
from .operations import release_authorized, review_binding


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
    binding = review_binding(db, row, operation_id=op["id"])
    require(
        binding == approval["binding"] == row["binding"]
        and release_authorized(db, op["project_id"], binding)
        and row["service_id"] == op["service_id"]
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


def cancel_dispatch(db, op):
    """Only called if a deployment was refused before its first worker lease."""
    released = db.execute(
        "DELETE FROM hub_production_write WHERE operation_id=%s RETURNING environment_id", (op["id"],)
    ).fetchone()
    if released:
        row = db.execute(
            """UPDATE hub_deployment SET status='review',approval=NULL,version=version+1,updated_at=now()
            WHERE project_id=%s AND environment_id=%s AND id=%s AND status='queued' AND approval=%s
            RETURNING id,version""",
            (op["project_id"], released["environment_id"], op["intent"]["target"], Jsonb(op["intent"])),
        ).fetchone()
        require(row)
        request_review(
            db, op["project_id"], "deployment", row["id"], row["version"], "Recheck production approval"
        )
        note(db, op["project_id"], row["id"], "Dispatch cancelled. A new approval is required.")


def _matches(actual, rev):
    return (
        actual.get("ready") is True
        and actual.get("tls") is True
        and set(actual.get("services", {})) == set(rev["services"])
        and all(
            status.get("ready") is True and status.get("version") == digest(rev["services"][name])
            for name, status in actual["services"].items()
        )
    )


def _deployed(actual, rev):
    """A version label alone is insufficient evidence of the running image."""
    return _matches(actual, rev) and all(
        status.get("image") == rev["services"][name]["image"]
        for name, status in actual["services"].items()
    )


def _manifest(db, pid, rid):
    row = require(
        db.execute(
            "SELECT manifest,digest FROM hub_revision WHERE project_id=%s AND id=%s FOR SHARE",
            (pid, rid),
        ).fetchone()
    )
    value = row["manifest"]
    require(
        digest(value) == row["digest"]
        and value == revision(value["services"])
        and rid == "rev_" + digest([pid, row["digest"]]),
        409,
        "revision",
        "Release manifest changed",
    )
    return value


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


def _resources(allocation):
    return [("vm", allocation["vm"]), *(("disk", v) for v in allocation["disks"].values())]


def _register(db, op, allocation, generation):
    for kind, rid in _resources(allocation):
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
            VALUES (%s,%s,%s,%s,%s)""",
            (kind, rid, op["project_id"], op["environment_id"], generation),
        )


def check_allocation(db, op, allocation, *, fresh):
    env = environment(db, op["project_id"], op["environment_id"])
    require(
        env["generation"] == op["generation"]
        and allocation["vm"]
        and allocation["host"]
        and allocation["reservation"]
        and allocation["worker"]
        and set(allocation["disks"]) == {"boot", "postgres", "redis"}
        and len(set(allocation["disks"].values())) == 3
        and all(allocation["disks"].values())
    )
    if fresh:
        owners = {op["id"]}
        if op["kind"] == "recover":
            previous = op["intent"]["allocation"]
            owners.add(previous["launch_id"])
            require(
                previous["reservation"] == allocation["reservation"]
                and capacity._host(previous["host"]) != capacity._host(allocation["host"])
                and previous["worker"] != allocation["worker"]
            )
        require(
            allocation["launch_id"] in owners, 409, "ownership", "Expected a new production allocation"
        )
    else:
        require(
            env["observed"].get("allocation") == allocation,
            409,
            "ownership",
            "Production inventory changed",
        )
    for kind, rid in _resources(allocation):
        row = db.execute(
            """SELECT project_id,environment_id,generation,released_at FROM hub_resource
            WHERE kind=%s AND external_id=%s ORDER BY released_at DESC NULLS FIRST LIMIT 1 FOR SHARE""",
            (kind, rid),
        ).fetchone()
        require(
            (fresh and not row)
            or (
                not fresh
                and row
                and row["released_at"] is None
                and all(row[k] == op[k] for k in ("project_id", "environment_id", "generation"))
            ),
            409,
            "ownership",
            "Unexpected production resource history",
        )


def recover_allocation(db, op, env, receipt):
    """Retire the old writer and install the verified successor in the receipt transaction."""
    previous = env["observed"]["allocation"]
    require(op["intent"].get("allocation") == previous)
    check_allocation(db, op, previous, fresh=False)
    actual = require(receipt.get("allocation"))
    require(actual["host"] == receipt["host_id"])
    generation = receipt["writer_generation"]
    if generation == op["generation"]:
        require(actual == previous)
    else:
        require(generation == op["generation"] + 1)
        check_allocation(db, op, actual, fresh=True)
        released = db.execute(
            """UPDATE hub_resource SET released_at=clock_timestamp()
            WHERE project_id=%s AND environment_id=%s AND generation=%s
            AND kind IN ('vm','disk') AND released_at IS NULL RETURNING kind,external_id""",
            (op["project_id"], op["environment_id"], op["generation"]),
        ).fetchall()
        require({(r["kind"], r["external_id"]) for r in released} == set(_resources(previous)))
        _register(db, op, actual, generation)
    return actual


def service_observations(db, env, actual, rev):
    """Project fresh service health and declared edges in the receipt transaction."""
    pid, eid = env["project_id"], env["id"]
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
            **({"image": status["image"]} if "image" in status else {}),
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
    return observed


def recovery_observations(db, env, receipt, rev):
    """Only an application recovery can report fresh services on this allocation."""
    actual = receipt["actual"]
    require(
        isinstance(actual, dict)
        and actual.get("project_id") == env["project_id"]
        and actual.get("environment_id") == env["id"]
        and type(actual.get("generation")) is int
        and actual["generation"] == env["generation"] == receipt["writer_generation"]
        and actual.get("revision_id") == rev["id"]
        and isinstance(actual.get("target"), str)
        and actual["target"]
        and _deployed(actual, rev),
        409,
        "recovery",
        "Recovery observation does not match the active environment",
    )
    if actual.get("runtime") == "local-docker":
        gateway = actual.get("gateway")
        require(
            not env["observed"].get("allocation")
            and {"api", "web"} <= actual["services"].keys()
            and actual["target"] == "api-" + actual["services"]["api"]["version"][:16]
            and isinstance(gateway, dict)
            and all(
                isinstance(gateway.get(key), str) and re.fullmatch(pattern, gateway[key])
                for key, pattern in (
                    ("epoch", "[0-9a-f]{32}"),
                    ("container_id", "[0-9a-f]{64}"),
                    ("inventory", "[0-9a-f]{64}"),
                )
            ),
            409,
            "recovery",
            "Missing recovered gateway binding",
        )
    return service_observations(db, env, actual, rev)


class Hosting:
    def __init__(self, database, runtime_for, *, inventory=None, local_lab=False, materialize=None):
        self.database, self.runtime_for = database, runtime_for
        self.inventory, self.local_lab = inventory, local_lab
        self.materialize = materialize

    def _runtime(self, op):
        scope = (op["project_id"], op["environment_id"], op["generation"])
        if op["kind"] == "deploy" and not self.local_lab:
            require(self.inventory, 409, "inventory", "A production inventory reader is required")
            runtime = self.runtime_for(scope, op["id"])
        else:
            runtime = self.runtime_for(scope)
        require(runtime.scope == scope, 409, "scope", "Runtime scope changed")
        return runtime

    def _allocation(self, op, runtime):
        if op["kind"] != "deploy":
            return None
        if self.local_lab:
            require(not getattr(runtime, "machine_id", None) and self.inventory is None)
            with self.database.connect() as db:
                env = environment(db, op["project_id"], op["environment_id"])
                require(
                    not env["observed"].get("allocation")
                    and not db.execute(
                        "SELECT 1 FROM hub_resource WHERE environment_id=%s AND released_at IS NULL",
                        (env["id"],),
                    ).fetchone(),
                    409,
                    "ownership",
                    "Lab driver cannot manage a hosted machine",
                )
            return None
        allocation = self.inventory(op, runtime.machine_id)
        require(allocation["vm"] == runtime.machine_id)
        with self.database.connect() as db:
            check_allocation(db, op, allocation, fresh="launch" in op["intent"]["binding"])
        return allocation

    def apply(self, op, guard):
        guard()
        runtime = self._runtime(op)
        allocation = self._allocation(op, runtime)

        def permitted():
            guard()
            if op["kind"] == "deploy":
                with self.database.connect() as db, db.transaction():
                    assert_release(db, op)
                require(self._allocation(op, runtime) == allocation)
            return True

        permitted()
        pid, eid, gen = op["project_id"], op["environment_id"], op["generation"]
        rid = (op["intent"]["binding"] if op["kind"] == "deploy" else op["intent"])["revision_id"]
        journal = Journal(self.database, op, f"hosting/{eid}/{gen}", permitted)
        upgrade = op["kind"] == "deploy" and "launch" not in op["intent"]["binding"]
        with self.database.connect() as db:
            manifest = _manifest(db, pid, rid)
            if upgrade:
                source = _manifest(db, pid, op["intent"]["binding"]["from_version"])
                require(
                    journal.state.get("revision") == source, 409, "revision", "Rollback target changed"
                )
        if allocation:
            require(journal.state.setdefault("allocation", allocation) == allocation)
        if upgrade and self.materialize and (merged := op["intent"]["binding"].get("merge")):
            # Direct-pull runtimes use the pinned digest in the manifest. Local
            # OCI stores need the exact reviewed build, never a fresh checkout.
            permitted()
            self.materialize(runtime, dict(merged["artifact"]), merged["commit_sha"])
            permitted()
        host = HostManager(
            runtime,
            state=journal.state,
            journal=journal,
            guard=lambda *_: permitted(),
            verify=_deployed if op["kind"] == "deploy" else _matches,
        )
        # The opaque lease itself never enters persistent provider state.
        intent = HostIntent(op["id"], pid, eid, gen, op["actor_id"], "guarded")
        require(op["kind"] in ("provision", "deploy"))
        actual = host.deploy(intent, manifest) if upgrade else host.ensure(intent, manifest)
        require(host.runtime.read_route() == actual["target"], 409, "route", "Unconfirmed release route")
        if allocation:
            permitted()
        return self.receipt(op, actual, allocation)

    @staticmethod
    def receipt(op, actual, allocation):
        return {
            **({"allocation": allocation} if allocation else {}),
            "operation_id": op["id"],
            "generation": op["generation"],
            "digest": op["digest"],
            "external_id": actual["target"],
            "actual": actual,
        }

    def lookup(self, op):
        # Inspection only. A switch with no committed receipt requires route and health checks.
        pid, eid, gen = op["project_id"], op["environment_id"], op["generation"]
        runtime = self._runtime(op)
        allocation = self._allocation(op, runtime)
        rid = (op["intent"]["binding"] if op["kind"] == "deploy" else op["intent"])["revision_id"]
        with self.database.connect() as db:
            rev = _manifest(db, pid, rid)
        rejected = None
        if op["kind"] == "deploy" and op["intent"]["binding"]["from_version"]:
            state = Journal(self.database, op, f"hosting/{eid}/{gen}", None).state
            completed = state.get("operations", {}).get(op["id"], {}).get("result", {})
            # Seeing the old route alone cannot distinguish rejection from a
            # pending switch. Require a durable decision and a fresh inspection.
            if completed.get("rejected"):
                rejected = rev["id"]
                with self.database.connect() as db:
                    prior = _manifest(db, pid, op["intent"]["binding"]["from_version"])
                require(
                    completed["rejected"] == rejected
                    and state["revision"] == prior
                    and completed["revision_id"] == prior["id"]
                    and completed["target"] == runtime.target(prior)
                )
                rev = prior
        if runtime.read_route() != runtime.target(rev):
            return None
        actual = runtime.inspect(rev)
        verify = _deployed if op["kind"] == "deploy" else _matches
        if (
            not verify(actual, rev)
            or actual["target"] != runtime.target(rev)
            or runtime.read_route() != actual["target"]
        ):
            return None
        if rejected:
            actual = dict(actual, rejected=rejected)
        if allocation:
            require(
                self._allocation(op, runtime) == allocation,
                409,
                "ownership",
                "Writer changed during inspection",
            )
        return self.receipt(
            op,
            dict(actual, revision_id=rev["id"], generation=gen, environment_id=eid, project_id=pid),
            allocation,
        )

    def project(self, db, op, receipt):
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
            require(
                not rejected
                or (
                    binding["from_version"]
                    and actual["rejected"] == _manifest(db, pid, binding["revision_id"])["id"]
                )
            )
            rid = binding["from_version" if rejected else "revision_id"]
            db.execute(
                """UPDATE hub_deployment SET status=%s,version=version+1,updated_at=now() WHERE id=%s""",
                ("rejected" if rejected else "deployed", op["intent"]["target"]),
            )
            db.execute("DELETE FROM hub_production_write WHERE operation_id=%s", (op["id"],))
            note(
                db,
                pid,
                op["intent"]["target"],
                "Release rejected. Previous revision verified."
                if rejected
                else "Deployment verified against the approved revision.",
            )
            if not rejected:
                db.execute(
                    """WITH stale AS (
                        UPDATE hub_deployment SET status='superseded',version=version+1,updated_at=now()
                        WHERE project_id=%s AND environment_id=%s AND status='review'
                        AND from_version IS NOT DISTINCT FROM %s RETURNING id
                    ) UPDATE hub_review SET status='superseded' WHERE kind='deployment'
                    AND target_id IN (SELECT id FROM stale) AND status='pending'""",
                    (pid, eid, binding["from_version"]),
                )
        else:
            require(env["kind"] == "development_base")
            rid = op["intent"]["revision_id"]
        rev = _manifest(db, pid, rid)
        verify = _deployed if op["kind"] == "deploy" else _matches
        require(actual["revision_id"] == rev["id"] and verify(actual, rev))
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
        observed = {k: env["observed"][k] for k in ("host",) if k in env["observed"]}
        if op["kind"] == "deploy":
            if self.local_lab:
                require(
                    not env["observed"].get("allocation")
                    and (actual.get("synthetic_only") is True or actual.get("runtime") == "local-docker")
                )
            else:
                allocation = require(receipt.get("allocation"))
                require(allocation == journal.get("allocation"))
                check_allocation(db, op, allocation, fresh="launch" in binding)
                if "launch" in binding:
                    _register(db, op, allocation, op["generation"])
                observed.update(allocation=allocation, host=allocation["host"])
        observed.update(service_observations(db, env, actual, rev))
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
