"""Workspace and project read models. IDs always resolve inside the current project."""

from psycopg.types.json import Jsonb

from ..db import uid
from .identity import audit, require

TARGETS = {"task": "tasks", "deployment": "deployments", "compensation": "incidents"}
TABLES = {"tasks": "hub_task", "incidents": "hub_incident", "deployments": "hub_deployment"}


def record(db, pid, section, oid, *, lock=False):
    table = require(TABLES.get(section))
    return require(
        db.execute(
            f"SELECT * FROM {table} WHERE project_id=%s AND id=%s" + (" FOR UPDATE" if lock else ""),
            (pid, oid),
        ).fetchone()
    )


def request_review(db, pid, kind, oid, version, title):
    row = record(db, pid, TARGETS[kind], oid, lock=True)
    require(row["version"] == version, 409, "stale", "Target changed")
    db.execute(
        """UPDATE hub_review SET status='superseded' WHERE project_id=%s AND kind=%s
        AND target_id=%s AND version<>%s AND status='pending'""",
        (pid, kind, oid, version),
    )
    return db.execute(
        """INSERT INTO hub_review(id,project_id,kind,target_id,version,title)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(project_id,kind,target_id,version)
        DO UPDATE SET title=hub_review.title RETURNING id""",
        (uid("review"), pid, kind, oid, version, title),
    ).fetchone()["id"]


def decide(db, access, kind, row, review_id, status="approved"):
    require(access.role == "owner", 403, "forbidden", "Project owner required")
    require(
        db.execute(
            """UPDATE hub_review SET status=%s WHERE id=%s AND project_id=%s AND kind=%s
        AND target_id=%s AND version=%s AND status='pending' RETURNING id""",
            (status, review_id, access.project_id, kind, row["id"], row["version"]),
        ).fetchone(),
        409,
        "stale",
        "Review no longer pending",
    )
    audit(
        db,
        access.actor_id,
        access.project_id,
        status,
        row["id"],
        review_id=review_id,
        version=row["version"],
    )


def reviews(db, actor, pid=None):
    rows = db.execute(
        """SELECT r.* FROM hub_review r JOIN hub_member m ON r.project_id=m.project_id
        WHERE m.actor_id=%s AND m.role='owner' AND r.status='pending' AND (%s::text IS NULL OR r.project_id=%s)
        ORDER BY r.created_at,r.id""",
        (actor, pid, pid),
    ).fetchall()
    for r in rows:
        r["href"] = f"#/p/{r['project_id']}/{TARGETS[r['kind']]}/{r['target_id']}?version={r['version']}"
    return rows


def directory(db, actor):
    workspace = db.execute(
        "SELECT id,name FROM hub_workspace WHERE id=%s", (actor["workspace_id"],)
    ).fetchone()
    projects = db.execute(
        """SELECT p.id,p.name,p.workspace_id,m.role,p.monitoring,b.version AS base_version,
        CASE WHEN b.version IS NOT NULL THEN 'ready' END AS base_status,p.dispatch_enabled
        FROM hub_project p JOIN hub_member m ON m.project_id=p.id LEFT JOIN hub_base b ON b.project_id=p.id
        WHERE m.actor_id=%s AND m.role<>'revoked' ORDER BY p.created_at,p.id FOR SHARE OF m""",
        (actor["id"],),
    ).fetchall()
    return {
        "user": {"id": actor["id"], "name": actor["name"]},
        "workspaces": [dict(workspace, role=actor["role"])],
        "projects": projects,
        "reviews": reviews(db, actor["id"]),
    }


def create_project(db, actor, body):
    pid = uid("project")
    db.execute(
        "INSERT INTO hub_project(id,workspace_id,name) VALUES (%s,%s,%s)",
        (pid, body.workspace_id, body.name),
    )
    db.execute(
        "INSERT INTO hub_member(workspace_id,project_id,actor_id,role) VALUES (%s,%s,%s,'owner')",
        (body.workspace_id, pid, actor["id"]),
    )
    db.execute(
        """INSERT INTO hub_environment(id,project_id,name,kind,status)
        VALUES (%s,%s,'Production','production','unconfigured')""",
        (uid("env"), pid),
    )
    audit(db, actor["id"], pid, "project.created", pid)
    return {"id": pid, "workspace_id": body.workspace_id, "name": body.name, "role": "owner"}


def create_service(db, access, body):
    env = environment(db, access.project_id, lock=True)
    require(
        not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (env["id"],)
        ).fetchone(),
        409,
        "busy",
        "Production change in progress",
    )
    sid = uid("service")
    source = body.source.model_dump(exclude_none=True)
    config = body.config.model_dump() if body.config else {}
    db.execute(
        """INSERT INTO hub_service(id,project_id,name,kind,source,config)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (sid, access.project_id, body.name, body.kind, Jsonb(source), Jsonb(config)),
    )
    audit(db, access.actor_id, access.project_id, "service.created", sid)
    return {"id": sid, "name": body.name, "kind": body.kind, "status": "configured", "version": 1}


def service(db, pid, sid):
    return require(
        db.execute(
            "SELECT * FROM hub_service WHERE project_id=%s AND id=%s FOR SHARE", (pid, sid)
        ).fetchone()
    )


def create_task(db, access, body):
    source = service(db, access.project_id, body.service_id)["source"]
    require(source["type"] == "github", 409, "source", "A task needs one connected source repository")
    tid = uid("task")
    db.execute(
        """INSERT INTO hub_task(id,project_id,name,service_id,description) VALUES (%s,%s,%s,%s,%s)""",
        (tid, access.project_id, body.name, body.service_id, body.description),
    )
    audit(db, access.actor_id, access.project_id, "task.created", tid)
    return {"id": tid, "name": body.name, "version": 1, "status": "backlog"}


def environment(db, pid, eid=None, *, lock=False, internal=False):
    query = "SELECT * FROM hub_environment WHERE project_id=%s AND "
    query += "kind='production'" if eid is None else "id=%s"
    env = require(
        db.execute(
            query + (" FOR UPDATE" if lock else " FOR SHARE"), (pid,) if eid is None else (pid, eid)
        ).fetchone()
    )
    if not internal:
        require(env["kind"] != "investigation" and env["status"] not in ("expired", "retired"))
    return env


def collection(db, access, section, eid):
    pid = access.project_id
    if section == "reviews":
        return {"items": reviews(db, access.actor_id, pid)}
    if section == "environments":
        from .monitor import snapshot_status

        items = db.execute(
            """SELECT id,project_id,name,kind,status,reason,generation AS version,
            revision_id AS source_ref,expires_at,updated_at FROM hub_environment WHERE project_id=%s ORDER BY updated_at,id""",
            (pid,),
        ).fetchall()
        for env in items:
            if env["kind"] == "production" and (status := snapshot_status(db, env)):
                env["snapshot"] = status
        return {"items": items}
    if section == "history":
        return {
            "items": db.execute(
                """SELECT old_id AS id,version,digest,status,href FROM hub_history
          WHERE project_id=%s ORDER BY old_id,version""",
                (pid,),
            ).fetchall()
        }
    if section in ("tasks", "incidents"):
        rows = db.execute(
            f"SELECT * FROM {TABLES[section]} WHERE project_id=%s ORDER BY updated_at DESC,id", (pid,)
        ).fetchall()
        monitoring = db.execute("SELECT monitoring FROM hub_project WHERE id=%s", (pid,)).fetchone()[
            "monitoring"
        ]
        for row in rows:
            row.pop("internal", None)
            row.pop("live_preview", None)
        return {"items": rows, "monitoring": monitoring}
    require(section in ("services", "deployments"))
    env = environment(db, pid, eid)
    if section == "deployments":
        rows = db.execute(
            """SELECT id,project_id,name,service_id,environment_id,status,version,reason,
            from_version,revision_id,updated_at FROM hub_deployment WHERE project_id=%s AND environment_id=%s
            ORDER BY updated_at DESC,id""",
            (pid, env["id"]),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM hub_service WHERE project_id=%s ORDER BY name", (pid,)
        ).fetchall()
        from .sources import attach
        from .telemetry import attach_counts

        attach(db, pid, rows)
        if env["kind"] == "production":
            attach_counts(db, env, rows)
        for row in rows:
            observed = env["observed"].get(row["id"], {})
            row.update(environment_id=env["id"], status=observed.get("status", "unconfigured"))
            for field in ("version", "health", "endpoint", "dependencies", "reason", "build_status"):
                if field in observed:
                    row[field] = observed[field]
            if access.role != "owner":
                row["config"] = {k: v for k, v in row["config"].items() if k not in ("build", "start")}
    return {"items": rows, "environment_id": env["id"]}


def logs(db, access, sid, eid):
    pid = access.project_id
    service(db, pid, sid)
    env = environment(db, pid, eid)
    rows = db.execute(
        """SELECT timestamp,message,version FROM hub_log WHERE project_id=%s AND service_id=%s
        AND environment_id=%s AND generation=%s ORDER BY seq DESC LIMIT 100""",
        (pid, sid, env["id"], env["generation"]),
    ).fetchall()
    return {"items": rows[::-1], "environment_id": env["id"], "service_id": sid}
