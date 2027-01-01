import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from server.hub import orchestrator


def op(oid, kind, status="queued", created=0):
    return {"id": oid, "kind": kind, "status": status, "created_at": created}


class FakeDB:
    def __init__(self):
        self.operations, self.incidents, self.archives = [], [], []

    def connect(self):
        return nullcontext(self)

    def transaction(self):
        return nullcontext()

    def execute(self, query, params):
        if "FROM hub_operation" in query:
            rows = [dict(r) for r in self.operations if r["status"] in ("queued", "held")]
        elif "FROM hub_incident" in query:
            rows = self.incidents
        else:
            rows = self.archives
        return SimpleNamespace(fetchall=lambda: list(rows))


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.calls, self.events = [], []
        self.blocked = set()
        self.release = threading.Event()
        self.started = {}
        self.finished = {}
        test = self

        class FakeWorker:
            def __init__(self, *args):
                pass

            def tick(self, oid):
                test.calls.append(("tick", oid))
                test.event(test.started, oid).set()
                if oid in test.blocked:
                    test.release.wait(5)
                for row in test.db.operations:
                    if row["id"] == oid:
                        row["status"] = "done"
                test.event(test.finished, oid).set()

            def reconcile(self, pid, oid):
                test.calls.append(("reconcile", pid, oid))

        self.monitor = SimpleNamespace(
            respond=lambda db, access, iid, nodes: self.events.append("respond"),
            captures=lambda db, access, overloaded, health: (
                self.events.append("capture") or {"capture_mode": "normal"}
            ),
        )
        self.operations = SimpleNamespace(observe=lambda *a, **k: None)
        self.retention = SimpleNamespace(stage=lambda *a: None)
        self.telemetry = SimpleNamespace(
            signals=lambda pid: iter(()),
            nodes=lambda pid: [],
            overloaded=lambda pid: False,
        )
        for name, value in (
            ("Worker", FakeWorker),
            ("grant", lambda *a: object()),
            ("monitor", self.monitor),
            ("operations", self.operations),
            ("retention", self.retention),
        ):
            patcher = patch.object(orchestrator, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        kinds = ("page", "notify", "recover", "capture")
        self.controller = orchestrator.Controller(
            self.db,
            "actor",
            "project",
            dict.fromkeys(kinds, object()),
            worker_id="worker",
            telemetry=self.telemetry,
        )
        self.addCleanup(self.controller.close)
        self.addCleanup(self.release.set)  # Runs before close.

    def event(self, events, oid):
        return events.setdefault(oid, threading.Event())

    def test_blocked_capture_does_not_delay_delivery_or_recovery(self):
        self.db.operations = [
            op("c1", "capture"),
            op("c2", "capture", created=1),
            op("p1", "page"),
            op("r1", "recover"),
        ]
        self.blocked.add("c1")

        self.controller.tick()

        for oid in ("p1", "r1"):
            self.assertTrue(self.event(self.finished, oid).wait(2))
        self.assertTrue(self.event(self.started, "c1").wait(2))
        self.controller.tick()
        self.assertEqual(self.calls.count(("tick", "c1")), 1)
        self.assertNotIn(("tick", "c2"), self.calls)
        self.assertFalse(self.controller.wait_idle(timeout=0))

        self.release.set()
        self.assertTrue(self.controller.wait_idle(timeout=2))
        self.controller.tick()
        self.assertTrue(self.controller.wait_idle(timeout=2))
        self.assertIn(("tick", "c2"), self.calls)

    def test_page_and_notify_share_one_slot(self):
        self.db.operations = [op("p1", "page"), op("n1", "notify", created=1)]
        self.blocked.add("p1")

        self.controller.tick()
        self.assertTrue(self.event(self.started, "p1").wait(2))
        self.controller.tick()

        self.assertEqual(self.calls, [("tick", "p1")])

    def test_held_is_only_reconciled_and_does_not_starve_queued(self):
        self.db.operations = [
            op("h1", "page", "held"),
            op("q1", "page", created=1),
            op("q2", "page", created=2),
        ]
        for _ in range(4):
            self.controller.tick()
            self.assertTrue(self.controller.wait_idle(timeout=2))

        self.assertEqual(
            self.calls,
            [
                ("tick", "q1"),
                ("reconcile", "project", "h1"),
                ("tick", "q2"),
                ("reconcile", "project", "h1"),
            ],
        )

    def test_failures_do_not_prevent_response_or_leak_payloads(self):
        def fail(*args, **kwargs):
            raise ValueError("secret payload")

        def signals(pid):
            yield {"value": "secret payload"}
            fail()

        self.telemetry.signals = signals
        self.telemetry.nodes = fail
        self.operations.observe = fail
        self.monitor.captures = fail
        self.retention.stage = fail
        self.db.incidents = [{"id": "i1"}]
        self.db.archives = [{"task_id": "t1"}]

        self.controller.tick()

        self.assertEqual(self.events, ["respond"])
        labels = set(self.controller.errors)
        for stage in ("signals", "nodes", "observe", "capture", "archive"):
            self.assertIn(f"{stage}:ValueError", labels)
        self.assertNotIn("secret", " ".join(labels))

    def test_response_is_planned_before_capture(self):
        self.db.incidents = [{"id": "i1"}]
        self.controller.tick()
        self.assertEqual(self.events, ["respond", "capture"])

    def test_slow_health_reader_never_blocks_the_next_recovery_tick(self):
        started = threading.Event()
        reads, samples = [], []

        def read(pid):
            reads.append(pid)
            started.set()
            self.release.wait(3)
            return {"generation": 1}

        self.monitor.captures = lambda db, access, overloaded, health: samples.append(health)
        self.controller._health_reader = read
        self.controller.tick()
        self.assertTrue(started.wait(1))
        self.db.operations = [op("r1", "recover")]
        self.controller.tick()
        self.assertTrue(self.event(self.finished, "r1").wait(1))
        self.assertFalse(self.controller.wait_idle(timeout=0))
        self.assertEqual(reads, ["project"])
        self.assertEqual(samples, [{}, {}])
        self.release.set()
        self.assertTrue(self.controller.wait_idle(timeout=2))
        self.controller.tick()
        self.assertEqual(samples[-1], {"generation": 1})

    def test_controller_without_a_remover_never_fences_media(self):
        self.retention.reclaim = lambda *_: self.fail("not enabled")
        self.controller.tick()
        self.assertTrue(self.controller.wait_idle(2))
        self.assertFalse(self.controller.errors)

    def test_blocked_reclaim_does_not_stall_urgent_work(self):
        now = [100.0]
        provider = object()
        started = threading.Event()
        calls = []

        def reclaim(db, access, point_remover):
            calls.append((db, access, point_remover))
            started.set()
            self.release.wait(5)

        self.retention.reclaim = reclaim
        self.db.operations = []
        with patch.object(orchestrator, "monotonic", side_effect=lambda: now[0]):
            controller = orchestrator.Controller(
                self.db,
                "actor",
                "project",
                {"page": object()},
                worker_id="test",
                telemetry=self.telemetry,
                point_remover=provider,
            )
            try:
                controller.tick()
                self.assertTrue(started.wait(2))
                self.assertEqual(len(calls), 1)
                self.assertIs(calls[0][0], self.db)
                self.assertIs(calls[0][2], provider)

                now[0] = 161.0
                self.db.operations = [op("p1", "page")]
                controller.tick()
                self.assertTrue(self.event(self.finished, "p1").wait(2))
                self.assertEqual(len(calls), 1)

                self.db.operations = []
                self.release.set()
                self.assertTrue(controller.wait_idle(2))
                now[0] = 162.0
                controller.tick()
                self.assertTrue(controller.wait_idle(2))
                self.assertEqual(len(calls), 2)
                self.assertIs(calls[1][0], self.db)
                self.assertIs(calls[1][2], provider)
            finally:
                self.release.set()
                controller.close()
                self.assertTrue(controller.wait_idle(2))

    def test_reclaim_timeout_is_labeled_and_retried_after_cooldown(self):
        now = [100.0]
        calls = []

        def reclaim(db, access, point_remover):
            calls.append(point_remover)
            if len(calls) == 1:
                raise TimeoutError("private provider detail")

        self.retention.reclaim = reclaim
        self.db.operations = []
        with patch.object(orchestrator, "monotonic", side_effect=lambda: now[0]):
            controller = orchestrator.Controller(
                self.db,
                "actor",
                "project",
                {"page": object()},
                worker_id="test",
                telemetry=self.telemetry,
                point_remover=object(),
            )
            try:
                for timestamp, expected_calls in ((100.0, 1), (159.0, 1), (161.0, 2)):
                    now[0] = timestamp
                    controller.tick()
                    self.assertTrue(controller.wait_idle(2))
                    self.assertEqual(len(calls), expected_calls)
                    self.assertEqual(list(controller.errors), ["reclaim:TimeoutError"])
            finally:
                controller.close()
                self.assertTrue(controller.wait_idle(2))

    def test_nothing_is_submitted_without_ownership(self):
        self.db.operations = [op("p1", "page")]
        with patch.object(orchestrator, "grant", side_effect=PermissionError):
            self.controller.tick()
        self.assertTrue(self.controller.wait_idle(timeout=2))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
