# tests/test_hub_response.py
import copy
import unittest
from collections import namedtuple
from unittest import mock

from server.hub import response
from server.hub.identity import Problem

Intent = namedtuple("Intent", "operation_id project_id environment_id generation actor_id mode")


class Database:
    def __init__(self):
        self.approved = {"current", "prior"}

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, _sql, params):
        valid = set(params[-2:]) <= self.approved
        return mock.Mock(fetchone=lambda: {"ok": 1} if valid else None)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.store, self.intents = {}, []
        store, intents = self.store, self.intents

        class Journal:
            def __init__(self, _database, op, key, check):
                self.op, self.key = op, key
                self.state = copy.deepcopy(store.get(key, {}))

            def __call__(self, intent, event, state):
                assert intent.operation_id == self.op["id"]
                intents.append(intent.operation_id)
                store[self.key] = copy.deepcopy(state)

        self.engine = mock.Mock()
        self.engine.recover.return_value = {
            "status": "recovered",
            "revision_id": "prior",
            "generation": 4,
        }
        self.engine.fence.return_value = {"status": "fenced"}
        self.engine.takeover.return_value = {
            "status": "active",
            "revision_id": "current",
            "generation": 5,
        }
        for name, value in (
            ("Journal", Journal),
            ("HostIntent", Intent),
            ("RecoveryCoordinator", mock.Mock(return_value=self.engine)),
        ):
            patcher = mock.patch.object(response, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.database, self.backend = Database(), mock.Mock()
        self.backend.current_host.return_value = "old"
        self.backend_for = mock.Mock(return_value=self.backend)
        self.policy = mock.Mock(
            return_value={"action": "rollback", "revision_id": "prior", "formats": ["v1"]}
        )
        self.recovery = response.Recovery(self.database, self.backend_for, self.policy)
        self.op = {
            "id": "op",
            "digest": "sha",
            "project_id": "p",
            "environment_id": "e",
            "generation": 4,
            "actor_id": "a",
            "kind": "recover",
            "intent": {"incident_id": "i", "revision_id": "current", "kind": "recover"},
        }

    def takeover_policy(self):
        self.policy.return_value = {"action": "takeover", "revision_id": "current", "target_host": "new"}

    def apply(self):
        return self.recovery.apply(self.op, lambda: None)

    def test_rolls_back_to_approved_revision(self):
        result = self.apply()
        self.assertEqual("succeeded", result["recovery"])
        self.assertEqual("prior", result["revision_id"])
        self.assertEqual(4, result["writer_generation"])

    def test_unapproved_revision_never_touches_backend(self):
        self.policy.return_value["revision_id"] = "new-version"
        self.assertEqual("intervention", self.apply()["recovery"])
        self.backend_for.assert_not_called()
        self.engine.recover.assert_not_called()

    def test_undeclared_compatibility_requires_intervention(self):
        self.policy.return_value["formats"] = []
        self.assertEqual("intervention", self.apply()["recovery"])
        self.backend_for.assert_not_called()

    def test_failed_fence_never_takes_over(self):
        self.takeover_policy()
        self.engine.fence.return_value = {"status": "manual-review"}
        self.assertEqual("intervention", self.apply()["recovery"])
        self.engine.takeover.assert_not_called()

    def test_verified_fence_allows_takeover(self):
        self.takeover_policy()
        result = self.apply()
        self.assertEqual("succeeded", result["recovery"])
        self.assertEqual(5, result["writer_generation"])
        self.assertEqual("op.fence", self.engine.fence.call_args.args[0].operation_id)
        self.assertEqual({"op"}, set(self.intents))

    def test_wrong_generation_is_not_success(self):
        self.engine.recover.return_value["generation"] = 5
        self.assertEqual("intervention", self.apply()["recovery"])

    def test_lost_takeover_requires_live_writer_even_without_vm_inventory(self):
        self.takeover_policy()
        self.engine.takeover.return_value["host_id"] = "new"
        first = self.apply()
        self.backend.scope = ("p", "e")
        self.backend.current_host.return_value = "new"
        for writer in (None, (4, "old"), (5, "old"), (5.0, "new"), (6, "new")):
            self.backend.writer.return_value = writer
            self.assertIsNone(self.recovery.lookup(self.op))
            with self.assertRaises(Problem):
                self.apply()
        self.backend.writer.side_effect = TimeoutError
        self.assertIsNone(self.recovery.lookup(self.op))
        self.backend.writer.side_effect = None
        self.backend.writer.return_value = (5, "new")
        self.backend.scope = ("other", "e")
        self.assertIsNone(self.recovery.lookup(self.op))
        self.backend.scope = ("p", "e")
        self.backend.current_host.return_value = "old"
        self.assertIsNone(self.recovery.lookup(self.op))
        self.backend.current_host.return_value = "new"
        self.assertEqual(first, self.recovery.lookup(self.op))
        self.assertEqual(first, self.apply())
        self.database.approved.clear()
        self.assertIsNone(self.recovery.lookup(self.op))
        self.engine.takeover.assert_called_once()

    def test_legacy_receipt_is_still_readable(self):
        receipt = self.apply()
        journal = next(iter(self.store.values()))
        journal["operations"] = {"op": {"result": journal["response"].pop("receipt")}}
        self.assertEqual(self.recovery.lookup(self.op), receipt)

    def test_lookup_and_repeat_apply_do_not_reapply(self):
        first = self.apply()
        self.policy.reset_mock()
        self.engine.reset_mock()
        before = copy.deepcopy(self.store)
        self.assertEqual(first, self.recovery.lookup(self.op))
        self.assertEqual(first, self.apply())
        self.assertEqual(before, self.store)
        self.policy.assert_not_called()
        self.assertEqual([], self.engine.method_calls)

    def test_unknown_outcome_is_never_replayed(self):
        self.engine.recover.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.apply()
        self.assertIsNone(self.recovery.lookup(self.op))
        self.assertEqual("intervention", self.apply()["recovery"])
        self.engine.recover.assert_called_once()
        self.policy.assert_called_once()

    def test_fenced_run_has_no_effect(self):
        guard = mock.Mock(side_effect=PermissionError)
        with self.assertRaises(PermissionError):
            self.recovery.apply(self.op, guard)
        self.backend_for.assert_not_called()
        self.assertEqual({}, self.store)


if __name__ == "__main__":
    unittest.main()
