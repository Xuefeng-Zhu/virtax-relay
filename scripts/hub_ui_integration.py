"""Run the built Hub against a disposable real app and a private PostgreSQL socket."""

import hashlib
import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from scripts.hub_ui_baseline import ROOT


def main():
    for key in list(os.environ):
        if key not in {"PATH", "HOME", "TMPDIR", "USER", "LANG", "LC_ALL"}:
            del os.environ[key]

    from scripts.hub_ui_preview import preview_lab
    from scripts.hub_ui_worker import run_browser
    from server.db import DB
    from server.hub.identity import issue
    from server.local import postgres

    if not (ROOT / "web/dist/index.html").is_file():
        raise RuntimeError("Build the UI with npm --prefix web run build")
    (ROOT / "output").mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="hub-ui-integration-", dir=ROOT / "output"))
    print(out, flush=True)
    files = [
        *sorted((ROOT / "web/dist/assets").glob("*.*s")),
        *sorted((ROOT / "server/hub").glob("*.py")),
    ]
    files.append(ROOT / "server/hub_preview.py")
    files.extend(
        ROOT / "scripts" / name
        for name in (
            "hub_ui_integration.py",
            "hub_ui_worker.py",
            "hub_ui_preview.py",
            "browser-hub-integration.cjs",
        )
    )
    meta = {
        "started": datetime.now(UTC).isoformat(),
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "changes": subprocess.check_output(
            ["git", "status", "--short"], cwd=ROOT, text=True
        ).splitlines(),
        "sha256": {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
    }
    with (
        tempfile.TemporaryDirectory(prefix="relay-ui-", dir="/tmp") as work,
        postgres(Path(work)) as url,
    ):
        database = DB(url)
        with preview_lab(Path(work), database, meta) as lab:
            with database.connect() as db, db.transaction():
                actor, workspace, owner = issue(db, "Lab owner", workspace_name="Integration lab")
                viewer_id, _, viewer = issue(db, "Lab viewer", role="viewer", workspace_id=workspace)
            meta["exit"] = run_browser(
                database,
                actor,
                Path(work),
                out,
                dict(**lab, owner=owner, viewer=viewer, viewerId=viewer_id),
            )
        with database.connect() as db:
            meta["audit"] = db.execute(
                "SELECT event, count(*) AS total FROM hub_audit GROUP BY event"
            ).fetchall()
            meta["requests"] = db.execute("SELECT count(*) AS n FROM hub_request").fetchone()["n"]
            meta["steer"] = db.execute("SELECT run_id,branch_id,status,step FROM hub_steer").fetchall()
            meta["candidates"] = db.execute(
                "SELECT id,task_id,version,status,qa_id,preview_id FROM hub_candidate ORDER BY task_id,version"
            ).fetchall()
            meta["tasks"] = db.execute(
                "SELECT id,status,pr_status,expires_at::text FROM hub_task ORDER BY pr_status"
            ).fetchall()
            meta["reviews"] = db.execute("SELECT kind,status FROM hub_review ORDER BY kind").fetchall()
            meta["incidents"] = db.execute(
                "SELECT severity,linked_task,compensation_status,compensation_count,status,resolved FROM hub_incident"
            ).fetchall()
            meta["deployments"] = db.execute("SELECT status,version FROM hub_deployment").fetchall()
            meta["retention"] = db.execute(
                """SELECT original.kind,a.environment_id,a.expires_at-a.archived_at=interval '7 days' AS seven_days,
                   r.environment_id AS restored_id, copy.status AS restored_status,
                   copy.source_point=a.point_id AS point_matches, r.status
                   FROM hub_archive a JOIN hub_environment original ON original.id=a.environment_id
                   LEFT JOIN hub_operation r ON r.kind='restore' AND r.intent->>'archive_source'=a.environment_id
                   LEFT JOIN hub_environment copy ON copy.id=r.environment_id"""
            ).fetchall()
            meta["runtime_projection"] = db.execute(
                """SELECT d.revision_id = e.revision_id AS revision_matches,
                          (SELECT count(*) FROM hub_log WHERE environment_id=e.id) AS logs,
                          (SELECT count(*) FROM hub_production_write WHERE environment_id=e.id) AS leases
                     FROM hub_deployment d JOIN hub_environment e ON d.environment_id=e.id"""
            ).fetchone()
            if meta["exit"] == 0:
                assert len(meta["steer"]) == 1 and meta["steer"][0]["status"] == "applied"
                closed, merged = meta["tasks"]
                assert (closed["status"], closed["pr_status"], closed["expires_at"]) == (
                    "pr_closed",
                    "closed",
                    None,
                )
                assert (merged["status"], merged["pr_status"]) == ("merged", "merged")
                assert merged["expires_at"]
                assert len(meta["retention"]) == 2 and {r["kind"] for r in meta["retention"]} == {
                    "preview",
                    "task",
                }
                assert (
                    len({r[k] for r in meta["retention"] for k in ["restored_id", "environment_id"]})
                    == 4
                )
                assert all(
                    r["status"] == "completed"
                    and r["restored_status"] == "ready"
                    and r["seven_days"]
                    and r["point_matches"]
                    for r in meta["retention"]
                )
                for task, expected in [
                    (closed, ["failed", "review", "accepted"]),
                    (merged, ["accepted"]),
                ]:
                    assert [
                        c["status"] for c in meta["candidates"] if c["task_id"] == task["id"]
                    ] == expected
                assert len({c["preview_id"] for c in meta["candidates"] if c["preview_id"]}) == 3
                assert meta["guest_fixture_requests"].count(["fixed", "POST", "/orders"]) == 1
                assert meta["incidents"][0]["linked_task"] == merged["id"]
                assert meta["incidents"][0]["resolved"] and meta["incidents"][0]["status"] == "closed"
                assert meta["incidents"][0]["compensation_status"] == "completed"
                assert meta["incidents"][0]["severity"] == "P1"
                assert meta["deployments"][0]["status"] == "deployed"
                assert meta["runtime_projection"] == dict(revision_matches=True, logs=6, leases=0)
    meta["finished"] = datetime.now(UTC).isoformat()
    (out / "run.json").write_text(json.dumps(meta, indent=2) + "\n")
    return meta["exit"]


if __name__ == "__main__":
    raise SystemExit(main())
