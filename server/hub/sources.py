"""Project-bound GitHub App grants, distinct from service declarations and credentials."""

import re

from psycopg.types.json import Jsonb

from ..hub_build import BuildError, authorize_source
from .catalog import service
from .identity import audit, digest, grant, require

SOURCE_JOBS = frozenset(
    {"fork", "agent", "deliver", "base", "base_init", "integrate", "build", "sync", "reproduce"}
)
SOURCE_ACTIONS = frozenset({"plan", "approve_plan", "sync", "revise", "open_pr", "check_pr", "accept"})


def _owner(db, access):
    require(
        grant(db, access.actor_id, access.project_id, "owner") == access,
        403,
        "revoked",
        "Project access changed",
    )


def _row(db, pid, sid, *, lock=False):
    return db.execute(
        """SELECT a.*,a.expires_at>clock_timestamp() AS fresh
        FROM hub_source_access a WHERE a.project_id=%s AND a.service_id=%s """
        + ("FOR UPDATE" if lock else "FOR SHARE"),
        (pid, sid),
    ).fetchone()


def _status(row, service_source):
    if row is None:
        return {"state": "unverified", "version": 0}
    state = row["state"]
    if row["source"] != service_source:
        state = "changed"
    elif state in ("active", "pending") and not row["fresh"]:
        state = "expired"
    return dict(
        state=state,
        version=row["version"],
        checked_at=row["checked_at"].isoformat(),
        expires_at=row["expires_at"].isoformat(),
        tip=row["tip"] if state in ("active", "pending") else None,
    )


def public_status(db, access, sid):
    source = service(db, access.project_id, sid)["source"]
    require(source["type"] == "github", 409, "source", "Select a repository service")
    return _status(_row(db, access.project_id, sid), source)


def attach(db, pid, services):
    """Batch the project's access and build status. Never expose provider credentials."""
    grants = {
        row["service_id"]: row
        for row in db.execute(
            "SELECT *,expires_at>clock_timestamp() AS fresh FROM hub_source_access WHERE project_id=%s",
            (pid,),
        )
    }
    builds = {
        row["service_id"]: row
        for row in db.execute(
            """SELECT DISTINCT ON (s.sid) s.sid AS service_id, s.sha AS commit_sha,
                CASE WHEN r.status='failed' THEN r.status
                     WHEN r.status='dispatched' OR o.status='denied' THEN o.status
                    ELSE r.status END AS status
            FROM hub_base_refresh r
            LEFT JOIN hub_operation o ON o.project_id=r.project_id AND o.id=r.operation_id
            CROSS JOIN LATERAL (
                SELECT r.service_id AS sid,r.commit_sha AS sha
                UNION ALL
                SELECT key,value->>'sha' FROM jsonb_each(o.intent->'base_inputs')
                WHERE key<>r.service_id AND value->>'sha' IS NOT NULL
            ) s
            WHERE r.project_id=%s ORDER BY s.sid,r.created_at DESC,r.commit_sha""",
            (pid,),
        )
    }
    for item in services:
        if item["source"]["type"] == "github":
            item["repository_access"] = _status(grants.get(item["id"]), item["source"])
            if build := builds.get(item["id"]):
                item["base_build"] = {"sha": build["commit_sha"], "status": build["status"]}


def _binding(svc, installation_id, repo_id, generation):
    config = svc["source"]
    require(config["type"] == "github", 409, "source", "Select a repository service")
    require(
        all(type(i) is int and 0 < i < 2**63 for i in (installation_id, repo_id)),
        422,
        "source",
        "Invalid repository or installation ID",
    )
    bound = dict(
        service=svc["name"],
        project_id=svc["project_id"],
        kind="github",
        installation_id=installation_id,
        repo_id=repo_id,
        generation=generation,
        repo=config["repo"],
        branch=config["branch"],
        directory=config["path"],
    )
    value = dict(
        active=True,
        source=bound,
        project_id=svc["project_id"],
        installation_id=installation_id,
        generation=generation,
        repositories=[{k: bound[k] for k in ("repo_id", "repo", "branch", "directory")}],
    )
    try:
        authorize_source(bound, value)
    except BuildError:
        require(False, 422, "source", "Unsupported repository, service, branch or root directory")
    return value


def due(db, access):
    """Only approved, unexpired bindings of this project are eligible for automatic renewal."""
    _owner(db, access)
    return db.execute(
        """SELECT a.service_id, a.installation_id, a.repo_id, a.version
           FROM hub_source_access a JOIN hub_service s
           ON s.project_id=a.project_id AND s.id=a.service_id AND s.source=a.source
           WHERE a.project_id=%s AND a.state='active'
             AND a.expires_at > clock_timestamp()
             AND a.expires_at <= statement_timestamp()+interval '15 minutes'
           ORDER BY a.expires_at,a.service_id LIMIT 16""",
        (access.project_id,),
    ).fetchall()


def verify(database, access, sid, *, installation_id, repo_id, app_jwt, renewal_version=None):
    """Verify on the operator's machine, then publish only against the same service and grant."""
    from .app_source import probe

    pid = access.project_id
    with database.connect() as db, db.transaction():
        _owner(db, access)
        svc = service(db, pid, sid)
        prior = _row(db, pid, sid)
    version = prior["version"] if prior else 0
    same = prior and (prior["installation_id"], prior["repo_id"], prior["source"]) == (
        installation_id,
        repo_id,
        svc["source"],
    )

    def renewable(row):
        if renewal_version is not None:
            require(
                same and version == renewal_version and row["fresh"] and row["state"] == "active",
                409,
                "changed",
                "Repository access no longer eligible for renewal",
            )

    renewable(prior)
    generation = prior["generation"] if same else (prior["generation"] + 1 if prior else 1)
    source = _binding(svc, installation_id, repo_id, generation)["source"]

    def unchanged(db, *, lock=False):
        _owner(db, access)
        if lock:
            db.execute("SELECT id FROM hub_service WHERE project_id=%s AND id=%s FOR UPDATE", (pid, sid))
        current = service(db, pid, sid)
        row = _row(db, pid, sid, lock=lock)
        require(
            svc["version"] == current["version"]
            and svc["source"] == current["source"]
            and version == (row["version"] if row else 0),
            409,
            "changed",
            "Service or installation changed during verification",
        )
        renewable(row)
        return row

    def guard():
        with database.connect() as db, db.transaction():
            unchanged(db)

    try:
        tip = probe(source, app_jwt, guard)
        require(isinstance(tip, str) and re.fullmatch("[a-f0-9]{40}", tip))
    except Exception:
        # A stale or failing probe must never reinstate access or disable an unrelated grant.
        if same and prior["state"] in ("pending", "active"):
            with database.connect() as db, db.transaction():
                unchanged(db, lock=True)
                _withdraw(db, access, sid, "unavailable")
        tip = None
    require(tip, 409, "verification", "Repository verification failed")
    with database.connect() as db, db.transaction():
        row = unchanged(db, lock=True)
        renew = same and row["fresh"] and row["state"] == "active"
        if same and not renew:
            generation += 1
        state = "active" if renew else "pending"
        db.execute(
            """INSERT INTO hub_source_access
            (project_id,service_id,installation_id,repo_id,source,generation,version,state,
             tip,checked_at,expires_at,approved_by)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,statement_timestamp(),
                   statement_timestamp()+interval '1 hour',%s)
            ON CONFLICT(project_id,service_id) DO UPDATE SET
              installation_id=excluded.installation_id,repo_id=excluded.repo_id,
              source=excluded.source,generation=excluded.generation,version=excluded.version,
              state=excluded.state,tip=excluded.tip,checked_at=excluded.checked_at,
              expires_at=excluded.expires_at,approved_by=excluded.approved_by""",
            (
                pid,
                sid,
                installation_id,
                repo_id,
                Jsonb(svc["source"]),
                generation,
                version + 1,
                state,
                tip,
                row["approved_by"] if renew else None,
            ),
        )
        audit(db, access.actor_id, pid, "source.verified", sid, version=version + 1, state=state)
        return public_status(db, access, sid)


def _withdraw(db, access, sid, state):
    db.execute(
        """UPDATE hub_source_access SET state=%s,version=version+1,
        generation=generation+1,approved_by=NULL WHERE project_id=%s AND service_id=%s""",
        (state, access.project_id, sid),
    )
    audit(db, access.actor_id, access.project_id, "source." + state, sid)


def decide(db, access, sid, action, version):
    _owner(db, access)
    pid = access.project_id
    svc = service(db, pid, sid)
    row = _row(db, pid, sid, lock=True)
    require(
        row and type(version) is int and version == row["version"],
        409,
        "changed",
        "Repository access changed. Refresh and review it again.",
    )
    if action == "approve":
        require(
            _status(row, svc["source"])["state"] == "pending",
            409,
            "verification",
            "Verify this repository before approving access",
        )
        db.execute(
            """UPDATE hub_source_access SET state='active',version=version+1,approved_by=%s
            WHERE project_id=%s AND service_id=%s""",
            (access.actor_id, pid, sid),
        )
        audit(db, access.actor_id, pid, "source.approved", sid, version=version + 1)
    else:
        require(action == "revoke" and row["state"] != "revoked", 409, "state", "Already disconnected")
        _withdraw(db, access, sid, "revoked")
    return public_status(db, access, sid)


def revoke(db, access, sid, version):
    return decide(db, access, sid, "revoke", version)


def generation(db, pid, sid):
    """Legacy projects may use a separately configured provider. Never fall back after onboarding."""
    row = _row(db, pid, sid)
    if row is None:
        return None
    require(
        _status(row, service(db, pid, sid)["source"])["state"] == "active",
        409,
        "source",
        "Repository access required. Check project settings.",
    )
    return row["generation"]


def still_current(db, svc, expected):
    """Fence a provider read against both service configuration and repository grant changes."""
    row = _row(db, svc["project_id"], svc["id"])
    if row is None:
        return expected is None
    return row["generation"] == expected and _status(row, svc["source"])["state"] == "active"


def base_catalog(db, pid):
    """All service declarations and live read grants, locked for this transaction only."""
    services = db.execute(
        """SELECT id,name,kind,source,config,version FROM hub_service
        WHERE project_id=%s ORDER BY id FOR SHARE""",
        (pid,),
    ).fetchall()
    grants = {
        r["service_id"]: r
        for r in db.execute(
            """SELECT *,expires_at>clock_timestamp() AS fresh FROM hub_source_access
        WHERE project_id=%s ORDER BY service_id FOR SHARE""",
            (pid,),
        )
    }
    catalog = {}
    for svc in services:
        sid = svc["id"]
        row = None
        if svc["source"]["type"] == "github":
            row = grants.get(sid)
            require(
                _status(row, svc["source"])["state"] == "active",
                409,
                "source",
                "Approve every repository before building the Base",
            )
        # Grant renewal can change the observed tip without changing access.
        binding = [row[k] for k in ("installation_id", "repo_id", "generation")] if row else None
        catalog[sid] = (svc, digest([svc, binding]), row["tip"] if row else None)
    return catalog


def check_base_catalog(db, op):
    catalog = base_catalog(db, op["project_id"])
    inputs = op["intent"]["base_inputs"]
    require(
        catalog.keys() == inputs.keys()
        and all(fingerprint == inputs[sid]["binding"] for sid, (_, fingerprint, _) in catalog.items()),
        409,
        "source",
        "Base service or repository access changed",
    )
    return {sid: svc for sid, (svc, _, _) in catalog.items()}


class Registry:
    """Worker adapter for BranchTip, AppSource, Editors and GitHubDelivery."""

    def __init__(self, database):
        self.database = database

    def _read(self, db, pid, sid):
        svc = service(db, pid, sid)
        row = _row(db, pid, sid)
        require(
            _status(row, svc["source"])["state"] == "active",
            409,
            "source",
            "Repository access unavailable",
        )
        return _binding(svc, row["installation_id"], row["repo_id"], row["generation"])

    def read(self, pid, sid):
        with self.database.connect() as db, db.transaction():
            return self._read(db, pid, sid)

    def source(self, pid, sid):
        return self.read(pid, sid)["source"]

    def __call__(self, op, *, service_id=None):
        from .jobs import check

        with self.database.connect() as db, db.transaction():
            current = db.execute(
                "SELECT * FROM hub_operation WHERE id=%s AND project_id=%s", (op["id"], op["project_id"])
            ).fetchone()
            require(
                current and current == op and current["status"] in ("running", "held"),
                409,
                "source",
                "Source operation no longer active",
            )
            check(db, current)
            if service_id is not None:
                require(
                    current["kind"] in ("base_init", "base")
                    and current["intent"].get("base_inputs", {}).get(service_id, {}).get("sha"),
                    409,
                    "source",
                    "Service is not part of this Base build",
                )
                return self._read(db, current["project_id"], service_id)
            value = self._read(db, op["project_id"], op["service_id"])
        require(
            op["kind"] in SOURCE_JOBS and op.get("source_generation") == value["generation"],
            409,
            "source",
            "Repository authorization changed",
        )
        if op["kind"] in ("agent", "deliver"):
            value["write_repo_id"] = value["source"]["repo_id"]
        return value


def task_issue(db, task):
    """Existing separately administered workers keep their own grant checks until enrollment."""
    pid, sid = task["project_id"], task["service_id"]
    row = _row(db, pid, sid)
    if row is None:
        return None
    svc = service(db, pid, sid)
    if _status(row, svc["source"])["state"] != "active":
        return "Repository access required."
    if task["before_point"]:
        # Revising clears candidate_id, but the checkout at this Point is still pinned.
        prior = db.execute(
            """SELECT manifest->'source' AS source FROM hub_candidate
                WHERE project_id=%s AND task_id=%s AND source_point=%s
                ORDER BY version DESC LIMIT 1""",
            (pid, task["id"], task["before_point"]),
        ).fetchone()
        if prior:
            current = _binding(svc, row["installation_id"], row["repo_id"], row["generation"])
            if prior["source"] != current["source"]:
                return "Repository access changed after this checkout. Start a new task."
    return None


def cancel_queued(db, op):
    """Return undispatched operations to a reviewable state. Never rewind a dispatched job."""
    kind, pid, sid, eid, oid = (
        op[k] for k in ("kind", "project_id", "service_id", "environment_id", "id")
    )
    reason = "Repository authorization changed. Review access in project settings."
    if kind in ("base", "base_init"):
        db.execute(
            """UPDATE hub_base_refresh SET status='superseded'
                    WHERE project_id=%s AND service_id=%s AND operation_id=%s AND status='dispatched'""",
            (pid, sid, oid),
        )
        db.execute(
            """UPDATE hub_environment SET status='superseded',reason=%s
                  WHERE project_id=%s AND id=%s AND kind='development_base' AND status='queued'""",
            (reason, pid, eid),
        )
        return
    task = db.execute(
        """SELECT * FROM hub_task WHERE project_id=%s AND id=%s AND service_id=%s
                      AND environment_id=%s AND run_id=%s FOR UPDATE""",
        (pid, op["intent"].get("task_id"), sid, eid, oid),
    ).fetchone()
    if not task:
        return
    if kind == "fork" and task["status"] == "planning":
        if not db.execute(
            """UPDATE hub_environment SET status='retired',source_point=NULL
            WHERE project_id=%s AND id=%s AND kind='task' AND status='queued' AND generation=%s
            AND NOT EXISTS(SELECT 1 FROM hub_resource WHERE environment_id=%s)
            AND NOT EXISTS(SELECT 1 FROM hub_operation WHERE environment_id=%s AND id<>%s)
            RETURNING id""",
            (pid, eid, op["generation"], eid, eid, oid),
        ).fetchone():
            return
        db.execute(
            """UPDATE hub_task SET environment_id=NULL,branch_id=NULL,base_point=NULL,base_version=NULL
                    WHERE id=%s""",
            (task["id"],),
        )
        state = "backlog"
    elif kind == "agent" and task["status"] == "running":
        db.execute(
            "UPDATE hub_steer SET status='not_applied' WHERE run_id=%s AND status='queued'", (oid,)
        )
        state = "plan_review"
    elif kind == "sync" and task["status"] == "syncing":
        db.execute("UPDATE hub_baseline_sync SET status='denied' WHERE operation_id=%s", (oid,))
        db.execute(
            "UPDATE hub_environment SET status='suspended' WHERE id=%s AND status='syncing'", (eid,)
        )
        state = "suspended"
    elif kind == "deliver" and task["status"] == "delivering":
        state = "pr_open" if op["intent"]["action"] == "check_pr" else "accepted"
    else:
        return
    db.execute(
        """UPDATE hub_task SET status=%s,reason=%s,version=version+1,updated_at=now()
               WHERE id=%s""",
        (state, reason, task["id"]),
    )
