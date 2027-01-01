"""An in-memory logical point for the refund fixture, taken before any app starts."""

import hashlib
import secrets
import time

from scripts.hub_orders import require

KEY = "relay:refund:point"


def _redis(stack, *args, stdin=None):
    return stack.execute("redis", "redis-cli", "--raw", *args, stdin=stdin)


def _marker(lab, stack):
    require(set(stack.ids) == {"pg", "redis"}, "business processes already running")
    require(_redis(stack, "DBSIZE") == "1", "expected only the fixture marker")
    require(_redis(stack, "PTTL", KEY) == "-1", "marker is missing or expires")
    value = _redis(stack, "GET", KEY).encode()
    require(len(value) == 64 and _redis(stack, "STRLEN", KEY) == "64", "invalid marker")
    row = lab.sql(stack, b"SELECT marker FROM relay_refund_point;")
    require(row.encode() == value, "PostgreSQL and Redis disagree")
    return value


def _capture(lab, stack, marker):
    # No app, migrations or published ports. Fence new SQL sessions and Redis writes
    # for the dump, and fail if another SQL client was already connected.
    lab.sql(stack, b"ALTER DATABASE orders SET default_transaction_read_only = on;")
    try:
        start = time.monotonic()
        require(_redis(stack, "CLIENT", "PAUSE", "120000", "WRITE") == "OK", "pause failed")
        try:
            quiet = lab.sql(
                stack,
                b"""SELECT current_setting('transaction_read_only'), count(*) FROM pg_stat_activity
                WHERE datname=current_database() AND backend_type='client backend'
                AND pid<>pg_backend_pid();""",
            )
            require(quiet == "on|0", "source is not quiescent")
            value = _marker(lab, stack)
            # Stack.execute strips trailing whitespace. The sentinel preserves the exact SQL bytes.
            dump = stack.execute(
                "pg",
                "sh",
                "-ec",
                "pg_dump -U orders -d orders --format=plain --no-owner --no-privileges; printf .",
            )
            require(dump.startswith("--") and dump.endswith("."), "incomplete PostgreSQL dump")
            require(value == marker == _marker(lab, stack), "source marker changed")
            require(time.monotonic() - start < 120, "Redis write pause expired")
            return dump[:-1].encode(), value
        finally:
            require(_redis(stack, "CLIENT", "UNPAUSE") == "OK", "resume failed")
    finally:
        lab.sql(
            stack,
            b"SET default_transaction_read_only = off; ALTER DATABASE orders RESET default_transaction_read_only;",
        )


class Point:
    """One source, reused by every fresh reproduction, QA and preview stack."""

    def __init__(self):
        self._pg = self._value = None
        self._restored = 0

    def setup(self, lab, stack, schema):
        require(set(stack.ids) == {"pg", "redis"}, "setup must precede the app")
        require(_redis(stack, "DBSIZE") == "0", "expected fresh Redis")
        tables = lab.sql(stack, b"SELECT count(*) FROM pg_tables WHERE schemaname='public';")
        require(tables == "0", "expected fresh PostgreSQL")
        if self._pg is None:
            lab.sql(stack, schema)
            marker = secrets.token_hex(32)
            lab.sql(
                stack,
                b"CREATE TABLE relay_refund_point(marker text PRIMARY KEY);"
                + f"INSERT INTO relay_refund_point VALUES ('{marker}');".encode(),
            )
            require(_redis(stack, "-x", "SET", KEY, stdin=marker.encode()) == "OK", "seed failed")
            self._pg, self._value = _capture(lab, stack, marker.encode())
            return
        lab.sql(stack, self._pg)
        require(_redis(stack, "-x", "SET", KEY, stdin=self._value) == "OK", "restore failed")
        require(_marker(lab, stack) == self._value, "wrong source point")
        self._restored += 1

    def report(self):
        require(self._pg is not None, "no source point")
        return {
            "postgres_sha256": hashlib.sha256(self._pg).hexdigest(),
            "redis_sha256": hashlib.sha256(self._value).hexdigest(),
            "restored": self._restored,
        }
