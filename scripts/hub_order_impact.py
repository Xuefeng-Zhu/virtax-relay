"""Read Northwind order evidence and apply owner-approved requeues in a disposable host."""

import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict

from server.hub.identity import digest

ACTION = "reconcile_order"
UNCERTAIN = (subprocess.SubprocessError, OSError)


def _check(value):
    if not value:
        raise ValueError("Unconfirmed Northwind order evidence or scope")


def _order(item):
    # The API accepts positive integers below one million. Keep a single textual ID per order.
    _check(isinstance(item, str) and re.fullmatch("[1-9][0-9]{0,5}", item))
    return int(item)


def _redis(host, *args):
    result = json.loads(host._exec("redis", "redis-cli", "--json", *args))
    _check(isinstance(result, list))
    return result


def _attempts(host):
    """The synthetic carrier logs requests before replying, including failed attempts."""
    attempts = defaultdict(list)
    log = host._exec("observer", "cat", "/tmp/receipts.jsonl")
    _check(log)
    for raw in log.splitlines():
        row = json.loads(raw)
        _check(isinstance(row, dict) and type(row.get("id")) is int)
        item = str(row["id"])
        key = f"ship-{item}"
        payload = json.dumps({"id": _order(item), "key": key}, sort_keys=True).encode()
        _check(
            row.get("key") == key
            and row.get("sha256") == hashlib.sha256(payload).hexdigest()
            and type(row.get("code")) is int
            and row["code"] in (503, 200)
        )
        attempts[item].append(row["code"])
    return attempts


class OrderImpact:
    """Correlate terminal PG states with Redis and the disposable carrier log."""

    def __init__(self, host):
        self.host = host
        self.scope = host.scope

    def __call__(self, request):
        _check(
            isinstance(request, dict)
            and request.get("kind") == "missing_order"
            and type(request.get("generation")) is int
            and self.scope
            == self.host.scope
            == (request.get("project_id"), request.get("environment_id"), request["generation"])
        )
        ids = request.get("objects")
        _check(isinstance(ids, list) and ids)
        numbers = [_order(item) for item in ids]
        _check(len(set(numbers)) == len(ids))
        fingerprint = digest(request)
        query = (
            "SELECT id,format,state FROM public.orders WHERE id IN ("
            + ",".join(map(str, numbers))
            + ") ORDER BY id"
        )
        rows = self.host._sql(query)
        states = {}
        for line in rows.splitlines():
            item, fmt, state = line.split("|")
            _check(item not in states)
            states[item] = (fmt, state)
        _check(set(states) == set(ids))
        values = _redis(self.host, "HMGET", "status", *ids)
        dead = Counter()
        for raw in _redis(self.host, "LRANGE", "dead", "0", "-1"):
            _check(isinstance(raw, str))
            job = json.loads(raw)
            _check(isinstance(job, dict) and type(job.get("format")) is int)
            field = {1: "order_id", 2: "shipment_id"}.get(job["format"])
            _check(field and set(job) == {"format", field} and type(job[field]) is int)
            item = str(job[field])
            if item in states:
                _check(job["format"] == 2)
                dead[item] += 1
        attempts = _attempts(self.host)
        items = []
        for item, cached in zip(ids, values, strict=True):
            fmt, state = states[item]
            if state == "shipped" and cached == "shipped" and fmt in ("1", "2"):
                _check(attempts[item] == [503, 200])
                continue
            _check((fmt, state, cached, dead[item]) == ("2", "incompatible", "pending", 1))
            _check(not attempts[item])
            items.append(item)
        _check(self.host._sql(query) == rows and self.scope == self.host.scope)
        return dict(request_digest=fingerprint, action=ACTION, items=sorted(items), complete=True)


class OrderCompensation:
    """Use only as the effect adapter behind operations.Compensation's approval check."""

    def __init__(self, host, incident_id):
        _check(isinstance(incident_id, str) and incident_id)
        self.host = host
        self.scope = host.scope
        self.incident_id = incident_id

    def _key(self, item):
        return digest([self.scope[0], self.incident_id, ACTION, item])

    def _receipt(self, key):
        _check(
            self.host.scope == self.scope and isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key)
        )
        exists = self.host._sql("SELECT to_regclass('public.compensation_ledger') IS NOT NULL")
        if exists == "f":
            return None
        _check(exists == "t")
        row = self.host._sql(f"SELECT order_id FROM public.compensation_ledger WHERE key='{key}'")
        if not row:
            return None
        _order(row)
        _check(self._key(row) == key)
        return {"key": key, "applied": True}

    def lookup(self, key):
        try:
            return self._receipt(key)
        except UNCERTAIN:
            return None

    def execute(self, action, item, key):
        number = _order(item)
        _check(action == ACTION and self._key(item) == key)
        try:
            if receipt := self._receipt(key):
                return receipt
            pid, eid, generation = self.scope
            observed = OrderImpact(self.host)(
                dict(
                    project_id=pid,
                    environment_id=eid,
                    generation=generation,
                    kind="missing_order",
                    objects=[item],
                )
            )
            _check(observed["items"] == [item] and self.host.scope == self.scope)
            # The update locks and rechecks this order. Any ledger conflict rolls back the
            # update. Cron sees a ready v1 order only after the receipt commits with it.
            changed = self.host._sql(f"""
                BEGIN;
                CREATE TABLE IF NOT EXISTS public.compensation_ledger (
                    key text PRIMARY KEY, order_id integer NOT NULL UNIQUE
                );
                WITH moved AS (
                    UPDATE public.orders SET format=1,state='ready'
                    WHERE id={number} AND format=2 AND state='incompatible' RETURNING id
                )
                INSERT INTO public.compensation_ledger(key,order_id)
                SELECT '{key}',id FROM moved RETURNING order_id;
                COMMIT;
            """)
            if changed == item:
                return {"key": key, "applied": True}
            return self._receipt(key)
        except UNCERTAIN:
            raise ConnectionError("Confirm Northwind requeue by receipt") from None
