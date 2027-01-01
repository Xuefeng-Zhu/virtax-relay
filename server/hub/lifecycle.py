"""Stable project revisions, per-project rollout and writable environment ownership."""

from datetime import timedelta

from psycopg.types.json import Jsonb

from ..db import uid
from .catalog import environment
from .identity import audit, digest, require

FEATURES = {
    "tasks",
    "previews",
    "pr",
    "release",
    "recovery",
    "investigation",
    "compensation",
    "rolling_snapshots",
}
GATED = {
    "base": "tasks",
    "fork": "tasks",
    "qa": "tasks",
    "reproduce": "tasks",
    "agent": "tasks",
    "resume": "tasks",
    "sync": "tasks",
    "restore": "tasks",
    "archive_freeze": "tasks",
    "archive_release": "tasks",
    "suspend": "tasks",
    "preview": "previews",
    "preview_resume": "previews",
    "preview_suspend": "previews",
    "integrate": "pr",
    "deliver": "pr",
    "build": "release",
    "deploy": "release",
    "recover": "recovery",
    "investigate": "investigation",
    "capture": "investigation",
    "notify": "recovery",
    "page": "recovery",
    "compensate": "compensation",
}


def enable(db, access, feature, enabled, evidence):
    """Operator-only rollout. Called with the verified receipt from a rehearsal."""
    require(
        access.role == "owner" and feature in FEATURES and evidence,
        403,
        "denied",
        "Verified project gate required",
    )
    pid = access.project_id
    db.execute("SELECT id FROM hub_project WHERE id=%s FOR UPDATE", (pid,))
    row = db.execute(
        """INSERT INTO hub_feature(project_id,feature,enabled,evidence) VALUES (%s,%s,%s,%s)
      ON CONFLICT(project_id,feature) DO UPDATE SET enabled=excluded.enabled,epoch=hub_feature.epoch+1,
      evidence=excluded.evidence RETURNING epoch""",
        (pid, feature, enabled, evidence),
    ).fetchone()
    db.execute(
        """UPDATE hub_project SET dispatch_enabled=EXISTS(SELECT 1 FROM hub_feature WHERE
        project_id=%s AND enabled) WHERE id=%s""",
        (pid, pid),
    )
    audit(db, access.actor_id, pid, "gate", pid, feature=feature, enabled=enabled, epoch=row["epoch"])
    return row["epoch"]


def epoch(db, pid, kind):
    if kind == "base_init":
        # A new project has no task gate yet. Any operator decision, including
        # an explicit disable, fences this one-time staging path.
        require(db.execute("SELECT id FROM hub_project WHERE id=%s FOR UPDATE", (pid,)).fetchone())
        require(
            not db.execute(
                """SELECT 1 FROM hub_feature WHERE project_id=%s AND feature='tasks'
                UNION ALL SELECT 1 FROM hub_base WHERE project_id=%s""",
                (pid, pid),
            ).fetchone(),
            409,
            "initialized",
            "Base initialization is closed",
        )
        return 0
    feature = GATED.get(kind)
    if feature:
        return require(
            db.execute(
                """SELECT epoch FROM hub_feature WHERE project_id=%s AND feature=%s
            AND enabled FOR SHARE""",
                (pid, feature),
            ).fetchone(),
            409,
            "disabled",
            f"{feature} disabled for project",
        )["epoch"]


def save_revision(db, pid, manifest):
    checksum = digest(manifest)
    rid = "rev_" + digest([pid, checksum])
    db.execute(
        """INSERT INTO hub_revision(id,project_id,digest,manifest) VALUES (%s,%s,%s,%s)
        ON CONFLICT DO NOTHING""",
        (rid, pid, checksum, Jsonb(manifest)),
    )
    return rid


def retain(db, pid, eid, point_id, manifest, captured_at, expires_at=None):
    env = environment(db, pid, eid, lock=True, internal=True)
    require(
        env["revision_id"]
        and manifest.get("memory")
        and manifest.get("ready") is True
        and manifest.get("generation") == env["generation"]
        and manifest.get("environment_id") == eid
        and manifest.get("revision_id") == env["revision_id"]
        and {"boot", "postgres", "redis"} <= set(manifest.get("disks", {}))
        and all(manifest["disks"].values()),
        409,
        "incomplete",
        "Missing point evidence",
    )
    active = {
        r["external_id"]
        for r in db.execute(
            """SELECT external_id FROM hub_resource
        WHERE environment_id=%s AND generation=%s AND kind='disk' AND released_at IS NULL""",
            (eid, env["generation"]),
        )
    }
    require(
        not active or active == set(manifest["disks"].values()), 409, "incomplete", "Disk set changed"
    )
    db.execute(
        """INSERT INTO hub_point(id,project_id,environment_id,generation,revision_id,manifest,captured_at,expires_at,status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'ready') ON CONFLICT DO NOTHING""",
        (
            point_id,
            pid,
            eid,
            env["generation"],
            env["revision_id"],
            Jsonb(manifest),
            captured_at,
            expires_at,
        ),
    )
    saved = point(db, pid, point_id)
    require(
        saved["manifest"] == manifest
        and saved["captured_at"] == captured_at
        and saved["expires_at"] == expires_at,
        409,
        "conflict",
        "Point changed",
    )


def point(db, pid, point_id):
    return require(
        db.execute(
            """SELECT * FROM hub_point WHERE project_id=%s AND id=%s AND status='ready'
          AND (expires_at IS NULL OR expires_at>clock_timestamp()) FOR SHARE""",
            (pid, point_id),
        ).fetchone(),
        409,
        "point",
        "No usable snapshot",
    )


def recommend(db, pid, version, point_id):
    snap = point(db, pid, point_id)
    source = environment(db, pid, snap["environment_id"])
    require(
        source["kind"] == "development_base"
        and source["status"] == "ready"
        and source["generation"] == snap["generation"]
        and source["revision_id"] == snap["revision_id"]
        and snap["manifest"].get("synthetic_only") is True
        and snap["manifest"].get("production_access") is False,
        409,
        "unsafe",
        "Development Base requires a clean, verified environment",
    )
    require(
        db.execute(
            """INSERT INTO hub_base VALUES (%s,%s,%s) ON CONFLICT(project_id)
        DO UPDATE SET version=excluded.version,point_id=excluded.point_id
        WHERE hub_base.version<excluded.version OR (hub_base.version=excluded.version AND hub_base.point_id=excluded.point_id)
        RETURNING version""",
            (pid, version, point_id),
        ).fetchone(),
        409,
        "stale",
        "Baseline changed",
    )


def fork(db, pid, kind, name, point_id, *, archive_source=None):
    snap = point(db, pid, point_id)
    origin = environment(db, pid, snap["environment_id"], internal=True)
    allowed = {
        "task": {"development_base", "task"},
        "qa": {"task"},
        "preview": {"task", "qa"},
        "integration": {"development_base"},
        "investigation": {"production"},
    }
    if archive_source is not None:
        require(
            origin["id"] == archive_source
            and origin["kind"] == kind
            and kind in ("task", "preview")
            and db.execute(
                """SELECT 1 FROM hub_archive WHERE environment_id=%s AND point_id=%s
                    AND status='retained' AND expires_at>clock_timestamp() FOR SHARE""",
                (archive_source, point_id),
            ).fetchone(),
            410,
            "expired",
            "Recovery window closed",
        )
    else:
        require(origin["kind"] in allowed[kind], 409, "unsafe", "Invalid lineage")
        require(
            not db.execute("SELECT 1 FROM hub_archive WHERE point_id=%s", (point_id,)).fetchone(),
            410,
            "archive",
            "Use an authorized archive restore",
        )
    eid = uid("env")
    db.execute(
        """INSERT INTO hub_environment(id,project_id,name,kind,status,revision_id,source_point)
        VALUES (%s,%s,%s,%s,'queued',%s,%s)""",
        (eid, pid, name, kind, snap["revision_id"], point_id),
    )
    return eid


def archive(db, task, snapshots, now):
    """Compute is released by the worker only after every stateful environment has a verified Point."""
    require(task["status"] in ("abandoned", "merged"), 409, "archive", "Merge or abandon first")
    expected = {
        r["preview_id"]
        for r in db.execute(
            "SELECT preview_id FROM hub_candidate WHERE task_id=%s AND preview_id IS NOT NULL",
            (task["id"],),
        )
    }
    if task["environment_id"]:
        expected.add(task["environment_id"])
    require(
        set(snapshots) == expected,
        409,
        "incomplete",
        "Archive requires all development and shared previews",
    )
    deadline = now + timedelta(days=7)
    for eid, point_id in snapshots.items():
        snap = point(db, task["project_id"], point_id)
        env = environment(db, task["project_id"], eid, lock=True)
        require(
            snap["environment_id"] == eid
            and snap["generation"] == env["generation"]
            and env["status"] == "suspended"
            and (not snap["expires_at"] or snap["expires_at"] >= deadline),
            409,
            "archive",
            "Archive state not preserved",
        )
        require(
            db.execute(
                """INSERT INTO hub_archive VALUES (%s,%s,%s,%s,%s,'retained')
            ON CONFLICT(task_id,environment_id) DO UPDATE SET point_id=excluded.point_id
            WHERE hub_archive.point_id=excluded.point_id AND hub_archive.status='retained'
            RETURNING point_id""",
                (task["id"], eid, point_id, now, deadline),
            ).fetchone(),
            409,
            "archive",
            "Cannot replace an archive",
        )
    db.execute(
        """UPDATE hub_task SET expires_at=coalesce(expires_at,%s) WHERE id=%s""", (deadline, task["id"])
    )


def retained(db, access, tid, eid, now):
    from .identity import grant

    require(grant(db, access.actor_id, access.project_id) == access)
    return require(
        db.execute(
            """SELECT a.point_id FROM hub_archive a JOIN hub_task t ON t.id=a.task_id
        WHERE t.project_id=%s AND a.task_id=%s AND a.environment_id=%s AND a.status='retained'
        AND %s<a.expires_at FOR SHARE OF a""",
            (access.project_id, tid, eid, now),
        ).fetchone(),
        410,
        "expired",
        "Recovery window closed",
    )["point_id"]


def release_expired(db, now, *, pid=None):
    return db.execute(
        """UPDATE hub_archive SET status='cleanup_due' WHERE expires_at<=%s AND status='retained'
        AND (%s::text IS NULL OR task_id IN (SELECT id FROM hub_task WHERE project_id=%s))
        RETURNING task_id,point_id,environment_id""",
        (now, pid, pid),
    ).fetchall()
