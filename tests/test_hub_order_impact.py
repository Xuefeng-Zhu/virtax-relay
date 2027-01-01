"""Pure adapter tests. The fake host has no database connection or container commands."""

import hashlib
import json
import re
import subprocess

import pytest

from scripts.hub_order_impact import OrderCompensation, OrderImpact
from server.hub.identity import digest

REQUEST = dict(
    project_id="p",
    environment_id="e",
    generation=2,
    kind="missing_order",
    objects=["21", "1121", "1105"],
)
KEY = digest(["p", "incident", "reconcile_order", "1105"])


def dispatch(item, code):
    body = dict(id=item, key=f"ship-{item}")
    payload = json.dumps(body, sort_keys=True).encode()
    return dict(**body, sha256=hashlib.sha256(payload).hexdigest(), code=code)


class Host:
    scope = ("p", "e", 2)

    def __init__(self):
        self.orders = {"21": "2|incompatible", "1105": "2|incompatible", "1121": "1|shipped"}
        self.status = {"21": "pending", "1105": "pending", "1121": "shipped"}
        self.dead = [json.dumps({"format": 2, "shipment_id": n}) for n in (21, 1105, 3040)]
        self.receipts = {}
        self.carrier = [dispatch(1121, code) for code in (503, 200)]
        self.calls = []
        self.writes = 0

    def _sql(self, sql):
        self.calls.append(sql)
        if sql.startswith("SELECT id,format,state"):
            ids = re.search(r"IN \(([0-9,]+)\)", sql)[1].split(",")
            return "\n".join(f"{k}|{v}" for k, v in self.orders.items() if k in ids)
        if sql.startswith("SELECT to_regclass"):
            return "t" if self.receipts else "f"
        if sql.startswith("SELECT order_id FROM"):
            return self.receipts.get(sql.split("'")[1], "")
        assert sql.strip().startswith("BEGIN;") and sql.strip().endswith("COMMIT;")
        assert "UPDATE public.orders SET format=1,state='ready'" in sql
        assert "WHERE id=1105 AND format=2 AND state='incompatible'" in sql
        assert f"SELECT '{KEY}',id FROM moved RETURNING order_id" in sql
        self.receipts[KEY] = "1105"
        self.orders["1105"] = "1|ready"
        self.writes += 1
        return "1105"

    def _exec(self, *args):
        self.calls.append(args)
        if args == ("observer", "cat", "/tmp/receipts.jsonl"):
            return "\n".join(map(json.dumps, self.carrier))
        assert args[:3] == ("redis", "redis-cli", "--json")
        if args[3:5] == ("HMGET", "status"):
            return json.dumps([self.status.get(item) for item in args[5:]])
        assert args[3:] == ("LRANGE", "dead", "0", "-1")
        return json.dumps(self.dead)


def test_impact_is_read_only_and_binds_all_request_fields():
    host = Host()
    request = REQUEST | {"incident_id": "incident", "version": 3}
    assert OrderImpact(host)(request) == dict(
        request_digest=digest(request), action="reconcile_order", items=["1105", "21"], complete=True
    )
    assert not host.writes
    assert all(sql.startswith("SELECT ") for sql in host.calls if isinstance(sql, str))
    host.orders["1105"], host.status["1105"] = "1|shipped", "shipped"
    host.carrier.extend(dispatch(1105, code) for code in (503, 200))
    assert OrderImpact(host)(REQUEST | {"objects": ["1105", "1121"]})["items"] == []


@pytest.mark.parametrize("codes", [[503], [200], [503, 200]])
def test_dispatch_seen_after_review_prevents_requeue(codes):
    host = Host()
    assert "1105" in OrderImpact(host)(REQUEST)["items"]
    host.carrier.extend(dispatch(1105, code) for code in codes)
    with pytest.raises(ValueError):
        OrderImpact(host)(REQUEST)
    with pytest.raises(ValueError):
        OrderCompensation(host, "incident").execute("reconcile_order", "1105", KEY)
    assert not host.writes


@pytest.mark.parametrize("fault", ["empty", "missing", "duplicate", "id", "key", "sha256"])
def test_incomplete_or_conflicting_carrier_evidence_is_unknown(fault):
    host = Host()
    if fault == "empty":
        host.carrier.clear()
    elif fault == "missing":
        host.carrier.pop()
    elif fault == "duplicate":
        host.carrier.append(host.carrier[-1])
    else:
        host.carrier[-1][fault] = "other"
    with pytest.raises(ValueError):
        OrderImpact(host)(REQUEST)
    assert not host.writes


@pytest.mark.parametrize(
    "changed",
    [
        {"kind": "other"},
        {"generation": 3},
        {"generation": 2.0},
        {"environment_id": "other"},
        {"project_id": "other"},
        {"objects": []},
        {"objects": [1105]},
        {"objects": "1105"},
        {"objects": ["01105"]},
        {"objects": ["1;"]},
        {"objects": ["0"]},
        {"objects": ["1000000"]},
        {"objects": ["1105", "1105"]},
    ],
)
def test_wrong_inputs_do_not_read(changed):
    host = Host()
    with pytest.raises(ValueError):
        OrderImpact(host)(REQUEST | changed)
    assert not host.calls


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "pending",
        "absent",
        "format",
        "shipped",
        "dead",
        "duplicate",
        "invalid",
        "late",
    ],
)
def test_ambiguous_evidence_never_returns_a_partial_scope(fault):
    host = Host()
    if fault == "missing":
        del host.orders["1105"]
    elif fault == "pending":
        host.orders["1105"] = "2|queued"
    elif fault == "absent":
        del host.status["1105"]
    elif fault == "format":
        host.orders["1105"] = "1|incompatible"
    elif fault == "shipped":
        host.status["1121"] = "pending"
    elif fault == "dead":
        host.dead.pop(1)
    elif fault == "duplicate":
        host.dead.append(host.dead[1])
    elif fault == "invalid":
        host.dead[1] = '{"format": 2, "shipment_id": "1105"}'
    else:

        def changed(*args):
            host.orders["1105"] = "1|ready"
            return Host._exec(host, *args)

        host._exec = changed
    with pytest.raises(ValueError):
        OrderImpact(host)(REQUEST)
    assert not host.writes


def test_one_receipt_replays_after_restart_without_mutating_dead_letters():
    host = Host()
    initial = list(host.dead)
    adapter = OrderCompensation(host, "incident")
    assert adapter.lookup(KEY) is None and not host.writes
    proof = {"key": KEY, "applied": True}
    assert adapter.execute("reconcile_order", "1105", KEY) == proof
    restarted = OrderCompensation(host, "incident")
    assert restarted.lookup(KEY) == restarted.execute("reconcile_order", "1105", KEY) == proof
    assert host.writes == 1 and host.orders["1105"] == "1|ready" and host.dead == initial
    with pytest.raises(ValueError):
        OrderCompensation(host, "other").lookup(KEY)


def test_effect_rechecks_scope_identity_and_evidence():
    host = Host()
    adapter = OrderCompensation(host, "incident")
    with pytest.raises(ValueError):
        adapter.lookup("'")
    for action, item in (("other", "1105"), ("reconcile_order", "21"), ("reconcile_order", "1;")):
        with pytest.raises(ValueError):
            adapter.execute(action, item, KEY)
    assert not host.calls
    host.dead = []
    with pytest.raises(ValueError):
        adapter.execute("reconcile_order", "1105", KEY)
    host.scope = ("p", "e", 3)
    with pytest.raises(ValueError):
        adapter.lookup(KEY)
    assert not host.writes


def test_missing_observation_is_unknown_and_never_reissued():
    host = Host()
    adapter = OrderCompensation(host, "incident")

    def lost(sql):
        result = Host._sql(host, sql)
        if host.writes:
            raise subprocess.TimeoutExpired("fixture", 1)
        return result

    host._sql = lost
    with pytest.raises(ConnectionError):
        adapter.execute("reconcile_order", "1105", KEY)
    assert adapter.lookup(KEY) is None
    with pytest.raises(ConnectionError):
        adapter.execute("reconcile_order", "1105", KEY)
    del host._sql
    assert adapter.lookup(KEY) == {"key": KEY, "applied": True}
    assert host.writes == 1
