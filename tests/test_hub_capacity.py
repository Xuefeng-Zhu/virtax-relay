import unittest
from types import SimpleNamespace

from server.hub.capacity import activate, available, eligible, release, reserve


def node(**changes):
    return (
        dict(
            id="n1",
            host="dev-1",
            pool="development",
            production=False,
            isolated=True,
            healthy=True,
            valid_until=200,
            free=1,
            tasks=[],
        )
        | changes
    )


class FakeDB:
    """In-memory stand-in; real locking and SQL need a PostgreSQL integration test."""

    def __init__(self, level="read committed"):
        self.rows, self.locks, self.level = {}, [], level

    def execute(self, sql, params=()):
        found, count = [], 0
        if "current_setting" in sql:
            found = [{"level": self.level}]
        elif "pg_advisory" in sql:
            self.locks.append(params[0])
        elif sql.startswith("SELECT node_id"):
            found = [self.rows[params[0]]] if params[0] in self.rows else []
        elif sql.startswith("SELECT"):
            hosts = [r["host_id"] for r in self.rows.values() if r["state"] == "pending"]
            found = (
                [{"n": hosts.count(params[0])}]
                if params
                else [{"host_id": h, "n": hosts.count(h)} for h in set(hosts)]
            )
        elif sql.startswith("INSERT"):
            env, node_id, host, until = params
            count = int(env not in self.rows)
            self.rows.setdefault(
                env, dict(node_id=node_id, host_id=host, state="pending", valid_until=until)
            )
        else:
            row = self.rows.get(params[0])
            activating = "SET state = 'active'" in sql
            if (
                row
                and row["state"] != "released"
                and (
                    not activating
                    or (
                        (row["node_id"], row["host_id"]) == params[1:3]
                        and row["valid_until"] > params[3]
                    )
                )
            ):
                row["state"], count = "active" if activating else "released", 1
        return SimpleNamespace(
            rowcount=count, fetchall=lambda: found, fetchone=lambda: found[0] if found else None
        )


class CapacityTests(unittest.TestCase):
    def test_rejects_unsafe_nodes(self):
        bad = dict(
            id=[None, "", 3],
            host=[None, " "],
            pool=["production", None],
            production=[True, None, 0],
            isolated=[False, 1, None],
            healthy=[False, "yes"],
            valid_until=[100, 99, True, 200.0],
            free=[True, False, -1, 1.0],
            tasks=[None, ()],
        )
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertEqual(eligible([node(**{key: value})], [], 100), [])
            with self.subTest(missing=key):
                item = node()
                del item[key]
                self.assertEqual(eligible([item], [], 100), [])

    def test_rejects_duplicates_and_production_aliases(self):
        self.assertEqual(eligible([node(), node(host="dev-2")], [], 100), [])
        alias = node(id="p", host="DEV-1.", production=True, valid_until=1)
        self.assertEqual(eligible([node(), alias], [], 100), [])
        self.assertEqual(eligible([node()], [" Dev-1. "], 100), [])
        with self.assertRaises(TypeError):
            eligible([node()], "dev-1", 100)

    def test_keeps_full_nodes_as_detached_copies(self):
        source = [node(free=0)]
        result = eligible(source, [], 100)
        result[0]["tasks"].append("x")
        self.assertEqual((len(result), source[0]["tasks"]), (1, []))

    def test_aliases_share_pending_capacity(self):
        db, nodes = FakeDB(), [node(free=2), node(id="n2", host="DEV-1.", free=1)]
        self.assertTrue(reserve(db, nodes, [], 100, "n1", "e1"))
        self.assertFalse(reserve(db, nodes, [], 100, "n2", "e2"))
        self.assertEqual([n["free"] for n in available(db, nodes, [], 100)], [0, 0])
        self.assertIn("hub-capacity:host:dev-1", db.locks)
        self.assertTrue(activate(db, "e1", "n1", "dev-1", 100))
        self.assertEqual(available(db, nodes, [], 100)[0]["free"], 1)

    def test_environment_lifecycle(self):
        db, nodes = FakeDB(), [node(free=2), node(id="n2", host="dev-2")]
        self.assertTrue(reserve(db, nodes, [], 100, "n1", "e"))
        self.assertTrue(reserve(db, nodes, [], 100, "n1", "e"))
        self.assertFalse(reserve(db, nodes, [], 100, "n2", "e"))
        self.assertFalse(activate(db, "e", "n2", "dev-2", 100))
        self.assertFalse(activate(db, "e", "n1", "dev-1", 200))
        self.assertTrue(release(db, "e"))
        self.assertFalse(release(db, "e"))
        self.assertFalse(activate(db, "e", "n1", "dev-1", 100))
        self.assertFalse(reserve(db, nodes, [], 100, "n1", "e"))
        self.assertEqual(db.rows["e"]["state"], "released")

    def test_expired_pending_is_not_recycled(self):
        db = FakeDB()
        self.assertTrue(reserve(db, [node()], [], 100, "n1", "old"))
        fresh = [node(valid_until=400)]
        self.assertFalse(reserve(db, fresh, [], 300, "n1", "old"))
        self.assertFalse(reserve(db, fresh, [], 300, "n1", "new"))
        self.assertFalse(reserve(db, [node()], [], 200, "n1", "late"))

    def test_rejects_repeatable_read(self):
        with self.assertRaises(RuntimeError):
            reserve(FakeDB("repeatable read"), [node()], [], 100, "n1", "e")
