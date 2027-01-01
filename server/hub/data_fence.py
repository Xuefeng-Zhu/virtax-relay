"""R01 destination fences for a bounded synthetic order stream.

Use dedicated writable destinations with operator-managed connections and no
eviction of fence keys. Only the operator may bootstrap or transition a fence.
Callers must bind the writer identity to a trusted lease. Direct SQL/Redis
writes bypass these adapters. Each destination transitions independently, so
keep ingress closed until all destinations agree on the new writer.
"""

import re
from contextlib import contextmanager

import psycopg
from psycopg.rows import tuple_row

from ..hub_recovery import RecoveryError, require

LIMIT = 256
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}")


def _name(value):
    require(isinstance(value, str) and NAME.fullmatch(value), "Invalid fence identity")
    return value


def _writer(generation, host):
    require(type(generation) is int and 0 < generation < 2**63, "Invalid generation")
    return f"{generation}|{_name(host)}"


def _order(number):
    require(type(number) is int and 0 < number < 2**31, "Invalid order")
    return number


def _text(value):
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="replace")
    require(isinstance(value, str), "Missing fence record")
    return value


def _parse(state):
    parts = _text(state).split("|")
    require(len(parts) in (2, 3) and re.fullmatch("[1-9][0-9]{0,18}", parts[0]), "Bad fence")
    generation, host = int(parts[0]), parts[1]
    _writer(generation, host)
    target = _name(parts[2]) if len(parts) == 3 else None
    require(host != target, "Bad fence target")
    return generation, host, target


class _Fence:
    def __init__(self, client, scope):
        require(isinstance(scope, tuple) and len(scope) == 2, "Invalid environment scope")
        self.scope = scope
        self.client = client
        self.key = "|".join(map(_name, scope))
        if self.channel in ("route", "external"):
            self.key += "|" + self.channel

    def seed(self, generation, host):
        self._change(None, _writer(generation, host))

    def halt(self, generation, host, target):
        require(host != target, "Separate target required")
        active = _writer(generation, host)
        self._change(active, active + "|" + _name(target))

    def promote(self, generation, host, target):
        require(host != target, "Separate target required")
        held = _writer(generation, host) + "|" + _name(target)
        self._change(held, _writer(generation + 1, target))

    def _state(self):
        pair = self._read()
        require(isinstance(pair, (tuple, list)) and len(pair) == 2, "Missing fence")
        state, previous = map(_text, pair)
        generation, host, target = _parse(state)
        if target:
            require(previous == _writer(generation, host), "Invalid halt")
            return None, (generation, host, target)
        # Keep the predecessor receipt for read-only recovery after a lost promotion reply.
        if previous:
            old, source, dest = _parse(previous)
            require(dest == host and old + 1 == generation, "Invalid promotion")
            return (generation, host), (old, source, dest)
        return (generation, host), None

    def writer(self):
        return self._state()[0]

    def witness(self):
        _, blocked = self._state()
        if blocked:
            generation, host, target = blocked
            return dict(
                channel=self.channel, generation=generation, old_host=host, target=target, blocked=True
            )


class PostgresFence(_Fence):
    """connect() supplies a fresh psycopg connection in a private trial schema."""

    channel = "storage"

    @contextmanager
    def _transaction(self):
        try:
            with self.client() as db, db.transaction(), db.cursor(row_factory=tuple_row) as cur:
                yield cur
        except psycopg.Error:
            raise RecoveryError("Storage fence unavailable") from None

    def _change(self, expected, updated):
        with self._transaction() as cur:
            if expected is None:
                cur.execute("""CREATE TABLE IF NOT EXISTS relay_trial_fence (
                    scope text PRIMARY KEY, state text NOT NULL, previous text NOT NULL)""")
                cur.execute("""CREATE TABLE IF NOT EXISTS relay_trial_order (
                    scope text REFERENCES relay_trial_fence, id integer, generation bigint NOT NULL,
                    host text NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,
                    format integer NOT NULL DEFAULT 1, state text NOT NULL DEFAULT 'ready',
                    xid text NOT NULL DEFAULT pg_current_xact_id()::text, PRIMARY KEY(scope,id))""")
                cur.execute(
                    "INSERT INTO relay_trial_fence VALUES (%s,%s,'') ON CONFLICT DO NOTHING",
                    (self.key, updated),
                )
            row = cur.execute(
                "SELECT state,previous FROM relay_trial_fence WHERE scope=%s FOR UPDATE", (self.key,)
            ).fetchone()
            if row == (updated, expected or ""):
                return
            require(row and row[0] == expected, "Conflicting storage fence")
            cur.execute(
                "UPDATE relay_trial_fence SET state=%s,previous=%s WHERE scope=%s",
                (updated, expected, self.key),
            )

    def _read(self):
        with self._transaction() as cur:
            return cur.execute(
                "SELECT state,previous FROM relay_trial_fence WHERE scope=%s", (self.key,)
            ).fetchone()

    @contextmanager
    def admitted(self, generation, host):
        """Hold ingress open for one bounded operation. Halting drains admitted calls."""
        require(self.channel == "route", "Admission requires the routing fence")
        active = _writer(generation, host)
        with self._transaction() as cur:
            row = cur.execute(
                "SELECT state FROM relay_trial_fence WHERE scope=%s FOR SHARE", (self.key,)
            ).fetchone()
            yield row == (active,)

    def write(self, generation, host, order_id):
        active = _writer(generation, host)
        _order(order_id)
        with self._transaction() as cur:
            row = cur.execute(
                "SELECT state FROM relay_trial_fence WHERE scope=%s FOR UPDATE", (self.key,)
            ).fetchone()
            if row != (active,):
                return False
            existing = cur.execute(
                "SELECT generation,host FROM relay_trial_order WHERE scope=%s AND id=%s",
                (self.key, order_id),
            ).fetchone()
            if existing:
                return existing == (generation, host)
            cur.execute(
                """INSERT INTO relay_trial_order(scope,id,generation,host)
                   SELECT %s,%s,%s,%s WHERE (SELECT count(*) FROM relay_trial_order WHERE scope=%s)<%s""",
                (self.key, order_id, generation, host, self.key, LIMIT),
            )
            return cur.rowcount == 1

    def orders(self):
        with self._transaction() as cur:
            return cur.execute(
                "SELECT id,generation,host FROM relay_trial_order WHERE scope=%s ORDER BY seq",
                (self.key,),
            ).fetchall()


_CHANGE = """
local current = redis.call('HGET', KEYS[1], 'state')
if current == ARGV[2] then
    return redis.call('HGET', KEYS[1], 'previous') == ARGV[1] and 1 or 0
end
if not current then
    if ARGV[1] ~= '' or redis.call('EXISTS', KEYS[1], KEYS[2]) ~= 0 then return 0 end
elseif current ~= ARGV[1] or ARGV[1] == '' then return 0 end
redis.call('HSET', KEYS[1], 'state', ARGV[2], 'previous', ARGV[1])
return 1
"""

_ENQUEUE = """
if redis.call('HGET', KEYS[1], 'state') ~= ARGV[1] then return 0 end
local prefix = ARGV[2] .. '|'
local entry = prefix .. ARGV[1]
local items = redis.call('LRANGE', KEYS[2], 0, ARGV[3])
for _, item in ipairs(items) do
    if item == entry then return 1 end
    if string.sub(item, 1, #prefix) == prefix then return 0 end
end
if #items >= tonumber(ARGV[3]) then return 0 end
redis.call('RPUSH', KEYS[2], entry)
return 1
"""


class RedisFence(_Fence):
    """command(*strings) executes one Redis command against the writable primary."""

    channel = "queue"

    def _eval(self, script, *args):
        prefix = "relay:r01:{" + self.key + "}:"
        return self.client("EVAL", script, "2", prefix + "writer", prefix + "queue", *args)

    def _change(self, expected, updated):
        result = self._eval(_CHANGE, expected or "", updated)
        require(type(result) is int and result == 1, "Conflicting queue fence")

    def _read(self):
        return self._eval("return redis.call('HMGET', KEYS[1], 'state', 'previous')")

    def write(self, generation, host, order_id):
        result = self._eval(_ENQUEUE, _writer(generation, host), str(_order(order_id)), str(LIMIT))
        require(type(result) is int and result in (0, 1), "Unconfirmed queue mutation")
        return bool(result)

    def orders(self):
        rows = self._eval("return redis.call('LRANGE', KEYS[2], 0, ARGV[1])", str(LIMIT))
        require(isinstance(rows, list) and len(rows) <= LIMIT, "Invalid queue")
        orders = []
        for row in rows:
            parts = _text(row).split("|")
            require(
                len(parts) == 3 and all(re.fullmatch("[1-9][0-9]{0,18}", s) for s in parts[:2]),
                "Invalid queue record",
            )
            number, generation, host = int(parts[0]), int(parts[1]), parts[2]
            require(
                f"{_order(number)}|{_writer(generation, host)}" == _text(row), "Invalid queue identity"
            )
            orders.append((number, generation, host))
        return orders
