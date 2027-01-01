"""Exercise capture scheduling and the member-visible record against a temporary ledger."""

from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_pressure import GOOD

from server.hub import monitor


def status(h):
    rows = h.get(h.path + "/environments", token=h.dev)["items"]
    assert all("snapshot" not in row for row in rows if row["kind"] != "production")
    return next(row for row in rows if row["id"] == h.eid).get("snapshot")


def test_completed_slot_survives_point_reclamation_without_becoming_restorable(hub, monkeypatch):
    h = hub
    owner, start, _, _, _, worker = trial(h)
    assert status(h) is None
    with h.database.connect() as db, db.transaction():
        first = monitor.captures(db, owner, now=start)
    point = worker.tick(first["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        db.execute("UPDATE hub_point SET status='removed',expires_at=now() WHERE id=%s", (point,))
        assessment = monitor.captures(db, owner, now=start + 39, health={})
        assert assessment["covered"] == 1 and not assessment["keep"]
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 40)
    assert status(h) == dict(
        mode="pause",
        reason="identity_mismatch",
        interval_seconds=60,
        observed_at=start + 39,
        stale=False,
        planned=3,
        covered=1,
        gap_count=1,
        gaps=[dict(start=start + 10, end=start + 30)],
    )
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 50)
    assert status(h)["stale"] is True


def test_status_bounds_history_and_fences_old_writer(hub, monkeypatch):
    h = hub
    owner, start, *_ = trial(h)
    sample = dict(GOOD, environment_id=h.eid, observed_at=start - 8)
    monkeypatch.setattr(monitor, "_seconds", lambda db: start)
    with h.database.connect() as db, db.transaction():
        monitor.captures(db, owner, now=start, health=sample)
        db.execute(
            "UPDATE hub_monitor SET gaps=%s,planned=60 WHERE environment_id=%s",
            (Jsonb(list(range(start - 600, start, 20))), h.eid),
        )
    report = status(h)
    assert report["mode"] == "normal" and not report["stale"]
    assert report["covered"] == report["gap_count"] == 30 and len(report["gaps"]) == 20
    assert report["gaps"][0] == dict(start=start - 20, end=start - 10)
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 3)
    assert status(h)["stale"] is True
    monkeypatch.setattr(monitor, "_seconds", lambda db: start)
    with h.database.connect() as db:
        db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
    assert status(h)["stale"] is True
