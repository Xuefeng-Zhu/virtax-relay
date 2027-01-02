"""Fixed serial protocol for a disposable Northwind EFI guest. Run in the guest only."""

import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import tty
from pathlib import Path

ROOTS = {
    "boot": Path("/var/lib/relay-lab"),
    "postgres": Path("/srv/northwind/postgres"),
    "redis": Path("/srv/northwind/redis"),
}
SERVICES = ("web", "api", "worker", "cron", "pg", "redis", "observer")
APP = Path("/opt/northwind/app")
SYSTEMD = False
CONNECTION = None
PREFIX = b"relay-lab-v1 "
POST = """import json,sys,urllib.request
req = json.dumps({"id":int(sys.argv[1]),"shipping":"express"}).encode()
with urllib.request.urlopen("http://web:8080/orders", data=req, timeout=5) as response:
    print(response.read().decode())
"""


def check(ok):
    if not ok:
        raise ValueError("Northwind guest invariant")


def docker(*args):
    return run("docker", "--host", "unix:///var/run/docker.sock", *args)


def run(*args):
    return subprocess.run(
        args,
        env={"PATH": "/usr/bin:/usr/local/bin:/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10,
        check=True,
        text=True,
    ).stdout.strip()


def sql(query):
    if SYSTEMD:
        return run("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", "orders", "-d", "orders", "-c", query)
    return docker(
        "exec",
        "northwind-pg",
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "orders",
        "-d",
        "orders",
        "-c",
        query,
    )


def redis(*args):
    if SYSTEMD:
        return run("redis-cli", "--raw", *args)
    return docker("exec", "northwind-redis", "redis-cli", "--raw", *args)


def hardware(*, data_only=False):
    check(len({p.stat().st_dev for p in ROOTS.values()}) == 3)
    check(ROOTS["boot"].stat().st_dev == Path("/").stat().st_dev)
    check(len(Path("/proc/swaps").read_text().splitlines()) == 1)
    # The process and three disk markers can still be observed when e.g.
    # the web container is down. Do not infer application health from this.
    required = ("pg", "redis") if data_only else SERVICES
    keys = ["northwind-" + name for name in required]
    if SYSTEMD:
        check(run("systemctl", "is-active", *keys).splitlines() == ["active"] * len(keys))
        check(sql("SHOW data_directory") == str(ROOTS["postgres"] / "data"))
        check(redis("CONFIG", "GET", "dir").splitlines() == ["dir", str(ROOTS["redis"] / "data")])
        check(redis("CONFIG", "GET", "appendonly").splitlines() == ["appendonly", "yes"])
        return
    status = docker("inspect", "-f", "{{.State.Running}}", *keys)
    check(status.splitlines() == ["true"] * len(keys))
    for service, disk, dest in (
        ("pg", "postgres", "/var/lib/postgresql/data"),
        ("redis", "redis", "/data"),
    ):
        mounts = json.loads(docker("inspect", "-f", "{{json .Mounts}}", "northwind-" + service))
        check(
            any(
                m["Source"] == str(ROOTS[disk] / "data") and m["Destination"] == dest and m["RW"] is True
                for m in mounts
            )
        )


def persist(path, value, *, exclusive=False):
    with path.open("x" if exclusive else "w") as out:
        out.write(value)
        out.flush()
        os.fsync(out.fileno())
    folder = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def markers():
    return {name: (root / "relay-marker").read_text() for name, root in ROOTS.items()}


def prepare_base(values, *, query=None, cache=None):
    """Initialize a clean Docker guest without seeding any production fixture."""
    check(isinstance(values, dict) and values.keys() == ROOTS.keys())
    check(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in values.values()))
    check(len(set(values.values())) == len(ROOTS))
    paths = {role: root / "relay-marker" for role, root in ROOTS.items()}
    check(not any(os.path.lexists(p) for p in paths.values()))
    query = query or sql
    cache = cache or redis
    check(not query("SHOW synchronous_standby_names"))
    check(query("SELECT count(*) FROM pg_stat_replication") == "0")
    check(query("SELECT pg_is_in_recovery()") == "f")
    check(query("SELECT count(*) FROM orders") == "0")
    check(cache("PING") == "PONG")
    replication = set(cache("INFO", "replication").splitlines())
    check({"role:master", "connected_slaves:0"} <= replication)
    # Only the running cron's counter is allowed in the initial Redis database.
    check(cache("DBSIZE") == "1" and cache("GET", "ticks").isdigit())
    for role, path in paths.items():
        persist(path, values[role], exclusive=True)
    check(markers() == values)
    return {"ok": True}


def attest(memory, challenge, *, query=None):
    check(re.fullmatch("[0-9a-f]{64}", challenge))
    return {
        "memory": hashlib.sha256(memory + bytes.fromhex(challenge)).hexdigest(),
        "markers": markers(),
        "sync": bool((query or sql)("SHOW synchronous_standby_names")),
    }


def write_fixture(value):
    check(value in ("a", "b", "base"))
    sql("UPDATE relay_probe SET value='" + value + "' WHERE id=1")
    sql("UPDATE orders SET relay_tag='" + value + "' WHERE id=1105")
    check(redis("SET", "relay-probe", value) == "OK")
    persist(ROOTS["boot"] / "value", value)


def seed(order):
    reply = (
        run("python3", "-c", POST, str(order))
        if SYSTEMD
        else docker("exec", "northwind-observer", "python", "-c", POST, str(order))
    )
    created = json.loads(reply)
    check(created == {"id": order, "created": True})
    for _ in range(40):
        if sql("SELECT state FROM orders WHERE id=" + str(order)) == "incompatible":
            return
        time.sleep(0.2)
    raise TimeoutError


def sample(memory, challenge):
    check(re.fullmatch("[0-9a-f]{64}", challenge))
    value = (ROOTS["boot"] / "value").read_text()
    check(value == sql("SELECT value FROM relay_probe WHERE id=1") == redis("GET", "relay-probe"))
    check(value == sql("SELECT relay_tag FROM orders WHERE id=1105"))
    backlog = [json.loads(raw)["shipment_id"] for raw in redis("LRANGE", "dead", "0", "-1").splitlines()]
    states = sql("SELECT id,state FROM orders ORDER BY id").splitlines()
    check(all(state.endswith("|incompatible") for state in states))
    return {
        **attest(memory, challenge),
        "orders": [int(row.split("|")[0]) for row in states],
        "cache": redis("HGET", "status", "1105"),
        "backlog": backlog,
        "value": value,
    }


def diagnose(memory, challenge):
    """Observe the seeded Docker fixture, including its deliberately stale cache."""
    data = sample(memory, challenge)
    check(data["orders"] in ([1105], [1105, 1106]) and data["backlog"] == data["orders"])
    check(all(type(item) is int for item in data["backlog"]) and data["cache"] == "pending")
    check(data["value"] in ("base", "a", "b"))
    marks = data["markers"].values()
    check(len(set(marks)) == 3 and all(re.fullmatch("[a-f0-9]{64}", mark) for mark in marks))

    # The mounted cron.py contains the corrected producer. The original in
    # /opt/northwind is a different file and cannot identify the running fixture.
    sources = {"api": "api", "worker": "worker", "web": "web", "cron": "cron", "observer": "sink"}
    mounts = docker("inspect", "-f", "{{json .Mounts}}", *("northwind-" + n for n in sources))
    lines = mounts.splitlines()
    check(len(lines) == len(sources) and APP.resolve(strict=True) == APP)
    for line in lines:
        (app,) = [m for m in json.loads(line) if re.match(r"^/app(/|$)", m["Destination"])]
        check(app["Type"] == "bind" and app["Source"] == str(APP))
        check(app["Destination"] == "/app" and app["RW"] is False)
    revision = {}
    for name in sources.values():
        path = APP / (name + ".py")
        check(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 1 << 20)
        revision[name] = hashlib.sha256(path.read_bytes()).hexdigest()

    ttl = {}
    for key in ("status", "dead"):
        raw = redis("PTTL", key)
        check(re.fullmatch(r"-1|0|[1-9][0-9]{0,18}", raw) and int(raw) < 1 << 63)
        ttl[key] = int(raw)
    return dict(data, clock_ms=time.time_ns() // 1_000_000, ttl_ms=ttl, revision=revision)


def canary(label):
    """Only the fixed, disposable witness on the dedicated private overlay."""
    global CONNECTION
    check(label in ("source", "cold", "a", "b", "c"))
    peer = json.loads(Path("/opt/northwind/lan.json").read_text())["peer"]
    results = {}
    for name in ("connection", "schedule", "retry"):
        payload = (label + "-" + name + "\n").encode()
        sock = None
        try:
            if name == "connection" and CONNECTION is not None:
                sock = CONNECTION
            else:
                sock = socket.create_connection((peer, 8811), timeout=0.75)
                if name == "connection":
                    CONNECTION = sock
            sock.sendall(payload)
            results[name] = sock.recv(64) == payload
        except OSError:
            results[name] = False
        finally:
            if sock and sock is not CONNECTION:
                sock.close()
    return results


def handle(memory, action, arg):
    if action == "status" and not SYSTEMD:
        stage = Path("/run/northwind-stage")
        return {
            "stage": stage.read_text().strip() if stage.exists() else "waiting",
            "state": run(
                "systemctl", "show", "-p", "ActiveState", "--value", "northwind-containers.service"
            ),
            "daemon": run("systemctl", "show", "-p", "ActiveState", "--value", "docker.service"),
        }
    if action == "status" and SYSTEMD:
        return {
            name: run(
                "systemctl", "show", "-p", "ActiveState", "--value", "northwind-" + name + ".service"
            )
            for name in ("disks", *SERVICES)
        }
    if action == "attest":
        hardware(data_only=True)
        return attest(memory, arg)
    hardware()
    if not SYSTEMD and action == "prepare-base":
        return prepare_base(arg)
    if not SYSTEMD and action in ("case-build", "case-exercise"):
        from hub_virtax_case_guest import handle as exercise

        return exercise(action, arg, docker, sql, redis)
    if not SYSTEMD and action == "case-read":
        check((APP.parent / "hub_virtax_case_guest.py").is_file())
        check(sql("SELECT count(*) FROM orders") == "0")
        check(redis("EXISTS", "dead", "dispatch", "status") == "0")
        check((ROOTS["boot"] / "value").read_text() == "base")
        check(sql("SELECT value FROM relay_probe WHERE id=1") == redis("GET", "relay-probe") == "base")
        return dict(attest(memory, arg), orders=[], backlog=[], value="base")
    if not SYSTEMD and action in (
        "refund-seed",
        "refund-state",
        "refund-build",
        "refund-install",
        "refund-exercise",
    ):
        from hub_virtax_refund_guest import handle as refund

        return refund(action, arg, docker, sql, redis)
    if action == "probe" and not SYSTEMD:
        return canary(arg)
    if action in ("protect", "replication") and not SYSTEMD:
        stream = "SELECT count(*) FROM pg_stat_replication WHERE application_name='relaywal' AND state='streaming'"
        if action == "protect":
            check(sql(stream) == "1" and not sql("SHOW synchronous_standby_names"))
            sql("ALTER SYSTEM SET synchronous_standby_names='relaywal'")
            check(sql("SELECT pg_reload_conf()") == "t")
            for _ in range(50):
                if sql(stream + " AND sync_state='sync'") == "1":
                    break
                time.sleep(0.1)
            check(sql(stream + " AND sync_state='sync'") == "1")
        return {
            "sync": sql(stream + " AND sync_state='sync'") == "1",
            "through": sql(
                "SELECT flush_lsn FROM pg_stat_replication WHERE application_name='relaywal'"
            ),
            "policy": sql("SHOW synchronous_standby_names") == "relaywal",
        }
    if action == "health":
        return {
            "ok": True,
            "services": list(SERVICES),
            "orders": int(sql("SELECT count(*) FROM orders")),
        }
    if action == "read":
        return sample(memory, arg)
    if action == "diagnose" and not SYSTEMD:
        return diagnose(memory, arg)
    if action == "seed" or (not SYSTEMD and action == "case-seed"):
        if action == "case-seed":
            check(not arg and (APP.parent / "hub_virtax_case_guest.py").is_file())
        check(sql("SELECT count(*) FROM orders") == "0" and redis("DBSIZE") in ("0", "1"))
        check(not any((root / "relay-marker").exists() for root in ROOTS.values()))
        for root in ROOTS.values():
            persist(root / "relay-marker", secrets.token_hex(32))
        sql(
            "CREATE TABLE relay_probe (id int PRIMARY KEY,value text); INSERT INTO relay_probe VALUES (1,'')"
        )
        sql("ALTER TABLE orders ADD COLUMN relay_tag text NOT NULL DEFAULT 'base'")
        write_fixture("base")
        if action == "seed":
            seed(1105)
    elif action == "advance":
        seed(1106)
    elif action == "detach":
        check(sql("SELECT count(*) FROM orders WHERE id=1106") == "0")
        sql("ALTER SYSTEM SET synchronous_standby_names = ''")
        check(sql("SELECT pg_reload_conf()") == "t")
        for _ in range(40):
            if not sql("SHOW synchronous_standby_names"):
                return {"ok": True}
            time.sleep(0.1)
        raise TimeoutError
    elif action == "write" and arg in ("a", "b"):
        check(not sql("SHOW synchronous_standby_names"))
        write_fixture(arg)
    else:
        raise ValueError
    return {"ok": True}


def serve(serial, *, dispatch=None):
    # This value never goes into a file, a request, a message or an environment variable.
    memory = secrets.token_bytes(32)
    dispatch = dispatch or handle
    while line := serial.readline(1024):
        if not line.startswith(PREFIX):
            continue
        try:
            req = json.loads(line[len(PREFIX) :])
            nonce = req["nonce"]
            check(re.fullmatch("[0-9a-f]{32}", nonce))
        except (ValueError, KeyError, TypeError):
            continue
        try:
            evidence = dispatch(memory, req["action"], req["arg"])
        except Exception:
            # A known failure (even a final fsync) must not look like a lost reply.
            evidence = {"ok": False} if req.get("action") == "prepare-base" else None
        response = json.dumps({"nonce": nonce, "data": evidence}).encode()
        serial.write(PREFIX + response + b"\n")


if __name__ == "__main__":
    SYSTEMD = sys.argv[1:] == ["--northwind-efi-lab", "--systemd"]
    if not SYSTEMD and sys.argv[1:] != ["--northwind-efi-lab"]:
        raise SystemExit("Run only in a disposable Northwind lab image")
    with open("/dev/ttyS0", "r+b", buffering=0) as port:
        tty.setraw(port)
        serve(port)
