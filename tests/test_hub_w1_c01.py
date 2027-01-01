"""Replay the same offline flow on a new and a populated, pre-placement PostgreSQL ledger."""

import hashlib
import json
import re
from pathlib import Path

import pytest
import test_workstreams as ws
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_cloud import Preview

from scripts import verify_workstream
from server import receiver
from server.app import application
from server.db import DB
from server.local import postgres

FIXTURES = Path(__file__).parent / "fixtures/hub_w1_c01"
ARCHIVE = Path(__file__).parents[1] / "examples/workstream/draft.zip"
OLD_RUN = "run_" + "1" * 32
PROFILES = {
    "owner": "atlas-owner",
    "red": "atlas-operator",
    "read": "atlas-viewer",
    "other": "cedar-owner",
    "blue": "cedar-operator",
}
SPEC = {
    "examples": [
        {"input": "2 fortnights", "expected": 2419200000},
        {"input": "-0.5fn", "expected": -604800000},
        {"input": "2ftn", "expected": 2419200000},
    ],
    "repair": True,
    "pool_id": "cluster",
    "pool_generation": 1,
}


def seed_history(db):
    # This record predates queue admission. Its wr_ ID is evidence, never dispatch authority.
    assert hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() == (
        "1c4aae75f8dfde0545726cd318a652672bbd8601411aa6406b966c67120f6cf3"
    )
    _, row = verify_workstream.read_record(ARCHIVE)
    version = row["version"]
    item = {"id": row["id"], "title": "Historical", "version": version["number"], "versions": [version]}
    with db.transaction():
        db.execute((FIXTURES / "legacy.sql").read_text())
        db.execute("INSERT INTO ws_lines(tenant,id,data) VALUES ('atlas',%s,%s)", (row["id"], Jsonb(item)))
    return item


def check_history(q, item):
    path = "/" + item["id"]
    assert ws.ledger(q, path) == item["versions"][0]
    assert ws.get(q, path, "read").json()["task"]["delivery"] == "draft_ready"
    ws.get(q, path, "other", expect=404)
    draft = ws.get(q, path + "/draft?version=2", "read").content
    assert verify_workstream.decode_record(draft) == verify_workstream.read_record(ARCHIVE)
    q.profile("blue", expected=401)  # A migration must preserve an earlier revocation.
    old = q.client.get(f"/api/runs/{OLD_RUN}", headers=q.auth["read"])
    assert old.status_code == 200 and old.json()["id"] == OLD_RUN
    assert q.client.get(f"/api/runs/{OLD_RUN}", headers=q.auth["other"]).status_code == 404
    assert q.query("SELECT attempts,allocation FROM operations WHERE run_id=%s", OLD_RUN) == [
        {"attempts": 1, "allocation": None}
    ]
    assert q.query("SELECT status,pool_id FROM fleet_jobs WHERE run_id=%s", OLD_RUN) == [
        {"status": "completed", "pool_id": None}
    ]
    historical_id = item["versions"][0]["run_id"]
    assert not q.query("SELECT id FROM runs WHERE id=%s", historical_id)
    assert not q.query("SELECT id FROM dw_runs WHERE id=%s", historical_id)


def task_state(stream):
    task = stream["task"]
    assert task["id"] == stream["id"]
    return [task["state"], task["lane"], task["delivery"]]


def replay(q):
    q.link()
    roles = {PROFILES[role]: q.profile(role)["role"] for role in ("owner", "red", "read")}
    errors = {"missing_identity": q.client.get(ws.ROOT)}
    key = ws.token(q, "red")
    created = ws.post(q, "", SPEC, role="red", key=key)
    assert ws.post(q, "", SPEC, role="red", key=key)["id"] == created["id"]
    sid, ref = created["id"], ws.binding(created)
    assert re.fullmatch("ws_[a-f0-9]{32}", sid)
    path = "/" + sid
    errors["foreign_task"] = ws.get(q, path, "other", expect=404)
    for name, role, digest in (
        ("viewer", "read", ref["digest"]),
        ("operator", "red", ref["digest"]),
        ("stale_digest", "owner", "0" * 64),
    ):
        errors[name] = q.client.post(
            ws.ROOT + path + "/approve",
            headers=q.auth[role] | {"Idempotency-Key": ws.token(q, role), "Origin": "http://testserver"},
            json=ref | {"digest": digest},
        )
    approved = ws.post(q, path + "/approve", ref)
    queued = ws.post(q, path + "/run", ref, role="red", expect=(202,))
    rid = queued["versions"][-1]["run_id"]
    assert re.fullmatch("wr_[a-f0-9]{32}", rid)
    q.get(rid, expected=404)  # The VM/job endpoint must not expose a workstream run.
    assert q.tick() and not q.tick()
    tested = ws.get(q, path).json()
    version = tested["versions"][-1]
    assert version["execution"]["run_id"] == rid
    draft_path = path + "/draft?version=1"
    errors["unselected"] = ws.get(q, draft_path, expect=409)
    winner = version["report"]["branches"][1]["attempts"][-1]
    chosen = ref | {"branch": "B", "sha256": winner["sha256"]}
    selected = ws.post(q, path + "/select", chosen)
    assert selected["task"]["run_ids"] == [rid]
    draft = ws.get(q, draft_path, "read").content
    ws.get(q, draft_path, "other", expect=404)
    files, record = verify_workstream.decode_record(draft)
    assert record["id"] == sid and record["version"]["run_id"] == rid
    verified = verify_workstream.verify_record(files, record)
    [workflow] = q.query("SELECT queue,status,inputs FROM dw_runs WHERE id=%s AND tenant='atlas'", rid)
    assert workflow.pop("inputs") == {"stream": sid, **ref}

    # The legacy Runs endpoint also has a distinct, independently readable Fleet run.
    job_id = q.new(task="fee", title="Cap parking fees", budget=1, deadline_seconds=120, model="recorded")
    assert re.fullmatch("run_[a-f0-9]{32}", job_id)
    q.drain()
    job = q.get(job_id, account="read")
    assert job["run"]["id"] == job_id and not job["job"]["actions"]
    assert q.client.get(f"/api/runs/{job_id}", headers=q.auth["read"]).json()["id"] == job_id
    q.get(job_id, account="other", expected=404)
    [mode] = q.query("SELECT cloud,native,scoped FROM fleet_mode")
    columns = q.query(
        """SELECT table_name || '.' || column_name AS field, udt_name AS type
           FROM information_schema.columns
           WHERE table_schema='public' AND (table_name, column_name) IN (
               ('runs','deadline_at'), ('operations','allocation'), ('fleet_jobs','pool_generation'),
               ('ws_lines','data'), ('ws_actions','fingerprint'), ('dw_steps','checkpoint_mode')
           )"""
    )
    snapshot = {
        "ledger": {"mode": mode, "columns": {row["field"]: row["type"] for row in columns}},
        "roles": roles,
        "errors": {k: [v.status_code, v.json()["detail"]] for k, v in errors.items()},
        "task": {
            "states": [task_state(s) for s in (created, approved, queued, tested, selected)],
            "spec": ref,
            "revision": selected["task"]["revision"],
            "blueprint_version": selected["task"]["blueprint_version"],
        },
        "workflow": workflow | {"version": version["execution"]["workflow_version"]},
        "run": {
            "status": job["job"]["status"],
            "task": job["run"]["task"],
            "provider": job["run"]["provider"],
            "operations": [[op["kind"], op["status"]] for op in job["run"]["operations"]],
        },
        "draft": {
            "files": sorted(files),
            "replay": verified.removeprefix(sid + " | "),
            "patch_sha256": hashlib.sha256(files["change.patch"]).hexdigest(),
        },
    }
    return snapshot, draft_path, draft, job_id


@pytest.mark.parametrize("source", ["empty", "legacy"])
def test_replay(tmp_path, monkeypatch, source, record_property):
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    auth = {key: {"X-Relay-Profile": value} for key, value in PROFILES.items()}
    folder = tmp_path / "receiver"
    with postgres(tmp_path / "ledger") as url, receiver.running(folder, url):
        database = DB(url)
        with database.connect() as db:
            assert db.execute("SELECT to_regclass('runs') AS name").fetchone()["name"] is None
            history = seed_history(db) if source == "legacy" else None
            record_property("postgres", db.execute("SHOW server_version").fetchone()["server_version"])
        # Reopen through the ordinary startup path. Never truncate or re-seed between starts.
        for restart in (False, True):
            app = application(url, fleet=True, cloud=True, background=False, ci_folder=folder)
            with TestClient(app) as client:
                q = Preview(client, auth, database, folder)
                assert not q.tick()
                if history:
                    check_history(q, history)
                if not restart:
                    assert not q.query("SELECT id FROM dw_runs")
                    assert len(q.query("SELECT id FROM runs")) == int(bool(history))
                    snapshot, draft_path, draft, job_id = replay(q)
                    record_property("snapshot", json.dumps(snapshot, sort_keys=True))
                else:
                    assert ws.get(q, draft_path, "read").content == draft
                    assert q.get(job_id, account="read")["job"]["status"] == snapshot["run"]["status"]
                    assert len(q.query("SELECT id FROM dw_runs")) == 1
                    assert len(q.query("SELECT id FROM runs")) == 2 + int(bool(history))
        assert snapshot == json.loads((FIXTURES / "reference.json").read_text())
