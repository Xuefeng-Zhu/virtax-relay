"""Case-bound investigation tools use real Hub receipts and a controlled fork driver."""

import json
from contextlib import contextmanager

import pytest
from test_hub_automatic_repair import investigation_trial
from test_hub_controller import database as database
from test_hub_controller import hub as hub

from server.hub import investigation, repair
from server.hub.identity import Problem, digest
from server.hub.orchestrator import Controller
from server.hub_incidents import IncidentError

QUERY = dict(operation="ship", order_id=1105, format=1)
PAIR = dict(
    request=dict(QUERY, authorization="private-value", headers={"session": "private-value"}),
    response=dict(status=200, state="accepted", raw="private-value"),
)


@contextmanager
def controller(h, actor=None):
    owner = Controller(h.database, actor or h.owner, h.pid, {}, worker_id="diagnostics", telemetry=None)
    try:
        yield owner
    finally:
        owner.close()


def test_replay_is_bound_to_the_receipt_without_returning_provider_data(hub):
    h = hub
    iid, proof, _, _ = investigation_trial(h, recordings=[PAIR])
    fingerprint = proof["evidence_digest"]
    with h.database.connect() as db:
        before = db.execute("SELECT id,receipt FROM hub_operation ORDER BY id").fetchall()
        assert "private-value" not in json.dumps(before)
        assert "private-value" not in str(db.execute("SELECT * FROM hub_investigation").fetchall())
    with controller(h, h.user) as other, pytest.raises(Problem):
        other.investigation(iid, fingerprint)
    with controller(h) as owner:
        with pytest.raises(Problem):
            owner.investigation(iid, digest("another case"))
        read = owner.investigation(iid, fingerprint)
        summary = read("summary")
        assert summary["ttl"] == "changed" and summary["evidence_digest"] == fingerprint
        assert "orders" not in summary and "recordings" not in summary
        assert read("queue") == {"pending": 1, "disagreements": 1}
        assert read("order", order_id=1105) == {"postgres": "shipped", "redis": "pending"}
        with pytest.raises(IncidentError):
            read("order", order_id=1106)
        with pytest.raises(IncidentError):
            read("other")
        for phase in ("before", "waiting", "after"):
            for origin in ("new", "retry", "cron", "inherited"):

                def call(req):
                    return read("replay", request=req, phase=phase, origin=origin, allow_mock=True)

                if origin == "inherited":
                    assert call(QUERY) == {"mode": "blocked", "reason": "isolation"}
                    continue
                assert call(QUERY | {"attempt": 3}) == {
                    "mode": "replay",
                    "response": {"status": 200, "state": "accepted"},
                }
                assert call(QUERY | {"order_id": 1106})["reason"] == "scope"
                assert call(QUERY | {"amount": 8})["reason"] == "policy"
                assert call(QUERY | {"format": 2})["mode"] == (
                    "mock" if phase == "before" else "blocked"
                )
    with pytest.raises(Problem):
        read("summary")
    with h.database.connect() as db:
        assert db.execute("SELECT id,receipt FROM hub_operation ORDER BY id").fetchall() == before


def test_ambiguous_trace_stays_ambiguous(hub):
    iid, proof, _, _ = investigation_trial(hub, recordings=[PAIR, PAIR])
    with controller(hub) as owner:
        read = owner.investigation(iid, proof["evidence_digest"])
        assert read("replay", request=QUERY, origin="retry", phase="before", allow_mock=True) == {
            "mode": "blocked",
            "reason": "ambiguous",
        }


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"request": QUERY, "response": {"state": "unconfirmed", "status": 200}},
        PAIR | {"request": QUERY | {"order_id": 1106}},
        PAIR | {"request": QUERY | {"value": 42}},
    ],
)
def test_malformed_recording_blocks_the_trace(bad):
    with pytest.raises(Problem):
        investigation.recordings({"recordings": [PAIR, bad]}, {"orders": {"1105": {}}})


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub_point SET expires_at=now()-interval '1 hour' WHERE id=%(point_id)s",
        "DELETE FROM hub_point_pin WHERE owner_id=%(incident_id)s",
        "UPDATE hub_environment SET generation=generation+1 WHERE id=%(environment_id)s",
        """UPDATE hub_environment SET observed='{"host":"DEV."}'
        WHERE kind='production' AND project_id=%(project_id)s""",
        "UPDATE hub_capacity SET state='released' WHERE environment_id=%(environment_id)s",
        "UPDATE hub_resource SET released_at=now() WHERE kind='vm' AND environment_id=%(environment_id)s",
        "UPDATE hub_investigation SET diagnostics=diagnostics-'recordings' WHERE incident_id=%(incident_id)s",
        "UPDATE hub_incident SET status='closed' WHERE id=%(incident_id)s",
        """UPDATE hub_feature SET enabled=false,epoch=epoch+1
        WHERE feature='investigation' AND project_id=%(project_id)s""",
        "UPDATE hub_member SET version=version+1 WHERE role='owner' AND project_id=%(project_id)s",
    ],
)
def test_stale_tools_cannot_read_evidence_or_start_repair(hub, change):
    h = hub
    iid, proof, access, _ = investigation_trial(h, recordings=[PAIR])
    with controller(h) as owner:
        read = owner.investigation(iid, proof["evidence_digest"])
        assert read("summary")
        with h.database.connect() as db:
            scope = db.execute(
                "SELECT incident_id,environment_id,point_id FROM hub_investigation WHERE incident_id=%s",
                (iid,),
            ).fetchone()
            assert db.execute(change, dict(scope, project_id=h.pid)).rowcount == 1
        with pytest.raises(Problem):
            read("order", order_id=1105)
        with pytest.raises(Problem):
            read("replay", request=QUERY, origin="new", phase="before")
        with h.database.connect() as db:
            try:
                with db.transaction():
                    assert repair.authorize(db, access, iid, proof) is None
            except Problem:
                pass
            assert not db.execute("SELECT 1 FROM hub_repair WHERE incident_id=%s", (iid,)).fetchone()
