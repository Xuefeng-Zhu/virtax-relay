"""Only the reviewed holds of a closed incident may return to the expiry policy."""

import json

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_point_window import _alert, _capture
from test_hub_workflow import action

from server.hub import monitor, operations, operator, retention
from server.hub.identity import Problem
from server.hub.lifecycle import point


def close(h, iid, rid):
    with h.database.connect() as db, db.transaction():
        operations.resolve(
            db,
            h.pid,
            iid,
            dict(
                incident_id=iid,
                production_version=rid,
                original_case=True,
                new_orders=True,
                backlog=True,
            ),
        )
    action(h, h.path + "/incidents/" + iid, "close")


def test_owner_releases_only_reviewed_incident_holds(hub, monkeypatch, capsys):
    h = hub
    owner, start, _, rid, probe, worker = trial(h, scheduled=True)
    before = _capture(h, owner, probe, worker, start)
    iid = _alert(h, rid, start + 4)
    additional = _capture(h, owner, probe, worker, start + 5)
    monkeypatch.setenv("RELAY_DATABASE_URL", h.database.url)

    def run(expected=None, *, actor=None, fail=False):
        argv = ["--project", h.pid, "--actor", actor or h.owner]
        argv += ["incident-pins" if expected is None else "release-incident-pins", "--incident", iid]
        if expected is not None:
            argv += ["--sha256", expected]
        capsys.readouterr()
        assert operator.main(argv) == int(fail)
        output = capsys.readouterr()
        if fail:
            assert not output.out and h.database.url not in output.err
            return
        return json.loads(output.out)

    run(actor=h.user, fail=True)
    initial = run()
    assert {r["point_id"] for r in initial["pins"]} == {before, additional}
    run(initial["sha256"], fail=True)
    close(h, iid, rid)
    approved = run()
    assert approved["status"] == "closed" and approved["pins"] == initial["pins"]
    run(initial["sha256"], fail=True)
    run(approved["sha256"], actor=h.user, fail=True)
    with h.database.connect() as db, db.transaction():
        retention.pin(db, h.pid, before, iid, "manual")
        retention.pin(db, h.pid, additional, "other-incident", "before")
        assert monitor.captures(db, owner, now=start + 86410, health={})["release"] == []
    receipt = run(approved["sha256"])
    assert receipt["released"] == 2 and receipt["incident_id"] == iid
    assert run(approved["sha256"]) == receipt
    assert run()["pins"] == []
    with h.database.connect() as db, db.transaction():
        assert point(db, h.pid, before)["expires_at"] is None
        assert point(db, h.pid, additional)["expires_at"] is None
        pins = db.execute(
            "SELECT owner_id,kind FROM hub_point_pin WHERE point_id=ANY(%s)", ([before, additional],)
        )
        assert {(p["owner_id"], p["kind"]) for p in pins} == {
            (iid, "manual"),
            ("other-incident", "before"),
        }
        assert monitor.captures(db, owner, now=start + 86420, health={})["release"] == []
        [audit] = db.execute(
            "SELECT detail FROM hub_audit WHERE event='incident.release_pins' AND object_id=%s", (iid,)
        ).fetchall()
        assert audit["detail"] == approved


def test_new_pin_or_unsettled_job_prevents_release_and_closed_cut_is_not_dispatched(hub):
    h = hub
    owner, start, _, rid, probe, worker = trial(h, scheduled=True)
    older = _capture(h, owner, probe, worker, start)
    latest = _capture(h, owner, probe, worker, start + 10)
    iid = _alert(h, rid, start + 12)
    with h.database.connect() as db, db.transaction():
        oid = monitor.captures(db, owner, now=start + 15)["operation_id"]
    close(h, iid, rid)
    with h.database.connect() as db, db.transaction():
        preview = retention.incident_pins(db, owner, iid)
        assert preview["pins"] == [dict(point_id=latest, kind="before")]
        with pytest.raises(Problem, match="Reconcile"):
            retention.incident_pins(db, owner, iid, release_digest=preview["sha256"])
    assert worker.tick(oid) is None
    with h.database.connect() as db, db.transaction():
        op = db.execute("SELECT status,external_id FROM hub_operation WHERE id=%s", (oid,)).fetchone()
        assert op == {"status": "denied", "external_id": None}
        assert db.execute(
            "SELECT status FROM hub_outbox WHERE incident_id=%s AND operation_id=%s", (iid, oid)
        ).fetchone() == {"status": "superseded"}
        retention.pin(db, h.pid, older, iid, "before")
        with pytest.raises(Problem, match="Review"):
            retention.incident_pins(db, owner, iid, release_digest=preview["sha256"])
        fresh = retention.incident_pins(db, owner, iid)
        assert len(fresh["pins"]) == 2
        assert retention.incident_pins(db, owner, iid, release_digest=fresh["sha256"])["released"] == 2
        expired = monitor.captures(db, owner, now=start + 86500, health={})
        assert set(expired["release"]) == {older, latest}
        assert {r["point_id"] for r in retention.collect(db, h.pid)} == {older, latest}
