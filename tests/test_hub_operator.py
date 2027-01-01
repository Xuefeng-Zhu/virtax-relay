import hashlib
import json
import unittest

from server.hub.operator import (
    REQUIREMENTS,
    OperatorError,
    validate_inventory,
    validate_receipt,
)


def receipt(feature="tasks", **changes):
    value = {
        "project_id": "p1",
        "feature": feature,
        "environment_id": "env-1",
        "generation": 2,
        "revision_id": "rev-1",
        "passed": True,
        "checks": {name: f"evidence-{name}" for name in REQUIREMENTS[feature][1]},
    }
    return {**value, **changes}


def check(value, feature="tasks", sha=None):
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return validate_receipt(raw, sha or hashlib.sha256(raw).hexdigest(), "p1", feature)


class ReceiptTests(unittest.TestCase):
    def test_accepts_every_feature(self):
        for feature in REQUIREMENTS:
            with self.subTest(feature=feature):
                self.assertEqual(check(receipt(feature), feature)["feature"], feature)

    def test_rejects_mismatches(self):
        checks = receipt()["checks"]
        cases = [
            receipt(project_id="p2"),
            receipt(feature="previews"),
            receipt(passed=False),
            receipt(passed=1),
            receipt(generation=True),
            receipt(generation="2"),
            receipt(environment_id=""),
            receipt(revision_id=None),
            receipt(extra=1),
            receipt(checks={}),
            receipt(checks={**checks, "unknown": "e"}),
            receipt(checks={**checks, "qa": " "}),
            {key: value for key, value in receipt().items() if key != "passed"},
            [],
            b"not json",
            b"\xff",
            b'{"passed":true,"passed":true}',
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(OperatorError):
                check(case)

    def test_production_requires_feature_specific_check(self):
        value = receipt("recovery")
        del value["checks"]["recovery"]
        with self.assertRaises(OperatorError):
            check(value, "recovery")

    def test_digest_binds_raw_bytes(self):
        raw = json.dumps(receipt()).encode()
        with self.assertRaises(OperatorError):
            check(raw + b"\n", sha=hashlib.sha256(raw).hexdigest())

    def test_unknown_feature(self):
        with self.assertRaises(OperatorError):
            check(receipt(), "unknown")


class InventoryTests(unittest.TestCase):
    entry = {"tenant": "t", "line_id": "l", "digest": "a" * 64}

    def test_accepts_distinct_lines(self):
        items = [self.entry, {**self.entry, "line_id": "m"}]
        self.assertEqual(validate_inventory(json.dumps(items).encode()), items)

    def test_rejects_invalid_inventory(self):
        cases = [
            {},
            [None],
            [self.entry, self.entry],
            [self.entry, {**self.entry, "digest": "b" * 64}],
            [{**self.entry, "extra": 1}],
            [{**self.entry, "tenant": ""}],
            [{**self.entry, "line_id": 1}],
            [{**self.entry, "digest": "z" * 64}],
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(OperatorError):
                validate_inventory(json.dumps(case).encode())


if __name__ == "__main__":
    unittest.main()
