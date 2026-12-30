"""Race an approved Relay publication against an independent writer on the CI socket."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from server import publish, receiver

pytest_plugins = ("test_publish",)


def advance(run):
    code, result = receiver.request(
        run.folder,
        "POST",
        "/head/" + run.rid,
        dict(base_revision=receiver.BASE, artifact_sha256="f" * 64),
    )
    assert code == 201 and result["revision"] != receiver.BASE
    return result["revision"]


def revision(base, payload):
    return hashlib.sha256(
        (base + payload["effect_id"] + payload["artifact_sha256"]).encode()
    ).hexdigest()


def test_competing_writer_wins_before_publish_then_reapproval_recovers_by_lookup(run, monkeypatch):
    waiting, resume = Event(), Event()
    send = receiver.request
    posted, looked_up, refusals = [], [], []

    def pause_first_publish(folder, method, path, body=None):
        if (method, path) == ("POST", "/publish"):
            posted.append(body)
            if len(posted) == 1:
                waiting.set()
                assert resume.wait(timeout=15), "Competing writer did not release the controller"
                reply = send(folder, method, path, body)
                refusals.append(reply)
                return reply
        if method == "GET" and path.startswith("/effects/"):
            looked_up.append(path)
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", pause_first_publish)
    stale = run.queue("publish")
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run.tick)
        try:
            assert waiting.wait(timeout=5), "Controller did not reach dispatch"
            [reservation] = run.read()["reservations"]
            assert reservation["operation_id"] == stale["id"] and reservation["status"] == "sent"
            assert posted == [publish.payload(stale)] and posted[0]["base_revision"] == receiver.BASE
            r2 = advance(run)
            assert run.read()["ci"]["base_revision"] == r2
        finally:
            resume.set()
        assert worker.result(timeout=5)

    assert refusals == [(409, {})]
    assert run.operation(stale["id"])["status"] == "denied"
    state = run.read()
    assert state["ci"]["base_revision"] == r2
    assert state["receipts"] == receiver.audit(run.folder) == []
    assert state["budget"] == dict(limit=2, spent=0, held=0)
    assert [item["status"] for item in state["reservations"]] == ["released"]

    original = run.approval
    run.step("approve", "denied", base_revision=receiver.BASE)
    run.binding["base_revision"] = r2
    run.step("publish", "denied", approval_id=original)
    run.approval = run.step("approve")["id"]
    run.step("publish", "denied", approval_id=original, base_revision=receiver.BASE)
    assert posted == [publish.payload(stale)]
    pending = run.step("publish", "pending", simulate="lost_ack")
    [receipt] = receiver.audit(run.folder)
    payload = publish.payload(pending)
    assert payload["base_revision"] == r2 and payload["approval_id"] == run.approval
    assert receipt["payload"] == payload and receipt["revision"] == revision(r2, payload)
    assert run.read()["budget"] == dict(limit=2, spent=0, held=1)
    assert not run.read()["receipts"]
    result = run.reconcile(pending, "succeeded")["result"]
    assert result["lookup"] is True and result["revision"] == receipt["revision"]
    assert posted == [publish.payload(stale), payload]
    assert looked_up == ["/effects/" + payload["effect_id"]]
    state = run.read()
    [imported] = state["receipts"]
    assert imported["id"] == receipt["receipt_id"] == result["receipt_id"]
    assert imported["operation_id"] == pending["id"]
    assert state["budget"] == dict(limit=2, spent=1, held=0)
    assert receiver.audit(run.folder) == [receipt]


def test_lookup_with_revision_derived_from_old_head_cannot_spend(run, monkeypatch):
    r2 = advance(run)
    run.binding["base_revision"] = r2
    run.approval = run.step("approve")["id"]
    pending = run.step("publish", "pending", simulate="lost_ack")
    [accepted] = receiver.audit(run.folder)
    payload = publish.payload(pending)
    assert payload["base_revision"] == r2 and accepted["payload"] == payload
    assert accepted["revision"] == revision(r2, payload)
    # A blanket refusal of every non-initial base must not satisfy this test.
    publish.validate_receipt(pending, accepted)
    send = receiver.request
    lookups = []

    def substitute_revision(folder, method, path, body=None):
        code, result = send(folder, method, path, body)
        if method == "GET" and path == "/effects/" + payload["effect_id"]:
            lookups.append((code, result))
            result = dict(result, revision=revision(receiver.BASE, payload))
        return code, result

    monkeypatch.setattr(receiver, "request", substitute_revision)
    run.reconcile(pending, "review")
    assert lookups == [(200, accepted)]
    state = run.read()
    assert not state["receipts"]
    assert state["budget"] == dict(limit=2, spent=0, held=1)
    assert [item["status"] for item in state["reservations"]] == ["sent"]
    assert receiver.audit(run.folder) == [accepted]
