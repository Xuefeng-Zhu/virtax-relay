"""Post-merge Development Base publisher. The caller owns every database transaction."""

import re
from datetime import datetime

from ..db import uid
from ..hub_build import revision
from . import sources
from .catalog import record, service
from .identity import grant, require
from .jobs import check, enqueue
from .lifecycle import point, recommend, retain, save_revision

FIELDS = (
    "operation_id",
    "machine_id",
    "commit_sha",
    "services",
    "point_id",
    "captured_at",
    "memory",
    "disks",
    "synthetic_only",
    "production_access",
    "ready",
    "isolated",
)


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _tip(tip, pid, sid):
    sha = tip(pid, sid)
    _check(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha), "invalid branch tip")
    return sha


def _lock_project(db, pid):
    row = db.execute("SELECT id FROM hub_project WHERE id=%s FOR UPDATE", (pid,)).fetchone()
    _check(row, "project not found")


def _next_version(db, pid):
    return db.execute(
        "SELECT COALESCE(MAX(version),0)+1 AS version FROM hub_base WHERE project_id=%s", (pid,)
    ).fetchone()["version"]


def _commits(op, result):
    reported = result.get("source_commits", {})
    if "base_inputs" not in op["intent"]:
        return reported
    _check(isinstance(reported, dict), "Base source commits missing")
    # Older builders already report the primary service via commit_sha. An explicit
    # conflicting entry must still fail, and independent services cannot be inferred.
    commits = {op["service_id"]: result["commit_sha"]} | reported
    expected = {sid: pin["sha"] for sid, pin in op["intent"]["base_inputs"].items() if "sha" in pin}
    _check(commits == expected, "Base source commits changed")
    return commits


def _verify_machine(op, result):
    _check(isinstance(result, dict), "incomplete build")
    _check(result["operation_id"] == op["id"], "wrong operation")
    _check(result["commit_sha"] == op["intent"]["commit_sha"], "wrong commit")
    _check(all(result[k] is True for k in ("synthetic_only", "ready", "isolated")), "unsafe build")
    _check(result["production_access"] is False, "production access is forbidden")
    _check(isinstance(result["machine_id"], str) and result["machine_id"], "missing machine")
    _check(isinstance(result["services"], dict) and result["services"], "missing services")
    _commits(op, result)


def _verify(op, result):
    _check(isinstance(result, dict) and all(k in result for k in FIELDS), "incomplete build")
    _verify_machine(op, result)
    _check(isinstance(result["point_id"], str) and result["point_id"], "missing recovery point")
    _check(result["memory"] is not None and result["disks"] is not None, "missing capture")
    captured = datetime.fromisoformat(result["captured_at"])
    _check(captured.utcoffset() is not None and captured >= op["created_at"], "stale or undated capture")
    return captured


def _receipt(op, result):
    _verify(op, result)
    return {k: result[k] for k in FIELDS} | {
        "source_commits": _commits(op, result),
        "operation_id": op["id"],
        "generation": op["generation"],
        "digest": op["digest"],
        "external_id": result["machine_id"],
    }


def source_pins(db, pid, sid, sha, other_commits):
    """Reuse a commit only within its exact repository and branch."""
    require(isinstance(other_commits, dict) and other_commits.get(sid, sha) == sha)
    rows = db.execute(
        """SELECT id,name,source FROM hub_service WHERE project_id=%s
        AND source->>'type'='github' FOR SHARE""",
        (pid,),
    ).fetchall()
    sources = {row["id"]: row["source"] for row in rows}
    commits = {}
    for key, value in (other_commits | {sid: sha}).items():
        require(key in sources and isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value))
        pair = (sources[key]["repo"], sources[key]["branch"])
        require(
            commits.setdefault(pair, value) == value, 409, "source", "Conflicting repository versions"
        )
    return {
        key: {"source": src, "sha": commits[(src["repo"], src["branch"])]}
        for key, src in sources.items()
        if (src["repo"], src["branch"]) in commits
    }


def revision_reader(database):
    """Resolve the Task's original version even if another base has been published."""

    def read(op, source):
        pid, sid, intent = op["project_id"], op["service_id"], op["intent"]
        with database.connect() as db, db.transaction():
            check(db, op)
            task = record(db, pid, "tasks", intent["task_id"])
            require(
                op["kind"] == "agent"
                and task["status"] == "running"
                and task["run_id"] == op["id"]
                and task["service_id"] == sid
                and task["environment_id"] == op["environment_id"]
                and task["branch_id"] == intent["branch_id"]
                and task["before_point"] == intent["before_point"]
            )
            original = point(db, pid, task["base_point"])
            before = point(db, pid, task["before_point"])
            pin = original["manifest"].get("sources", {}).get(sid)
            svc = service(db, pid, sid)
            require(
                pin
                and original["manifest"].get("synthetic_only") is True
                and original["manifest"].get("production_access") is False
                and before["environment_id"] == task["environment_id"]
                and (
                    before["revision_id"] == original["revision_id"]
                    or (
                        before["manifest"].get("base_point") == original["id"]
                        and before["manifest"].get("tree")
                    )
                )
                and source["project_id"] == pid
                and source["service"] == svc["name"]
                and pin["source"]
                == svc["source"]
                == {
                    "type": "github",
                    "repo": source["repo"],
                    "branch": source["branch"],
                    "path": source["directory"],
                }
                and re.fullmatch("[0-9a-f]{40}", pin["sha"]),
                409,
                "source",
                "Missing pinned service revision",
            )
            return pin["sha"]

    return read


def initialize(db, access, sid, sha):
    """Stage exactly one pinned synthetic base. No task or delivery gate is enabled."""
    pid = access.project_id
    _lock_project(db, pid)
    require(grant(db, access.actor_id, pid, "owner") == access)
    require(isinstance(sha, str) and re.fullmatch("[a-f0-9]{40}", sha), 422, "sha", "Pin a commit")
    require(service(db, pid, sid)["source"]["type"] == "github", 422, "source", "Select a repository")
    prior = db.execute(
        """SELECT o.id, o.status='denied' AND r.status IN ('superseded','failed') AS retryable
        FROM hub_base_refresh r JOIN hub_operation o ON r.operation_id=o.id
        WHERE r.project_id=%s AND r.service_id=%s AND r.commit_sha=%s AND o.kind='base_init'""",
        (pid, sid, sha),
    ).fetchone()
    if prior and not prior["retryable"]:
        return prior["id"]
    require(
        not db.execute(
            "SELECT 1 FROM hub_base_refresh WHERE project_id=%s AND status IN ('queued','dispatched')",
            (pid,),
        ).fetchone(),
        409,
        "busy",
        "Development Base already requested",
    )
    if not prior:
        db.execute(
            "INSERT INTO hub_base_refresh(project_id,service_id,commit_sha) VALUES (%s,%s,%s)",
            (pid, sid, sha),
        )
    return _dispatch(db, access, sid, sha, "base_init")


def _current_base(db, pid):
    row = db.execute(
        """SELECT p.manifest FROM hub_base b JOIN hub_point p
        ON p.project_id=b.project_id AND p.id=b.point_id WHERE b.project_id=%s""",
        (pid,),
    ).fetchone()
    return row["manifest"] if row else {}


def queue_tip(db, pid, sid, sha):
    """Coalesce PR receipts and fresh branch observations, including shared repositories."""
    _check(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha), "invalid branch tip")
    _lock_project(db, pid)
    source = service(db, pid, sid)["source"]
    require(source["type"] == "github")
    siblings = {
        r["id"]: r["source"]
        for r in db.execute(
            """SELECT id,source FROM hub_trackable_source WHERE project_id=%s
        AND source->>'repo'=%s AND source->>'branch'=%s ORDER BY id""",
            (pid, source["repo"], source["branch"]),
        )
    }
    related = list(siblings)
    require(sid in related, 409, "source", "Repository access required")
    pending = db.execute(
        """SELECT 1 FROM hub_base_refresh WHERE project_id=%s AND service_id=ANY(%s)
        AND commit_sha=%s AND status IN ('queued','dispatched')""",
        (pid, related, sha),
    ).fetchone()
    if pending:
        return False
    # One published job can already cover multiple independent branches.
    current = _current_base(db, pid)
    pins = current.get("sources", {})
    failed = db.execute(
        """SELECT o.intent->'base_inputs' AS inputs FROM hub_base_refresh r
        JOIN hub_operation o ON o.id=r.operation_id AND o.project_id=r.project_id
        WHERE r.project_id=%s AND r.service_id=ANY(%s) AND r.commit_sha=%s
        AND r.status='failed'""",
        (pid, related, sha),
    ).fetchall()
    if failed:
        proposed = _inputs(db, pid, sid, sha, pins)
        if any(row["inputs"] == proposed for row in failed):
            return False
    if siblings.keys() <= pins.keys():
        if all(pins[key] == {"sha": sha, "source": src} for key, src in siblings.items()):
            return False
    elif not current.get("bound_sources"):
        latest = db.execute(
            """SELECT commit_sha FROM hub_base_refresh WHERE project_id=%s AND service_id=ANY(%s)
            AND status='published' ORDER BY created_at DESC LIMIT 1""",
            (pid, related),
        ).fetchone()
        if latest and latest["commit_sha"] == sha:
            return False
    # A branch can return to an older commit. Preserve the original operation and its
    # evidence, but allow a fresh request for that revision after an intervening tip.
    return bool(
        db.execute(
            """INSERT INTO hub_base_refresh(project_id,service_id,commit_sha) VALUES (%s,%s,%s)
        ON CONFLICT(project_id,service_id,commit_sha) DO UPDATE SET
        status='queued', operation_id=NULL, created_at=clock_timestamp()
        WHERE hub_base_refresh.status IN ('superseded','published','failed') RETURNING service_id""",
            (pid, sid, sha),
        ).fetchone()
    )


def tracked_sources(db, access):
    """Return one service per managed mainline. No provider calls inside this transaction."""
    pid = access.project_id
    require(grant(db, access.actor_id, pid, "owner") == access)
    return db.execute(
        """SELECT DISTINCT ON (s.source->>'repo',s.source->>'branch')
        s.id,s.version,s.source,s.source_generation,f.epoch FROM hub_trackable_source s
        JOIN hub_base b ON b.project_id=s.project_id
        JOIN hub_feature f ON f.project_id=s.project_id AND f.feature='tasks' AND f.enabled
        WHERE s.project_id=%s
        ORDER BY s.source->>'repo',s.source->>'branch',s.source_generation IS NULL,s.id""",
        (pid,),
    ).fetchall()


def track(db, access, source, sha):
    pid, sid = access.project_id, source["id"]
    _lock_project(db, pid)
    require(grant(db, access.actor_id, pid, "owner") == access)
    match = db.execute(
        """SELECT 1 FROM hub_feature WHERE project_id=%s AND feature='tasks'
        AND epoch=%s AND enabled FOR SHARE""",
        (pid, source["epoch"]),
    ).fetchone()
    if not match or not _still_tracked(db, pid, sid, source):
        return False
    return queue_tip(db, pid, sid, sha)


def _still_tracked(db, pid, sid, prior):
    svc = service(db, pid, sid)
    return (
        svc["version"] == prior["version"]
        and svc["source"] == prior["source"]
        and sources.still_current(db, svc, prior["source_generation"])
    )


def stage_pending(database, pid, actor_id, tip):
    """Read the provider outside the transaction, then fence changes to the selected source."""
    with database.connect() as db, db.transaction():
        owner = grant(db, actor_id, pid, "owner")
        pending = db.execute(
            """SELECT r.service_id,s.version,s.source,s.source_generation,f.epoch FROM hub_base_refresh r
            JOIN hub_trackable_source s ON s.project_id=r.project_id AND s.id=r.service_id
            JOIN hub_feature f ON f.project_id=r.project_id AND f.feature='tasks' AND f.enabled
            WHERE r.project_id=%s AND r.status='queued' AND NOT EXISTS (
              SELECT 1 FROM hub_base_refresh WHERE project_id=r.project_id AND status='dispatched')
            ORDER BY r.created_at,r.service_id,r.commit_sha LIMIT 1""",
            (pid,),
        ).fetchone()
    if not pending:
        return None
    sid = pending["service_id"]
    current = _tip(tip, pid, sid)
    with database.connect() as db, db.transaction():
        _lock_project(db, pid)
        if not db.execute(
            """SELECT 1 FROM hub_feature WHERE project_id=%s AND feature='tasks'
            AND enabled AND epoch=%s FOR SHARE""",
            (pid, pending["epoch"]),
        ).fetchone() or not _still_tracked(db, pid, sid, pending):
            return None
        return stage(db, owner, lambda *_: current, expected_service=sid)


def stage(db, access, tip, *, expected_service=None):
    pid = access.project_id
    if grant(db, access.actor_id, pid, "owner") != access:
        raise PermissionError("project owner access required")
    _lock_project(db, pid)
    if db.execute(
        "SELECT 1 FROM hub_base_refresh WHERE project_id=%s AND status='dispatched'", (pid,)
    ).fetchone():
        return None
    request = db.execute(
        """SELECT r.service_id,r.commit_sha FROM hub_base_refresh r
        JOIN hub_trackable_source s ON s.project_id=r.project_id AND s.id=r.service_id
        WHERE r.project_id=%s AND r.status='queued'
        ORDER BY r.created_at,r.service_id,r.commit_sha LIMIT 1 FOR UPDATE OF r""",
        (pid,),
    ).fetchone()
    if not request:
        return None
    sid, sha = request["service_id"], request["commit_sha"]
    if expected_service is not None and expected_service != sid:
        return None
    where = " WHERE project_id=%s AND service_id=%s AND commit_sha=%s"
    current = _tip(tip, pid, sid)
    if current != sha:
        db.execute("UPDATE hub_base_refresh SET status='superseded'" + where, (pid, sid, sha))
        queue_tip(db, pid, sid, current)
        return None
    return _dispatch(db, access, sid, sha, "base")


def _inputs(db, pid, sid, sha, pins):
    """Pin independent repositories to the last published Base or their first verified tip."""
    catalog = sources.base_catalog(db, pid)

    def branch(svc):
        return (svc["source"]["repo"], svc["source"]["branch"])

    primary = branch(catalog[sid][0])
    commits = {primary: sha}
    for key, (svc, _, tip) in catalog.items():
        pin = pins.get(key)
        if tip and branch(svc) != primary and pin and pin["source"] == svc["source"]:
            require(
                commits.setdefault(branch(svc), pin["sha"]) == pin["sha"],
                409,
                "source",
                "Inconsistent prior Base commits",
            )
    approved = set(commits)
    inputs = {}
    for key, (svc, binding, tip) in catalog.items():
        inputs[key] = {"binding": binding}
        if tip:
            pair = branch(svc)
            chosen = commits.setdefault(pair, tip)
            require(pair in approved or chosen == tip, 409, "source", "Refresh conflicting branch tips")
            inputs[key]["sha"] = chosen
    return inputs


def _dispatch(db, access, sid, sha, kind):
    pid = access.project_id
    version, eid = _next_version(db, pid), uid("env")
    db.execute(
        "INSERT INTO hub_environment(id,project_id,name,kind,status) "
        "VALUES(%s,%s,%s,'development_base','queued')",
        (eid, pid, f"development-base-v{version}-{eid}"),
    )
    intent = dict(commit_sha=sha, version=version)
    prior = _current_base(db, pid)
    # Never let the choice of primary service switch a bound project to a legacy provider.
    if (
        prior.get("bound_sources")
        or db.execute(
            """SELECT 1 FROM hub_source_access WHERE project_id=%s
        AND (%s OR state='active' OR service_id=%s) LIMIT 1""",
            (pid, kind == "base_init", sid),
        ).fetchone()
    ):
        intent["base_inputs"] = _inputs(db, pid, sid, sha, prior.get("sources", {}))
    oid = enqueue(
        db,
        access,
        f"base:{pid}:{sid}:{sha}:{eid}",
        kind,
        eid,
        intent,
        sid=sid,
    )
    db.execute(
        """UPDATE hub_base_refresh SET status='dispatched',operation_id=%s
        WHERE project_id=%s AND service_id=%s AND commit_sha=%s""",
        (oid, pid, sid, sha),
    )
    return oid


class Publisher:
    def __init__(self, builder, tip, *, platform=None):
        self.builder, self.tip, self.platform = builder, tip, platform

    def _result(self, op, result, guard=None):
        if self.platform is None:
            return _receipt(op, result)
        _verify_machine(op, result)
        revision(result["services"])
        point = self.platform.checkpoint(op, result["machine_id"], guard)
        if point is None and guard is None:
            return None
        manifest = point["manifest"]
        _check(
            point["operation_id"] == manifest["capture_id"] == op["id"]
            and manifest["environment_id"] == op["environment_id"]
            and manifest["generation"] == op["generation"]
            and manifest["ready"] is True,
            "checkpoint scope changed",
        )
        receipt = _receipt(
            op,
            dict(
                result,
                point_id=point["point_id"],
                captured_at=point["captured_at"].isoformat(),
                memory=manifest["memory"],
                disks=manifest["disks"],
            ),
        )
        return receipt | {k: manifest[k] for k in ("capture_id", "host", "frozen")}

    def apply(self, op, guard):
        _check(op["kind"] != "base_init" or self.platform is not None, "initial base needs a platform")
        current = _tip(self.tip, op["project_id"], op["service_id"])
        if current != op["intent"]["commit_sha"]:
            # Nothing was provisioned. Record this result so the owner can pin a new tip.
            return dict(
                operation_id=op["id"],
                generation=op["generation"],
                digest=op["digest"],
                external_id="superseded/" + op["id"],
                superseded=True,
                tip=current,
            )
        guard()
        return self._result(op, self.builder.build(op, guard), guard)

    def lookup(self, op):
        _check(op["kind"] != "base_init" or self.platform is not None, "initial base needs a platform")
        result = self.builder.lookup(op)
        return None if result is None else self._result(op, result)

    def project(self, db, op, receipt):
        # A rejected publication stays 'dispatched' and blocks this project's queue
        # until the job owner resolves it.
        pid, eid, sid = op["project_id"], op["environment_id"], op["service_id"]
        sha, version = op["intent"]["commit_sha"], op["intent"]["version"]
        if receipt.get("superseded"):
            _check(
                receipt["tip"] != sha and receipt["external_id"] == "superseded/" + op["id"],
                "invalid tip",
            )
            _lock_project(db, pid)
            db.execute("UPDATE hub_environment SET status='superseded' WHERE id=%s", (eid,))
            _supersede(db, op, receipt["tip"])
            return
        captured = _verify(op, receipt)
        _check(all(receipt.get(k) == op[k] for k in ("generation", "digest")), "stale receipt")
        _check(receipt.get("external_id") == receipt["machine_id"], "machine mismatch")
        _lock_project(db, pid)
        if "base_inputs" in op["intent"]:
            sources.check_base_catalog(db, op)
        # The queued job is represented by its dispatched request and queued environment.
        job = db.execute(
            "SELECT 1 FROM hub_base_refresh WHERE project_id=%s AND service_id=%s "
            "AND commit_sha=%s AND operation_id=%s AND status='dispatched' FOR UPDATE",
            (pid, sid, sha, op["id"]),
        ).fetchone()
        env = db.execute(
            "SELECT 1 FROM hub_environment WHERE id=%s AND project_id=%s AND generation=%s "
            "AND kind='development_base' AND status='queued' FOR UPDATE",
            (eid, pid, op["generation"]),
        ).fetchone()
        _check(job and env, "job is no longer publishable")
        _check(version == _next_version(db, pid), "base version moved")
        current = _tip(self.tip, pid, sid)
        rid = save_revision(db, pid, revision(receipt["services"]))
        db.execute(
            "INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation) "
            "VALUES('vm',%s,%s,%s,%s)",
            (receipt["external_id"], pid, eid, op["generation"]),
        )
        db.execute("UPDATE hub_environment SET status='ready',revision_id=%s WHERE id=%s", (rid, eid))
        manifest = dict(
            environment_id=eid,
            revision_id=rid,
            generation=op["generation"],
            memory=receipt["memory"],
            disks=receipt["disks"],
            ready=True,
            synthetic_only=True,
            production_access=False,
            commit_sha=sha,
            sources=source_pins(db, pid, sid, sha, receipt.get("source_commits", {})),
        )
        if "base_inputs" in op["intent"]:
            manifest["bound_sources"] = True
        if self.platform is not None:
            _check(receipt["capture_id"] == op["id"], "capture changed")
            manifest.update({k: receipt[k] for k in ("capture_id", "host", "frozen")})
        retain(db, pid, eid, receipt["point_id"], manifest, captured)
        if current != sha:
            # Keep the known allocation available for explicit cleanup. Never
            # promote a stale build or stall a newer commit behind it.
            db.execute("UPDATE hub_environment SET status='superseded' WHERE id=%s", (eid,))
            _supersede(db, op, current)
            return
        recommend(db, pid, version, receipt["point_id"])
        db.execute("UPDATE hub_base_refresh SET status='published' WHERE operation_id=%s", (op["id"],))


def _supersede(db, op, current):
    db.execute("UPDATE hub_base_refresh SET status='superseded' WHERE operation_id=%s", (op["id"],))
    if op["kind"] == "base":
        queue_tip(db, op["project_id"], op["service_id"], current)
