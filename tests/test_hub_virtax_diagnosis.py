"""Private incident drill through PostgreSQL and the disconnected Virtax SDK."""

from dataclasses import replace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_live_workspace import archive_fixture

from scripts.hub_virtax_development import INPUTS
from scripts.hub_virtax_diagnosis import run
from scripts.hub_virtax_install import COMMITTED_CRON
from server.provider import ReviewRequired


def _trial(hub, monkeypatch, fault):
    lab = archive_fixture(monkeypatch)
    lab.state.update(archive_trial=False, diagnosis_trial=True)
    lab.t.layout["subjects"] = ["ctl", "dev-" + hub.pid, "prod-" + hub.pid]
    original_bind = lab.bind
    read = lab.guest
    remaining = {
        "countdown": (1000, 800, 500),
        "extended": (1000, 800, 900),
        "persisted": (1000, 800, -1),
        "new-expiry": (-1, -1, 500),
    }
    samples = iter(zip((1000, 1200, 1500), remaining.get(fault, ())))

    def bind(oid):
        original_bind(oid)
        if fault == "owner":
            lab.source.labels["hub-op"] = "different-operation"
        if fault == "egress":
            devices = lab.source.shape.devices
            devices[-1] = replace(devices[-1], egress=True)

    def guest(mid, action, arg):
        assert action == "read"
        return read(mid, action, arg)

    def diagnose(mid, challenge):
        source = mid == lab.source.id
        sample = guest(mid, "read", challenge)
        sample.update(
            clock_ms=1000 if source else 1450,
            ttl_ms={"status": -1, "dead": -1},
            revision=dict(INPUTS, cron=COMMITTED_CRON),
        )
        if fault in remaining:
            clock, ttl = next(samples) if source else (1450, 550)
            sample["clock_ms"] = clock
            sample["ttl_ms"]["status"] = ttl
        elif not source:
            if fault == "memory":
                sample["memory"] = "0" * 64
            if fault == "disk":
                sample["markers"]["redis"] = "0" * 64
            if fault == "revision":
                sample["revision"]["worker"] = "0" * 64
            if fault == "queue":
                sample["backlog"] = []
            if fault == "cache":
                sample["cache"] = "shipped"
            if fault == "expiry":
                sample["ttl_ms"]["status"] = 900
            if fault == "missing-ttl":
                del sample["ttl_ms"]["dead"]
            if fault == "missing-clock":
                del sample["clock_ms"]
        return sample

    lab.bind, lab.guest, lab.diagnose = bind, guest, diagnose
    return lab


@pytest.mark.parametrize("expiry", [None, "expiry", "countdown"])
def test_incident_projection_retains_contradictory_state(hub, monkeypatch, expiry):
    lab = _trial(hub, monkeypatch, expiry)
    receipt = run(hub, lab)
    report = receipt["diagnostics"]
    assert report["investigable"] and report["pending_count"] == 1
    assert report["orders"] == {"1105": {"postgres": "incompatible", "redis": "pending"}}
    assert report["clock_delta_ms"] == 450
    assert report["ttl"] == ("changed" if expiry else "unchanged")
    if expiry == "countdown":
        assert lab.state["source_observation"]["ttl_ms"]["status"] == 1000
        assert [s["ttl_ms"]["status"] for s in lab.state["source_rechecks"]] == [800, 500]
        assert lab.state["copy_observation"]["ttl_ms"]["status"] == 550
    (request,) = lab.t.requests
    assert request.start.point.point == receipt["point_id"]
    assert request.on == receipt["node_id"] == "worker-0" and lab.source.on == "worker-1"
    assert receipt["host"] == "dev-" + hub.pid
    assert lab.t.guests[lab.source.id] == lab.t.cuts[receipt["point_id"]]
    assert lab.t.guests[receipt["external_id"]] == lab.t.guests[lab.source.id]
    with hub.database.connect() as db:
        row = db.execute(
            """SELECT i.status, v.diagnostics FROM hub_incident i
            JOIN hub_investigation v ON v.incident_id=i.id
            WHERE i.project_id=%s AND v.point_id=%s""",
            (hub.pid, receipt["point_id"]),
        ).fetchone()
    assert row == {"status": "investigating", "diagnostics": report}


@pytest.mark.parametrize(
    "fault",
    [
        "owner",
        "egress",
        "memory",
        "disk",
        "revision",
        "queue",
        "cache",
        "missing-ttl",
        "missing-clock",
        "extended",
        "persisted",
        "new-expiry",
    ],
)
def test_untrusted_source_or_changed_copy_has_no_diagnostic_access(hub, monkeypatch, fault):
    lab = _trial(hub, monkeypatch, fault)
    with pytest.raises(ReviewRequired):
        run(hub, lab)
    assert len(lab.t.requests) == int(fault not in ("owner", "egress"))
    with hub.database.connect() as db:
        assert not db.execute(
            """SELECT 1 FROM hub_incident i LEFT JOIN hub_investigation v ON v.incident_id=i.id
            WHERE i.project_id=%s AND (i.status='investigating' OR v.diagnostics IS NOT NULL)""",
            (hub.pid,),
        ).fetchone()
