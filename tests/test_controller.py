"""HTTP and reconciliation tests against a private PostgreSQL cluster."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from server import actions
from server.app import application
from server.controller import Worker
from server.db import DB
from server.local import postgres
from server.provider import Emulator


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("controller")) as url:
        yield DB(url)


@pytest.fixture
def client(database):
    # Drive the real worker explicitly so interruption boundaries are deterministic.
    with TestClient(application(database.url, background=False)) as http:
        with database.connect() as db:
            db.execute("TRUNCATE runs, fake_calls, fake_objects CASCADE")
        yield http


def post(client, path="/api/runs", *, key=None, http=202, **body):
    response = client.post(
        path, headers={"Idempotency-Key": key or uuid4().hex}, json=body or {"provider": "emulator"}
    )
    assert response.status_code == http, response.text
    return response.json()


class Run:
    def __init__(self, client):
        self.client = client
        self.worker = client.app.state.worker
        self.path = "/api/runs/" + post(client)["run_id"]
        assert self.worker.tick()
        self.main = self.read()["branches"][0]["id"]

    def read(self):
        return self.client.get(self.path).json()

    def queue(self, kind, **fields):
        if kind not in ("policy", "destroy"):
            fields.setdefault("branch_id", self.main)
            fields.setdefault("generation", 1)
        return post(self.client, self.path + "/operations", kind=kind, **fields)

    def step(self, kind, expected="succeeded", **fields):
        op = self.queue(kind, **fields)
        if op["status"] == "queued":
            assert self.worker.tick()
            op = self.read()["operations"][-1]
        assert op["status"] == expected, op
        return op["result"]


class WorkerDied(BaseException):
    """Escape the normal Exception handler, as a terminated process would."""


def test_concurrent_start_and_conflicting_intents(client):
    with ThreadPoolExecutor(max_workers=6) as pool:
        starts = list(pool.map(lambda _: post(client, key="same-start"), range(6)))
    assert len({op["id"] for op in starts}) == 1
    assert client.app.state.worker.tick()
    assert len(client.get("/api/runs").json()["runs"]) == 1
    run = Run(client)
    op = run.queue("mutate", key="same-edit", strategy="quick")
    assert run.queue("mutate", key="same-edit", strategy="quick")["id"] == op["id"]
    run.queue("mutate", key="same-edit", strategy="robust", http=409)
    assert run.worker.tick()
    assert run.queue("mutate", key="same-edit", strategy="quick")["status"] == "succeeded"
    assert len(run.read()["operations"]) == 2


def test_restart_after_provider_commit_before_controller_commit(client, database):
    op = post(client)
    worker = client.app.state.worker
    apply = worker.adapter.apply

    def interrupt(*args, **kwargs):
        apply(*args, **kwargs)
        raise WorkerDied

    with patch.object(worker.adapter, "apply", interrupt), pytest.raises(WorkerDied):
        worker.tick()
    path = "/api/runs/" + op["run_id"]
    before = client.get(path).json()
    assert before["operations"][0]["status"] == "running"
    assert before["branches"] == before["resources"] == []
    with database.connect() as db:
        machine = db.execute("SELECT id FROM fake_objects").fetchone()["id"]

    replacement = Worker(database, "emulator", Emulator(database))
    with patch.object(replacement.adapter, "apply", wraps=replacement.adapter.apply) as lookup:
        assert replacement.tick()
        assert lookup.call_args.kwargs["recover"] is True
        assert not replacement.tick()
    after = client.get(path).json()
    assert after["operations"][0]["attempts"] == 2
    assert after["branches"][0]["machine_id"] == after["resources"][0]["id"] == machine
    with database.connect() as db:
        assert db.execute("SELECT id FROM fake_objects").fetchall() == [{"id": machine}]


def test_timeout_without_provider_record_never_recreates(client, database):
    op = post(client)
    worker = client.app.state.worker
    with patch.object(worker.adapter, "apply", side_effect=TimeoutError("private diagnostic")):
        assert worker.tick()
    path = "/api/runs/" + op["run_id"]
    pending = client.get(path).json()["operations"][0]
    assert pending["status"] == "pending" and "private diagnostic" not in str(pending)
    with database.connect() as db:
        db.execute("UPDATE operations SET next_attempt=now() WHERE id=%s", (op["id"],))
    assert Worker(database, "emulator", Emulator(database)).tick()
    after = client.get(path).json()
    assert after["operations"][0]["status"] == "review"
    assert not after["resources"] and not after["branches"]
    assert not worker.tick()


@pytest.mark.parametrize("delivered", [False, True])
def test_revocation_during_interrupted_dispatch(client, database, delivered):
    run = Run(client)
    run.queue("effect", effect_key="report")
    dispatch = actions.dispatch

    def interrupt(db, op):
        if delivered:
            assert dispatch(db, op)
        raise WorkerDied

    with patch.object(actions, "dispatch", interrupt), pytest.raises(WorkerDied):
        run.worker.tick()
    assert run.read()["budget"]["held"] == 1
    run.step("policy", allowed=False)
    assert Worker(database, "emulator", Emulator(database)).tick()
    state = run.read()
    assert state["policy"]["version"] == 2
    assert state["operations"][1]["status"] == ("succeeded" if delivered else "denied")
    assert state["reservations"][0]["status"] == ("spent" if delivered else "released")
    assert state["budget"] == {"limit": 2, "held": 0, "spent": int(delivered)}
    assert [r["version"] for r in state["receipts"]] == ([1] if delivered else [])
    run.step("effect", expected="denied", effect_key="report")
    with database.connect() as db:
        assert len(db.execute("SELECT * FROM deliveries").fetchall()) == int(delivered)


def test_parallel_effects_share_budget_and_one_immutable_receipt(client, database):
    run = Run(client)
    cp = run.step("checkpoint")["checkpoint_id"]
    other = run.step("fork", name="other", checkpoint_id=cp)["branch_id"]
    first = run.queue("effect", effect_key="report")

    # Hit the service from independent DB sessions, bypassing worker serialization.
    def perform(op):
        with database.connect() as db:
            try:
                return actions.perform(db, op)["receipt_id"]
            except actions.Denied:
                return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        receipts = set(pool.map(perform, [first] * 6))
        assert len(receipts) == 1 and None not in receipts
        assert run.worker.tick()
        duplicate = run.step("effect", branch_id=other, effect_key="report")
        assert duplicate["receipt_id"] in receipts and duplicate["reused"]
        rivals = [
            run.queue("effect", branch_id=bid, effect_key=f"next-{i}")
            for i, bid in enumerate([other, run.main] * 3)
        ]
        assert sum(bool(value) for value in pool.map(perform, rivals)) == 1
    for _ in rivals:
        assert run.worker.tick()
    state = run.read()
    assert state["budget"] == {"limit": 2, "spent": 2, "held": 0}
    assert len(state["receipts"]) == len(state["reservations"]) == 2
    with database.connect() as db:
        assert len(db.execute("SELECT * FROM deliveries").fetchall()) == 2
        with pytest.raises(psycopg.errors.RaiseException, match="Append-only"):
            db.execute("DELETE FROM receipts")


def test_lost_ack_is_read_back_without_redispatch(client, database):
    run = Run(client)
    first = run.queue("effect", effect_key="report", simulate="lost_ack")
    assert run.worker.tick()
    state = run.read()
    assert state["operations"][-1]["status"] == "pending"
    assert state["budget"]["held"] == 1 and not state["receipts"]
    run.queue("effect", effect_key="report")
    with database.connect() as db:
        db.execute("UPDATE operations SET next_attempt=now() WHERE id=%s", (first["id"],))
    replacement = Worker(database, "emulator", Emulator(database))
    with patch.object(actions, "dispatch", wraps=actions.dispatch) as dispatch:
        assert replacement.tick() and replacement.tick()
        dispatch.assert_not_called()
    state = run.read()
    assert len(state["receipts"]) == state["budget"]["spent"] == 1
    assert state["budget"]["held"] == 0
    assert {op["result"]["receipt_id"] for op in state["operations"][1:]} == {state["receipts"][0]["id"]}


def test_ambiguous_effect_blocks_replay_and_holds_budget(client):
    run = Run(client)
    run.step("effect", effect_key="uncertain", simulate="unknown", expected="review")
    run.step("effect", effect_key="uncertain", expected="review")
    run.step("effect", effect_key="next")
    run.step("effect", effect_key="third", expected="denied")
    state = run.read()
    assert state["budget"] == {"limit": 2, "held": 1, "spent": 1}
    assert [r["effect_key"] for r in state["receipts"]] == ["next"]


def test_selection_is_pinned_across_restore_and_stale_generation(client):
    run = Run(client)
    path = run.path + "/artifact"
    cp = run.step("checkpoint")["checkpoint_id"]
    run.step("mutate", strategy="quick")
    run.step("select", expected="denied")
    assert client.get(path).status_code == 404
    verified = run.step("mutate", strategy="robust")["state"]
    run.step("select")
    run.step("effect", effect_key="report")
    run.step("policy", allowed=False)
    restored = run.step("restore", checkpoint_id=cp)
    assert not restored["allowed"] and restored["policy_version"] == 2
    assert restored["budget"]["spent"] == restored["receipt_count"] == 1
    run.step("mutate", strategy="quick", expected="denied")
    run.step("effect", generation=2, effect_key="report2", expected="denied")
    assert run.read()["branches"][0]["state"]["strategy"] == "baseline"
    run.step("mutate", generation=2, strategy="robust")
    run.step("select", generation=2, expected="denied")
    state = run.read()
    assert state["selected"]["generation"] == 1
    artifact = client.get(path)
    assert artifact.text == verified["source"]
    assert hashlib.sha256(artifact.content).hexdigest() == verified["sha256"]


def test_selection_rejects_guest_drift(client, database):
    run = Run(client)
    run.step("mutate", strategy="robust")
    with database.connect() as db:
        db.execute("""UPDATE fake_objects SET data=jsonb_set(data, '{state,source}', '"unverified"')""")
    run.step("select", expected="review")
    assert run.read()["selected"] is None


def test_run_boundaries(client):
    first, second = Run(client), Run(client)
    cp = first.step("checkpoint")["checkpoint_id"]
    second.step("restore", checkpoint_id=cp, expected="denied")
    second.step("effect", branch_id=first.main, effect_key="report", expected="denied")
    second.step("destroy", resource_id=first.read()["branches"][0]["machine_id"], expected="denied")
    receipts = {
        run.step("effect", effect_key="report", key="same-key")["receipt_id"] for run in (first, second)
    }
    assert len(receipts) == 2
    assert first.read()["budget"]["spent"] == second.read()["budget"]["spent"] == 1


def test_reject_foreign_writes_and_invalid_requests(client):
    for header, expected in [
        ({"Origin": "https://foreign.invalid"}, 403),
        ({"Host": "foreign.invalid"}, 400),
    ]:
        response = client.post(
            "/api/runs",
            json={"provider": "emulator"},
            headers={"Idempotency-Key": "new-start", **header},
        )
        assert response.status_code == expected
    post(client, provider="virtax", http=409)
    post(client, key="short", http=422)
    assert client.get("/api/runs").json()["runs"] == []


def test_stale_guest_refused_before_checkpoint(client, database):
    run = Run(client)
    machine = run.read()["branches"][0]["machine_id"]
    with database.connect() as db:
        db.execute(
            """UPDATE fake_objects SET data=jsonb_set(data,'{state,progress}','999'::jsonb)
                     WHERE id=%s""",
            (machine,),
        )
    run.step("checkpoint", expected="review")
    assert run.read()["checkpoints"] == []
    assert len(run.read()["resources"]) == 1


def test_failed_continuity_retains_cleanup_handle(client):
    run = Run(client)
    cp = run.step("checkpoint")["checkpoint_id"]
    old = run.read()["branches"]
    apply = run.worker.adapter.apply

    def diverge(*args, **kwargs):
        result = apply(*args, **kwargs)
        result["state"]["marker"] = "changed"
        return result

    with patch.object(run.worker.adapter, "apply", diverge):
        failure = run.step("restore", checkpoint_id=cp, expected="review")
    assert run.read()["branches"] == old
    run.step("destroy", resource_id=failure["machine_id"])
    assert [r["id"] for r in run.read()["resources"] if r["destroyed"]] == [failure["machine_id"]]


def test_released_reservation_stays_denied_after_regrant(client, database):
    run = Run(client)
    op = run.queue("effect", effect_key="example")
    with database.connect() as db:
        assert actions.reserve(db, op) == "held"
        run.step("policy", allowed=False)
        assert not actions.dispatch(db, op)
    run.step("policy", allowed=True)
    assert run.worker.tick()
    state = run.read()
    assert state["operations"][1]["status"] == "denied"
    assert not state["receipts"]
    assert state["reservations"][0]["status"] == "released"


def test_hibernate_keeps_identity_but_not_old_authority(client):
    run = Run(client)
    run.step("wake", "denied")
    run.step("mutate", strategy="robust")
    point = run.step("checkpoint")["checkpoint_id"]
    run.step("effect", effect_key="one")
    before = run.read()["branches"][0]
    slept = run.step("hibernate", key="sleep-once")
    assert slept["worker_id"] is None and slept["phase"] == "hibernated"
    assert run.queue("hibernate", key="sleep-once")["result"] == slept
    for kind, params in [
        ("effect", {"effect_key": "blocked"}),
        ("inspect", {}),
        ("move", {"worker_id": "local-02"}),
        ("hibernate", {}),
        ("mutate", {"strategy": "quick"}),
        ("checkpoint", {}),
        ("select", {}),
    ]:
        run.step(kind, "denied", **params)
    sibling = run.step("fork", name="sibling", checkpoint_id=point)["branch_id"]
    run.step("effect", effect_key="uncertain", branch_id=sibling, simulate="unknown", expected="review")
    run.step("policy", allowed=False)
    woke = run.step("wake")
    assert woke["phase"] == "running" and woke["machine_id"] == before["machine_id"]
    assert woke["state"] == before["state"]
    assert woke["policy_version"] == 2 and not woke["allowed"]
    assert woke["budget"] == {"limit": 2, "spent": 1, "held": 1} and woke["receipt_count"] == 1
    assert run.read()["branches"][0] == before
    run.step("effect", "denied", effect_key="one")
    run.step("policy", allowed=True)
    run.step("effect", "denied", effect_key="new")
    assert run.step("effect", effect_key="one")["reused"]
    assert len(run.read()["receipts"]) == 1


@pytest.mark.parametrize("kind", ["hibernate", "wake"])
def test_power_change_lost_reply_is_observed_only(client, database, kind):
    run = Run(client)
    if kind == "wake":
        run.step("hibernate")
    run.queue(kind)
    apply = run.worker.adapter.apply

    def interrupt(action, *args, **kwargs):
        result = apply(action, *args, **kwargs)
        if action == kind:
            raise WorkerDied
        return result

    with patch.object(run.worker.adapter, "apply", interrupt), pytest.raises(WorkerDied):
        run.worker.tick()
    branch = run.read()["branches"][0]
    assert branch["phase"] == "uncertain" and branch["worker_id"] is None
    with database.connect() as db, pytest.raises(actions.Denied):
        actions.authorize(db, run.read()["id"], {"generation": 1, "branch_id": run.main})
    run.step("policy", allowed=False)
    replacement = Worker(database, "emulator", Emulator(database))
    with patch.object(replacement.adapter, "apply", wraps=replacement.adapter.apply) as lookup:
        assert replacement.tick()
        assert lookup.call_count == 1 and lookup.call_args.kwargs["recover"]
    recovered = run.read()
    assert recovered["branches"][0]["phase"] == ("running" if kind == "wake" else "hibernated")
    op = recovered["operations"][-2]
    assert op["attempts"] == 2 and op["status"] == "succeeded" and not op["result"]["allowed"]


@pytest.mark.parametrize("field", ["marker", "machine_id", "worker_id"])
def test_wake_mismatch_locks_branch_until_restore(client, field):
    run = Run(client)
    point = run.step("checkpoint")["checkpoint_id"]
    run.step("hibernate")
    apply = run.worker.adapter.apply

    def changed(*args, **kwargs):
        observed = apply(*args, **kwargs)
        if field == "marker":
            observed["state"]["marker"] = "a" * 32
        else:
            observed[field] = None
        return observed

    with patch.object(run.worker.adapter, "apply", changed):
        run.step("wake", "review")
    assert run.read()["branches"][0]["phase"] == "uncertain"
    run.step("effect", "denied", effect_key="unsafe")
    run.step("restore", checkpoint_id=point)
    branch = run.read()["branches"][0]
    assert branch["phase"] == "running" and branch["generation"] == 2
    run.step("wake", "denied")
    run.step("effect", generation=2, effect_key="safe")


@pytest.mark.parametrize("kind", ["mutate", "move", "destroy", "inspect"])
def test_ambiguous_live_operation_cannot_authorize_reports(client, kind):
    from server.provider import ReviewRequired

    run = Run(client)
    cp = run.step("checkpoint")["checkpoint_id"]
    mid = run.read()["branches"][0]["machine_id"]
    params = {
        "mutate": {"strategy": "robust"},
        "move": {"worker_id": "local-02"},
        "destroy": {"resource_id": mid},
        "inspect": {},
    }[kind]
    apply = run.worker.adapter.apply

    def unconfirmed(*a, **kw):
        result = apply(*a, **kw)
        if kind == "move":
            result["worker_id"] = "wrong-worker"
        elif kind == "destroy":
            raise ReviewRequired("Deletion unconfirmed")
        else:
            result["state"]["progress"] += 1
        return result

    with patch.object(run.worker.adapter, "apply", unconfirmed):
        run.step(kind, "review", **params)
    assert run.read()["branches"][0]["phase"] == "uncertain"
    run.step("effect", "denied", effect_key="blocked")
    if kind == "destroy":
        run.step("destroy", "denied", resource_id=mid)
    run.step("restore", checkpoint_id=cp)
    run.step("effect", effect_key="safe", generation=2)


def test_invalid_guest_response_keeps_handle(client):
    run = Run(client)
    cp = run.step("checkpoint")["checkpoint_id"]
    apply = run.worker.adapter.apply

    def incomplete(*args, **kw):
        obj = apply(*args, **kw)
        del obj["state"]
        return obj

    with patch.object(run.worker.adapter, "apply", incomplete):
        candidate = run.step("restore", "review", checkpoint_id=cp)
    run.step("destroy", resource_id=candidate["machine_id"])
    assert run.read()["branches"][0]["generation"] == 1


@pytest.mark.parametrize("kind", ["checkpoint", "hibernate"])
def test_read_before_write_retries_as_read(client, database, kind):
    run = Run(client)
    op = run.queue(kind)
    with patch.object(run.worker.adapter, "apply", side_effect=TimeoutError):
        assert run.worker.tick()
    with database.connect() as db:
        db.execute("UPDATE operations SET next_attempt=now() WHERE id=%s", (op["id"],))
    with patch.object(run.worker.adapter, "apply", wraps=run.worker.adapter.apply) as dispatch:
        assert run.worker.tick()
        assert [(c.args[0], c.kwargs["recover"]) for c in dispatch.call_args_list] == [
            ("inspect", False),
            (kind, False),
        ]
    assert run.read()["operations"][-1]["status"] == "succeeded"


def test_native_ledger_refuses_another_cluster(database):
    database.bind_native("https://control.invalid")
    database.bind_native("https://control.invalid")
    with pytest.raises(RuntimeError, match="different Virtax"):
        database.bind_native("https://another.invalid")


def test_failure_after_verified_read_does_not_quarantine_source(client):
    from server.provider import ReviewRequired

    run = Run(client)
    original = run.worker.adapter.apply

    def fail_capture(kind, *args, **kwargs):
        if kind == "checkpoint":
            raise ReviewRequired("Doubtful storage")
        return original(kind, *args, **kwargs)

    with patch.object(run.worker.adapter, "apply", side_effect=fail_capture):
        run.step("checkpoint", expected="review")
    assert run.read()["branches"][0]["phase"] == "running"
    run.step("effect", effect_key="source-live")
