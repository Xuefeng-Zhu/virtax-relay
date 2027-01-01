"""Run the business record through the shared Fleet, PostgreSQL and HTTP effect path."""

import json
import sqlite3
from contextlib import closing
from http.client import RemoteDisconnected

import pytest

from server import invoice, po, publish, receiver

pytest_plugins = ("test_fleet",)


def start(lab):
    rid = lab.new(task="invoice", model="fixture", title="Review invoice")
    lab.drain()
    data = lab.get(rid)
    assert data["job"]["status"] == "review", data["job"]
    assert data["run"]["invoice"]["alive"]
    return rid


def binding(lab, rid):
    run = lab.get(rid)["run"]
    [branch] = run["branches"]
    return dict(
        branch_id=branch["id"],
        generation=branch["generation"],
        base_revision=branch["state"]["revision"],
        artifact_sha256=branch["state"]["sha256"],
        policy_version=run["policy"]["version"],
    )


def approve(lab, rid):
    fields = binding(lab, rid)
    lab.action(rid, "approve", **fields)
    lab.drain()
    op = lab.get(rid)["run"]["operations"][-1]
    assert op["kind"] == "approve" and op["status"] == "succeeded", op
    return dict(**fields, approval_id=op["id"])


def check_register(lab, expected=None):
    with closing(sqlite3.connect(lab.folder / "ci.sqlite")) as db:
        actual = [json.loads(row[0]) for row in db.execute("SELECT record FROM po_exceptions")]
        assert actual == ([] if not expected else [po.record(invoice.document(expected))])
        assert len(receiver.audit(lab.folder)) == len(actual)
        assert not db.execute("SELECT * FROM revisions").fetchall()


def test_revision_change_after_final_approval_during_dispatch(lab, monkeypatch):
    rid = start(lab)
    prior = approve(lab, rid)
    send = receiver.request
    trace = []

    def race(folder, method, path, body=None):
        if path == "/publish" and not trace:
            # This writer uses the receiver directly. Relay still thinks R1 is current.
            assert lab.get(rid)["run"]["budget"]["held"] == 1
            code, _ = send(
                folder, "POST", "/documents/" + rid, {"base_revision": prior["base_revision"]}
            )
            assert code == 201
        result = send(folder, method, path, body)
        if path == "/publish":
            trace.append(result[0])
        return result

    monkeypatch.setattr(receiver, "request", race)
    lab.action(rid, "publish", **prior)
    lab.drain()
    assert trace == [409]
    stale = lab.get(rid)["run"]
    assert stale["branches"][0]["state"]["document"]["version"] == 1
    assert stale["invoice"]["document"]["version"] == 2
    assert stale["budget"] == dict(limit=1, held=0, spent=0)
    assert not stale["receipts"]
    check_register(lab)
    # Even an operator cannot approve live R2 against stale worker results.
    fresh = invoice.document(2)
    lab.action(
        rid,
        "approve",
        **(
            binding(lab, rid)
            | dict(base_revision=invoice.revision(fresh), artifact_sha256=po.binding(fresh))
        ),
    )
    lab.drain()
    assert lab.get(rid)["run"]["operations"][-1]["status"] == "denied"
    for action in ["pause", "resume"]:
        lab.action(rid, action)
        lab.drain()
    current = approve(lab, rid)
    assert current["base_revision"] != prior["base_revision"]
    assert current["artifact_sha256"] != prior["artifact_sha256"]
    lab.action(rid, "publish", **current)
    lab.drain()
    final = lab.get(rid)
    assert trace == [409, 201]
    assert final["job"]["status"] == "published"
    assert final["run"]["budget"] == dict(limit=1, held=0, spent=1)
    assert len(final["run"]["receipts"]) == 1
    check_register(lab, 2)


def test_atomic_exception_receipt_failure_stays_held(lab):
    rid = start(lab)
    exact = approve(lab, rid)
    with closing(sqlite3.connect(lab.folder / "ci.sqlite")) as db:
        db.executescript("""CREATE TRIGGER fail_receipt BEFORE INSERT ON effects
          BEGIN SELECT RAISE(ABORT,'injected refusal'); END;""")
    lab.action(rid, "publish", **exact)
    assert lab.tick()
    check_register(lab)
    lab.advance_retry(rid)
    lab.drain()
    assert lab.get(rid)["job"]["status"] == "blocked"
    lab.action(rid, "reconcile")
    lab.drain()
    assert lab.get(rid)["run"]["budget"] == dict(limit=1, held=1, spent=0)
    lab.action(rid, "publish", **exact, expected=409)
    check_register(lab)


@pytest.mark.parametrize(
    "tamper", ["generation", "artifact_sha256", "base_revision", "approval_id", "policy_version"]
)
def test_binding_cannot_be_substituted(lab, tamper):
    rid = start(lab)
    fields = approve(lab, rid)
    fields[tamper] = {"generation": 2, "approval_id": "op_" + "0" * 32, "policy_version": 2}.get(
        tamper, "0" * 64
    )
    lab.action(rid, "publish", **fields)
    lab.drain()
    data = lab.get(rid)
    assert data["run"]["operations"][-1]["status"] == "denied"
    assert data["run"]["reservations"] == []
    check_register(lab)


def test_cross_destination_and_tenant_controls(lab):
    lab.new("agent", task="invoice", model="fixture", expected=403)
    lab.new(task="invoice", model="recorded", expected=422)
    rid = start(lab)
    code = lab.new()
    lab.get(rid, "agent", 404)
    lab.get(rid, "blue", 404)
    lab.action(rid, "pause", "read", 403)
    lab.action(rid, "worker_loss", branch_id=binding(lab, rid)["branch_id"], generation=1, expected=409)
    lab.action(code, "advance", base_revision=receiver.BASE, expected=409)
    lab.action(rid, "advance", base_revision=receiver.BASE, expected=409)
    approved = approve(lab, rid)
    lab.action(rid, "publish", **approved)
    lab.drain()
    [accepted] = receiver.audit(lab.folder)
    payload = accepted["payload"]
    assert payload["effect_key"] == "po/exception"
    assert publish.effect_id(rid) != payload["effect_id"]
    wrong = {k: v for k, v in payload.items() if k != "effect_key"}
    assert receiver.request(lab.folder, "POST", "/publish", wrong)[0] == 400
    wrong["effect_id"] = publish.effect_id(rid)
    assert receiver.request(lab.folder, "POST", "/publish", wrong)[0] == 409
    wrong["base_revision"] = receiver.BASE
    assert receiver.request(lab.folder, "POST", "/publish", wrong)[0] == 403
    assert receiver.request(lab.folder, "POST", "/publish", payload) == (200, accepted)
    assert receiver.request(lab.folder, "GET", "/head/" + rid) == (200, {"revision": receiver.BASE})
    check_register(lab, 1)


def test_live_context_cannot_be_reopened_from_stored_snapshot(lab):
    rid = start(lab)
    lab.action(rid, "pause")
    lab.drain()
    lab.scheduler.worker.residents.close()
    lab.scheduler.migrate(scoped=True)
    dead = lab.get(rid)
    assert not dead["run"]["invoice"]["alive"]
    assert dead["job"]["status"] == "blocked"
    lab.action(rid, "resume", expected=409)
    lab.action(rid, "cancel")
    lab.drain()
    assert lab.get(rid)["job"]["status"] == "cancelled"
    check_register(lab)


def test_lookup_survives_lost_worker_and_revocation(lab):
    rid = start(lab)
    exact = approve(lab, rid)
    lab.action(rid, "publish", simulate="lost_ack", **exact)
    assert lab.tick()
    check_register(lab, 1)
    lab.action(rid, "revoke")
    lab.scheduler.worker.residents.close()
    lab.scheduler.migrate(scoped=True)
    lab.advance_retry(rid)
    lab.drain()
    run = lab.get(rid)["run"]
    assert run["budget"] == dict(limit=1, spent=1, held=0)
    assert not run["policy"]["allowed"]
    assert run["receipts"][0]["id"] == receiver.audit(lab.folder)[0]["receipt_id"]
    assert not run["invoice"]["alive"]
    lab.action(rid, "cleanup")
    lab.drain()
    check_register(lab, 1)


def test_lost_revision_ack_reads_existing_document(lab, monkeypatch):
    rid = start(lab)
    lab.action(rid, "pause")
    lab.drain()
    original = receiver.request
    changes = []

    def drop(folder, method, path, body=None):
        reply = original(folder, method, path, body)
        if method == "POST" and path.startswith("/documents/"):
            changes.append(reply[0])
            raise RemoteDisconnected()
        return reply

    monkeypatch.setattr(receiver, "request", drop)
    old = binding(lab, rid)
    lab.action(rid, "advance", base_revision=old["base_revision"], key="advance-once")
    lab.drain()
    lab.action(rid, "advance", base_revision=old["base_revision"], key="advance-once")
    assert changes == [201]
    after = lab.get(rid)
    assert after["job"]["status"] == "paused"
    assert after["run"]["invoice"]["document"]["version"] == 2
    assert after["run"]["branches"][0]["state"]["document"]["version"] == 1
    assert not after["run"]["reservations"]
    check_register(lab)
