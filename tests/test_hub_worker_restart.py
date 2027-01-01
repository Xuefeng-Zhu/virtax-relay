"""Real worker loss against PostgreSQL. A local inventory stands in for the VM provider."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from types import SimpleNamespace

import pytest
from test_hub_controller import Effect
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import Driver, action, new, prepare

from durable.engine import Conflict
from server.hub.jobs import Runner
from server.hub.orchestrator import Controller
from server.hub.worker import Worker


def _die_after_apply(database, pid, oid, directory):
    class Lost(Driver):
        def apply(self, op, guard):
            receipt = super().apply(op, guard)
            (directory / receipt["external_id"]).write_text(json.dumps(receipt))
            os._exit(43)  # No exception handler, finally block, heartbeat or Hub receipt.

    driver = Lost(SimpleNamespace(database=database, pid=pid))
    Worker(database, "first", {"fork": driver}).tick(oid)


def _tick(h, driver):
    telemetry = SimpleNamespace(signals=lambda pid: [], overloaded=lambda pid: False)
    controller = Controller(
        h.database, h.owner, h.pid, {"fork": driver}, worker_id="second", telemetry=telemetry
    )
    try:
        controller.tick()
        assert controller.wait_idle(timeout=10)
        assert not controller.errors
    finally:
        controller.close()


def _expire(h, oid):
    with h.database.connect() as db:
        assert (
            db.execute(
                """UPDATE dw_steps SET due_at=clock_timestamp()-interval '1 second'
            WHERE run_id=%s AND path='apply' AND status='running'""",
                (oid,),
            ).rowcount
            == 1
        )


def test_restart_during_planning_recovers_original_fork_once(hub, tmp_path):
    h = hub
    prepare(h)
    path = new(h)
    assert not h.get(path)["environment_id"]

    def submit(_):
        return h.post(path + "/actions", {"action": "plan", "version": 1}, h.dev, key="plan")

    with ThreadPoolExecutor(max_workers=10) as pool:
        submissions = list(pool.map(submit, range(10)))
    assert all(r == submissions[0] for r in submissions)
    task = h.get(path)
    oid = task["run_id"]
    child = get_context("spawn").Process(
        target=_die_after_apply, args=(h.database, h.pid, oid, tmp_path)
    )
    child.start()
    child.join(20)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("Worker failed to exit")
    assert child.exitcode == 43
    [machine] = tmp_path.iterdir()
    prepare(h, 43)

    class Restarted(Driver):
        reads = 0

        def apply(self, op, guard):
            pytest.fail("fork replayed")

        def lookup(self, op):
            assert op["id"] == oid
            self.reads += 1
            return json.loads(machine.read_text())

    driver = Restarted(h)
    _tick(h, driver)
    assert driver.reads == 0  # Still leased.
    _expire(h, oid)
    _tick(h, driver)
    _tick(h, driver)
    assert driver.reads == 1
    row = h.get(path)
    assert row["status"] == "plan_review" and row["base_version"] == 42
    assert row["environment_id"] == task["environment_id"]
    with h.database.connect() as db:
        only = db.execute(
            """SELECT external_id FROM hub_resource WHERE project_id=%s
            AND kind='vm' AND released_at IS NULL""",
            (h.pid,),
        ).fetchall()
        assert only == [{"external_id": machine.name}]
        assert db.execute(
            "SELECT attempt,status FROM dw_steps WHERE run_id=%s AND path='apply'", (oid,)
        ).fetchone() == {"attempt": 1, "status": "succeeded"}
    second = new(h)
    action(h, second, "plan")
    assert h.get(second)["base_version"] == 43


@pytest.mark.parametrize("already_held", [False, True])
def test_unknown_outcome_survives_reaping_and_parallel_restarts(hub, already_held):
    oid = hub.enqueue()
    runner = Runner(hub.database)
    lease = runner.claim("lost", ["fork"], oid)
    runner.recover_expired(hub.pid, oid)
    runner.engine.heartbeat(lease)
    _expire(hub, oid)
    runner.recover_expired("unrelated-project", oid)
    if already_held:
        # A second worker may already have expired the durable step, without
        # updating the Hub projection.
        assert runner.claim("another", ["fork"], oid) is None
    driver = Effect()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: _tick(hub, driver), range(2)))
    with pytest.raises(Conflict):
        runner.guard(lease)
    with hub.database.connect() as db:
        assert db.execute("SELECT status FROM hub_operation WHERE id=%s", (oid,)).fetchone() == {
            "status": "held"
        }
        assert (
            db.execute(
                "SELECT count(*) AS n FROM hub_audit WHERE object_id=%s AND event='lease_expired'",
                (oid,),
            ).fetchone()["n"]
            == 1
        )
    assert driver.writes == 0
