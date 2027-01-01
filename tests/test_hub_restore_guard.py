"""An authorized restore must still refer to the same live archive at every write."""

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_retention import Provider
from test_hub_workflow import action, advance, new, prepare

from durable.engine import UnknownOutcome
from server.hub import development, retention
from server.hub.identity import Problem, grant
from server.hub.jobs import Runner, check, operation


@pytest.fixture
def restore(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    task = advance(h, path, "fork")
    action(h, path, "suspend")
    advance(h, path, "suspend")
    tid, source = task["id"], task["environment_id"]
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        development.request_archive(db, h.pid, tid, "abandoned")
        assert retention.stage(db, access, tid) == []
        return retention.request_restore(db, access, tid, source, "restore")


def test_claim_after_seven_days_is_denied_even_if_deadline_was_extended(hub, restore):
    with hub.database.connect() as db, db.transaction():
        op = operation(db, hub.pid, restore)
        check(db, op)
        db.execute(
            """UPDATE hub_archive SET archived_at=clock_timestamp()-interval '168 hours'
               WHERE task_id=%s""",
            (op["intent"]["task_id"],),
        )
    assert Runner(hub.database).claim("lab", ["restore"], restore) is None
    with hub.database.connect() as db, db.transaction():
        assert operation(db, hub.pid, restore)["status"] == "denied"
        target = db.execute(
            "SELECT status,source_point FROM hub_environment WHERE id=%s", (op["environment_id"],)
        ).fetchone()
        assert target == {"status": "retired", "source_point": None}
        deadline = db.execute(
            "SELECT expires_at FROM hub_archive WHERE task_id=%s", (op["intent"]["task_id"],)
        ).fetchone()["expires_at"]
        [removal] = retention.collect(db, hub.pid, deadline)
        assert removal["point_id"] == op["intent"]["point_id"]


def test_restore_checks_the_actual_archive_and_both_environments(hub, restore):
    with hub.database.connect() as db, db.transaction():
        op = operation(db, hub.pid, restore)
        info = op["intent"]
        task, source, snap = info["task_id"], info["archive_source"], info["point_id"]
        for sql, key in (
            ("UPDATE hub_archive SET expires_at=clock_timestamp() WHERE task_id=%s", task),
            ("UPDATE hub_archive SET status='cleanup_due' WHERE task_id=%s", task),
            (
                "UPDATE hub_archive a SET point_id=(SELECT base_point FROM hub_task WHERE id=a.task_id) "
                "WHERE task_id=%s",
                task,
            ),
            ("UPDATE hub_task SET environment_id=NULL WHERE id=%s", task),
            ("UPDATE hub_environment SET source_point=NULL WHERE id=%s", source),
            ("UPDATE hub_environment SET source_point=NULL WHERE id=%s", op["environment_id"]),
            ("UPDATE hub_point SET status='removing' WHERE id=%s", snap),
            ("UPDATE hub_point SET expires_at=clock_timestamp() WHERE id=%s", snap),
        ):
            with db.transaction(force_rollback=True):
                assert db.execute(sql, (key,)).rowcount == 1
                with pytest.raises(Problem) as denied:
                    check(db, op)
                assert denied.value.code == "expired"
        check(db, op)


@pytest.mark.parametrize("before_write", (True, False))
def test_restore_losing_retention_fences_next_write_and_receipt(hub, restore, before_write):
    class Interrupted(Provider):
        def apply(self, op, guard):
            receipt = None if before_write else super().apply(op, guard)
            with hub.database.connect() as db, db.transaction():
                db.execute(
                    "UPDATE hub_archive SET status='cleanup_due' WHERE task_id=%s",
                    (op["intent"]["task_id"],),
                )
            return super().apply(op, guard) if before_write else receipt

    driver = Interrupted(hub)
    runner = Runner(hub.database)
    lease = runner.claim("lab", ["restore"], restore)
    assert lease
    with pytest.raises(UnknownOutcome) as held:
        runner.execute(lease, driver)
    assert isinstance(held.value.__cause__, Problem)
    assert held.value.__cause__.code == "expired"
    assert driver.events == ([] if before_write else ["restore"])
    with hub.database.connect() as db:
        op = operation(db, hub.pid, restore)
        assert op["status"] == "held" and op["receipt"] is None
        assert (
            db.execute(
                "SELECT source_point FROM hub_environment WHERE id=%s", (op["environment_id"],)
            ).fetchone()["source_point"]
            == op["intent"]["point_id"]
        )
        assert not db.execute(
            "SELECT 1 FROM hub_resource WHERE environment_id=%s", (op["environment_id"],)
        ).fetchone()
