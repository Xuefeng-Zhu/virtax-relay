"""P03. Standard Redis clients, cache reconstruction and an asynchronous replica gap."""

import json

from scripts.hub_orders import CONTROL, ORDERS, REDIS, write
from scripts.hub_protection import wait
from server.hub_protection import redis_gap, require


class Redis:
    def __init__(self, lab):
        self.lab = lab
        for name in ("redclient", "cache", "master", "replica", "carrier"):
            lab.start(name, REDIS)

    def boot(self, name, follow=False):
        persistent = name in ("master", "replica")
        directory = f"{self.lab.data}/{name}-data"
        bind = self.lab.bind(name)
        listen = "" if bind == "*" else f"--bind {bind} "
        self.lab.execute(name, "mkdir", "-p", directory, user="redis")
        self.lab.execute(
            name,
            "sh",
            "-ec",
            """printf 'requirepass %s\\nmasterauth %s\\n' "$REDISCLI_AUTH" "$REDISCLI_AUTH" | """
            f"redis-server - --dir {directory} --daemonize yes --logfile {directory}/redis.log "
            f"--pidfile {directory}/redis.pid {listen}--port {self.lab.redis_port(name)} "
            "--repl-ping-replica-period 1 --repl-timeout 5 --repl-diskless-sync-delay 0 --save ''"
            + (" --appendonly yes --appendfsync always" if persistent else " --appendonly no")
            + (
                f" --replicaof {self.lab.host('master')} {self.lab.redis_port('master')}"
                if follow
                else ""
            ),
            user="redis",
        )
        wait(lambda: self.call(name, "PING") == "PONG", "Redis startup")

    def call(self, name, *args, local=False, raw=False):
        address = self.lab.bind(name) if local else self.lab.host(name)
        value = self.lab.execute(
            name if local else "redclient",
            "redis-cli",
            "-e",
            "--raw" if raw else "--json",
            "-h",
            "127.0.0.1" if address == "*" else address,
            "-p",
            str(self.lab.redis_port(name)),
            *args,
        )
        return value if raw else json.loads(value)

    def info(self, name, section="replication", local=False):
        lines = self.call(name, "INFO", section, local=local, raw=True).splitlines()
        return dict(line.split(":", 1) for line in lines if ":" in line)

    def progress(self, name, local=False):
        info = self.info(name, local=local)
        key = "master_repl_offset" if info["role"] == "master" else "slave_repl_offset"
        return {"id": info["master_replid"], "offset": int(info[key])}

    def snapshot(self, name):
        status = self.call(name, "HGETALL", "status")
        keys = {f"status:{k}": v for k, v in status.items()}
        for key in ("session:stable", "session:recent", "session:unknown"):
            if (value := self.call(name, "GET", key)) is not None:
                keys[key] = value
        return {"keys": keys, "queue": self.call(name, "LRANGE", "dispatch", "0", "-1")}


def rebuild(redis):
    rows = {str(order["id"]): "shipped" for order in [*ORDERS, CONTROL]}
    path = redis.lab.output / "cache-origin.json"
    write(path, rows)
    redis.boot("cache")
    for attempt in range(2):
        if attempt:
            redis.lab.crash("cache")
            redis.lab.restart("cache")
            redis.boot("cache")
        require(redis.call("cache", "DBSIZE") == 0, "Cache did not start empty")
        args = [v for item in json.loads(path.read_text()).items() for v in item]
        require(redis.call("cache", "HSET", "status", *args) == len(rows), "Incomplete cache rebuild")
        require(redis.call("cache", "HGETALL", "status") == rows, "Cache differs from origin")
    return {"mode": "cache", "empty_after_crash": True, "rebuilt": len(rows)}


def persistent(redis):
    lab = redis.lab
    redis.boot("master")
    redis.boot("carrier")
    redis.boot("replica", follow=True)
    wait(lambda: redis.info("replica")["master_link_status"] == "up", "replication link")
    policies = {}
    for name in ("master", "replica"):
        policies[name] = redis.call(name, "CONFIG", "GET", "appendonly", "appendfsync")
        require(policies[name] == {"appendonly": "yes", "appendfsync": "always"}, "AOF policy")
    call = redis.call
    require(call("master", "HSET", "status", "1105", "queued") == 1, "seed key")
    require(call("master", "SET", "session:stable", "customer-a") == "OK", "seed session")
    require(call("master", "RPUSH", "dispatch", "1105") == 1, "seed queue")
    stable = redis.progress("master")
    wait(lambda: redis.progress("replica")["offset"] >= stable["offset"], "replicated prefix")
    require(redis.snapshot("replica") == redis.snapshot("master"), "Prefix mismatch")
    lab.disconnect(redis)
    wait(lambda: redis.info("master")["connected_slaves"] == "0", "replica disconnect")
    peer = redis.progress("replica", local=True)
    first = call("master", "LPOP", "dispatch")
    require(first == "1105", "unexpected first job")
    require(call("carrier", "SET", "shipped:" + first, "done", "NX") == "OK", "carrier")
    lab.journal("carrier.jsonl", [{"order": first, "effect": True}])
    require(call("master", "HSET", "status", first, "shipped") == 0, "status update")
    require(call("master", "SET", "session:recent", "customer-b") == "OK", "new session")
    require(call("master", "RPUSH", "dispatch", "1106") == 1, "new queue item")
    before = redis.snapshot("master")
    source = redis.progress("master")
    lab.journal("redis-observer.jsonl", [{"source": source, "replica": peer, "confirmed": before}])
    # Intentionally do not observe the reply. Absence on the survivor says nothing about an ACK.
    lab.execute(
        "redclient",
        "redis-cli",
        "-h",
        lab.host("master"),
        "-p",
        str(lab.redis_port("master")),
        "SET",
        "session:unknown",
        "pending",
        background=True,
    )
    crash = lab.crash("master")
    require(call("replica", "REPLICAOF", "NO", "ONE", local=True) == "OK", "promotion")
    lab.reconnect()
    after = redis.snapshot("replica")
    lab.journal("redis-observer.jsonl", [{"recovered": after}])
    report = redis_gap(
        source,
        peer,
        before=before,
        after=after,
        consumed=[first],
        uncertain=["session:unknown"],
    )
    require(report["observed_gap_bytes"] > 0, "Missing replication gap")
    require(report["missing_keys"] == ["session:recent"], "New session mismatch")
    require(report["stale_keys"] == ["status:1105"], "Order state mismatch")
    require(report["missing_queue_items"] == ["1106"], "Queue loss mismatch")
    require(report["redeliverable"] == [first], "Duplicate risk missing")
    # Crash the promoted process separately to verify the retained prefix really loads from disk.
    lab.crash("replica")
    lab.restart("replica")
    redis.boot("replica")
    require(redis.snapshot("replica") == after, "AOF replay differs")
    retry = call("replica", "LPOP", "dispatch")
    require(
        retry == first and call("carrier", "SET", "shipped:" + retry, "done", "NX") is None, "Duplicate"
    )
    receipts = lab.journal("carrier.jsonl", [{"order": retry, "effect": False}])
    return report | {
        "source_crash": crash,
        "policies": policies,
        "aof_reloaded": True,
        "attempts": len(receipts),
        "carrier_effects": sum(r["effect"] for r in receipts),
        "client": lab.execute("redclient", "redis-cli", "--version"),
    }


def redis(lab, result):
    client = Redis(lab)
    result["P03"] = {"cache": rebuild(client), "persistent": persistent(client)}
