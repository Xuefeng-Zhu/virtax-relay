"""Exercise the publication gate across Relay HTTP, PostgreSQL and a separate CI child."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server import publish, receiver
from server.app import application
from server.db import DB
from server.local import postgres


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("publish")) as url:
        yield DB(url)


@pytest.fixture
def run(database, tmp_path, monkeypatch):
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    folder = tmp_path / "receiver"
    app = application(database.url, background=False, ci_folder=folder)
    with receiver.running(folder, database.url), TestClient(app) as client:
        with database.connect() as db:
            db.execute("TRUNCATE runs, fake_calls, fake_objects CASCADE")
        yield Run(client, folder, database)


class Run:
    def __init__(self, client, folder, database):
        self.client, self.folder, self.db = client, folder, database
        self.tick = client.app.state.worker.tick
        started = self.post("/api/runs", provider="emulator")
        self.rid = started["run_id"]
        self.path = "/api/runs/" + self.rid
        assert self.tick()
        self.main = self.read()["branches"][0]["id"]
        self.step("mutate", strategy="robust")
        self.step("select")
        run = self.read()
        self.binding = dict(
            artifact_sha256=run["selected"]["sha256"],
            base_revision=run["ci"]["base_revision"],
            policy_version=run["policy"]["version"],
        )
        self.approval = self.step("approve")["id"]

    def post(self, path, **body):
        response = self.client.post(path, headers={"Idempotency-Key": uuid4().hex}, json=body)
        assert response.status_code == 202, response.text
        return response.json()

    def read(self):
        response = self.client.get(self.path)
        assert response.status_code == 200
        return response.json()

    def queue(self, kind, **fields):
        if kind != "policy":
            fields.setdefault("branch_id", self.main)
            fields.setdefault("generation", 1)
        if kind in ("approve", "publish"):
            fields = self.binding | fields
        if kind == "publish":
            fields.setdefault("approval_id", self.approval)
        return self.post(self.path + "/operations", kind=kind, **fields)

    def operation(self, oid):
        return next(o for o in self.read()["operations"] if o["id"] == oid)

    def step(self, kind, expected="succeeded", **fields):
        op = self.queue(kind, **fields)
        if op["status"] == "queued":
            assert self.tick()
            op = self.operation(op["id"])
        assert op["status"] == expected, op
        return op

    def reconcile(self, op, expected):
        # Advance only this retry timer. All reservation and outcome checks run normally.
        with self.db.connect() as db:
            assert (
                db.execute(
                    "UPDATE operations SET next_attempt=now() WHERE id=%s AND status='pending'",
                    (op["id"],),
                ).rowcount
                == 1
            )
        assert self.tick()
        saved = self.operation(op["id"])
        assert saved["status"] == expected, saved
        return saved


@pytest.mark.parametrize("regrant", [False, True])
def test_policy_changes_after_sent_before_receiver_commit(run, monkeypatch, regrant):
    send = receiver.request
    observed = []

    def change_policy(folder, method, path, body):
        # The controller has committed its send marker. The child must
        # independently consult the current policy before accepting.
        [reservation] = run.read()["reservations"]
        observed.append((method, reservation["status"], reservation["operation_id"]))
        run.step("policy", allowed=False)
        if regrant:
            run.step("policy", allowed=True)
        code, result = send(folder, method, path, body)
        observed.append(code)
        return code, result

    monkeypatch.setattr(receiver, "request", change_policy)
    op = run.step("publish", "denied")
    assert observed == [("POST", "sent", op["id"]), 403]
    state = run.read()
    assert state["reservations"][0]["status"] == "released"
    assert state["budget"] == dict(limit=2, spent=0, held=0)
    assert state["receipts"] == receiver.audit(run.folder) == []


def test_unknown_operation_and_queued_intent_are_not_authorization(run):
    op = run.queue("publish")
    payload = publish.payload(op)
    for body in (dict(payload, operation_id="op_" + uuid4().hex), payload):
        assert receiver.request(run.folder, "POST", "/publish", body) == (403, {})
    assert receiver.audit(run.folder) == []
    assert run.tick()
    assert run.operation(op["id"])["status"] == "succeeded"


def test_receiver_matches_exact_sent_payload_before_acceptance(run, monkeypatch):
    send = receiver.request
    rejected = []

    def substitute(folder, method, path, body):
        for change in (
            dict(artifact_sha256="f" * 64),
            dict(approval_id="op_" + uuid4().hex),
            dict(generation=2),
            dict(simulate="unknown"),
        ):
            rejected.append(send(folder, method, path, body | change))
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", substitute)
    op = run.step("publish")
    assert rejected == [(403, {})] * 4
    [receipt] = receiver.audit(run.folder)
    assert receipt["payload"] == publish.payload(op)


def test_edited_selected_branch_is_no_longer_publishable(run):
    artifact = run.read()["selected"]
    run.step("mutate", strategy="quick")
    assert run.read()["selected"] == artifact
    run.step("publish", "denied")
    run.step("approve", "denied")
    assert run.read()["reservations"] == receiver.audit(run.folder) == []


def test_only_current_approval_for_this_base_and_generation(run):
    old = run.approval
    run.approval = run.step("approve")["id"]
    run.step("publish", "denied", approval_id=old)
    run.step("publish", "denied", generation=2)
    run.step("approve", "denied", base_revision="0" * 64)
    run.step("publish", "denied", base_revision="0" * 64)
    run.step("publish", "denied", artifact_sha256="0" * 64)
    assert run.read()["reservations"] == receiver.audit(run.folder) == []
    run.step("publish")
    run.step("approve", "denied")  # HEAD has advanced.


def test_racing_branches_with_identical_bytes_cannot_share_approval(run):
    point = run.step("checkpoint")["result"]["checkpoint_id"]
    sibling = run.step("fork", checkpoint_id=point, name="sibling")["result"]["branch_id"]
    assert {b["state"]["sha256"] for b in run.read()["branches"]} == {run.binding["artifact_sha256"]}
    with ThreadPoolExecutor(2) as pool:
        winner, other = pool.map(lambda bid: run.queue("publish", branch_id=bid), [run.main, sibling])
    assert run.tick() and run.tick()
    assert run.operation(winner["id"])["status"] == "succeeded"
    assert run.operation(other["id"])["status"] == "denied"
    [receipt] = receiver.audit(run.folder)
    assert receipt["payload"] == publish.payload(winner)
    assert run.read()["budget"] == dict(limit=2, spent=1, held=0)


@pytest.mark.parametrize("simulate,lookup", [("normal", 404), ("unknown", 501)])
def test_unresolved_publication_remains_held_and_never_resends(run, monkeypatch, simulate, lookup):
    send = receiver.request
    calls = []

    def transport(folder, method, path, body=None):
        calls.append(method)
        if method == "POST" and simulate == "normal":
            raise TimeoutError("Lost before receiver saw the message")
        reply = send(folder, method, path, body)
        calls.append(reply[0])
        return reply

    monkeypatch.setattr(receiver, "request", transport)
    op = run.step("publish", "pending", simulate=simulate)
    run.reconcile(op, "review")
    run.step("publish", "review")
    assert calls == ["POST", "GET", lookup]
    assert len(receiver.audit(run.folder)) == int(simulate == "unknown")
    state = run.read()
    assert not state["receipts"]
    assert state["budget"] == dict(limit=2, spent=0, held=1)
    run.step("effect", effect_key="report")
    run.step("effect", "denied", effect_key="over-budget")
    assert run.read()["budget"] == dict(limit=2, spent=1, held=1)


def test_lost_ack_is_imported_even_after_revocation(run):
    op = run.step("publish", "pending", simulate="lost_ack")
    [receipt] = receiver.audit(run.folder)
    run.step("policy", allowed=False)
    recovered = run.reconcile(op, "succeeded")["result"]
    assert recovered["lookup"] is True and recovered["receipt_id"] == receipt["receipt_id"]
    run.step("publish", "denied")
    assert run.read()["budget"] == dict(limit=2, spent=1, held=0)
    assert receiver.audit(run.folder) == [receipt]


def test_contradictory_lookup_keeps_the_hold_for_review(run, monkeypatch):
    op = run.step("publish", "pending", simulate="lost_ack")
    send = receiver.request

    def contradictory_lookup(folder, method, path):
        code, receipt = send(folder, method, path)
        receipt["payload"]["artifact_sha256"] = "f" * 64
        return code, receipt

    monkeypatch.setattr(receiver, "request", contradictory_lookup)
    run.reconcile(op, "review")
    state = run.read()
    assert state["receipts"] == []
    assert state["budget"] == dict(limit=2, spent=0, held=1)
    [receipt] = receiver.audit(run.folder)
    assert receipt["payload"] == publish.payload(op)


@pytest.mark.parametrize(
    "fault",
    [
        "missing_revision",
        "wrong_revision",
        "receipt_id",
        "naive_time",
        "non_utc",
        "extra_field",
        "malformed_json",
        "wrong_type",
        "contradictory_denial",
    ],
)
def test_malformed_reply_does_not_import_or_spend(run, monkeypatch, fault):
    send = receiver.request

    def malformed(folder, method, path, body):
        code, receipt = send(folder, method, path, body)
        assert code == 201
        if fault == "missing_revision":
            del receipt["revision"]
        elif fault == "wrong_revision":
            receipt["revision"] = "f" * 64
        elif fault == "receipt_id":
            receipt["receipt_id"] = "unverified"
        elif fault == "naive_time":
            receipt["accepted_at"] = "2026-12-28T12:00:00"
        elif fault == "non_utc":
            receipt["accepted_at"] = "2026-12-28T12:00:00+01:00"
        elif fault == "extra_field":
            receipt["other"] = "unknown"
        elif fault == "malformed_json":
            raise ValueError("Invalid JSON")
        elif fault == "wrong_type":
            return code, [receipt]
        elif fault == "contradictory_denial":
            return 403, receipt
        return code, receipt

    monkeypatch.setattr(receiver, "request", malformed)
    run.step("publish", "review")
    run.step("publish", "review")
    state = run.read()
    assert not state["receipts"]
    assert state["budget"] == dict(limit=2, spent=0, held=1)
    assert [row["status"] for row in state["reservations"]] == ["sent"]
    assert len(receiver.audit(run.folder)) == 1


@pytest.mark.parametrize("replacement", [False, True])
def test_missing_or_replaced_receiver_never_triggers_a_resend(run, tmp_path, monkeypatch, replacement):
    op = run.step("publish", "pending", simulate="lost_ack")
    [original] = receiver.audit(run.folder)
    # Keep the originating CI ledger intact. The reconciler now sees either
    # an absent socket or a fresh service with an empty ledger.
    other = tmp_path / "other"
    run.client.app.state.worker.ci_folder = other
    calls = []
    send = receiver.request

    def trace(folder, method, path, body=None):
        calls.append((method, path))
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", trace)
    if replacement:
        with receiver.running(other, run.db.url):
            run.reconcile(op, "review")
            run.step("publish", "review")
            assert receiver.audit(other) == []
    else:
        run.reconcile(op, "review")
        run.step("publish", "review")
    assert calls == [("GET", "/effects/" + publish.effect_id(run.rid))]
    assert run.read()["budget"] == dict(limit=2, spent=0, held=1)
    assert receiver.audit(run.folder) == [original]


def test_recovered_intent_without_send_state_cannot_dispatch(run, monkeypatch):
    op = run.queue("publish")
    with run.db.connect() as db:
        db.execute("UPDATE operations SET status='running',attempts=1 WHERE id=%s", (op["id"],))
    monkeypatch.setattr(receiver, "request", lambda *_: pytest.fail("Dispatched during recovery"))
    assert run.tick()
    assert run.operation(op["id"])["status"] == "review"
    assert receiver.audit(run.folder) == []


def test_repeat_after_import_returns_same_receipt_without_network(run, monkeypatch):
    run.step("effect", effect_key="report")
    result = run.step("publish")["result"]
    [receipt] = receiver.audit(run.folder)
    assert result["receipt_id"] == receipt["receipt_id"] and result["lookup"] is False
    monkeypatch.setattr(receiver, "request", lambda *_: pytest.fail("Repeated publication contacted CI"))
    reused = run.step("publish")["result"]
    assert reused["receipt_id"] == result["receipt_id"] and reused["reused"] is True
    run.step("effect", "denied", effect_key="over-budget")
    state = run.read()
    assert len(state["receipts"]) == 2 and state["budget"] == dict(limit=2, spent=2, held=0)
    assert receiver.audit(run.folder) == [receipt]


def test_mock_reports_can_exhaust_publication_budget(run):
    run.step("effect", effect_key="first")
    run.step("effect", effect_key="second")
    run.step("publish", "denied")
    assert run.read()["budget"] == dict(limit=2, spent=2, held=0)
    assert receiver.audit(run.folder) == []
