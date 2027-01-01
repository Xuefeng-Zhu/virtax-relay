"""Local synthetic order recovery drill: repair the API, then compensate missed orders."""

import argparse
import ast
import contextlib
import difflib
import hashlib
import io
import json
import os
import secrets
import socketserver
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from scripts.hub_orders import CONTROL, ORDERS, PG, PROJECT, ROOT, Stack, build, require, run, write

PSQL = ("psql", "-U", "orders", "-XqAt", "-v", "ON_ERROR_STOP=1")
REDIS_STATE = {"shipped": "shipped", "incompatible": "pending"}


def repair(source):
    """Replace the single version-42 express format conditional with 1."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.IfExp) and isinstance(node.test, ast.BoolOp)):
            continue
        test = node.test
        constants = {n.value for n in ast.walk(test) if isinstance(n, ast.Constant)}
        equality = all(
            isinstance(v, ast.Compare) and [type(o) for o in v.ops] == [ast.Eq] for v in test.values
        )
        results = [getattr(n, "value", None) for n in (node.body, node.orelse)]
        if isinstance(test.op, ast.And) and equality and {42, "express"} <= constants:
            if results == [2, 1]:
                found.append(node)
    require(len(found) == 1, "expected exactly one broken conditional")
    node, data = found[0], source.encode()
    lines = data.splitlines(keepends=True)
    start = sum(map(len, lines[: node.lineno - 1])) + node.col_offset
    end = sum(map(len, lines[: node.end_lineno - 1])) + node.end_col_offset
    return (data[:start] + b"1" + data[end:]).decode()


def check_receipts(receipts, ids, new=(), after_ns=0):
    require({r["id"] for r in receipts} == set(ids), "missing or unexpected receipt IDs")
    for item in ids:
        rows = sorted((r for r in receipts if r["id"] == item), key=lambda r: r["at_ns"])
        require([r["code"] for r in rows] == [503, 200], f"duplicate or missing receipt: {item}")
        require(all(r["key"] == f"ship-{item}" for r in rows), f"wrong key: {item}")
        require(rows[0]["sha256"] == rows[1]["sha256"], f"stale retry payload: {item}")
        require(item not in new or rows[0]["at_ns"] > after_ns, f"stale receipt: {item}")


def check_snapshot(snapshot, expected):
    observed = snapshot["observed"]
    require(observed["version"] == 42, "observer version changed")
    require(sorted(observed["orders"]) == [list(x) for x in sorted(expected.items())], "bad orders")
    for item, state in expected.items():
        require(f"<td>{item}</td><td>{state}</td>" in snapshot["html"], f"HTML mismatch: {item}")


def probe(stack, orders, existing=()):
    result = stack.probe(orders)
    require(len(result["submissions"]) == len(orders), "submission count")
    seen = set(existing)
    for order, reply in zip(orders, result["submissions"]):
        require(reply["id"] == order["id"] and reply["code"] == 200, "submission failed")
        require(reply["created"] == (order["id"] not in seen), "idempotency failed")
        seen.add(order["id"])
    return result["final"]


def psql(stack, sql, *extra):
    return stack.execute("pg", *PSQL, *extra, stdin=sql.encode())


def redis(stack, *cmd):
    return json.loads(stack.execute("redis", "redis-cli", "--json", *cmd))


def settle(stack, expected, timeout=90):
    deadline = time.monotonic() + timeout
    while True:
        try:
            rows = psql(stack, "SELECT id,state FROM orders ORDER BY id;").splitlines()
            require(rows == [f"{i}|{s}" for i, s in sorted(expected.items())], "PG mismatch")
            for item, state in expected.items():
                actual = redis(stack, "HGET", "status", str(item))
                require(actual == REDIS_STATE[state], f"Redis mismatch: {item}")
            return
        except ValueError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def dead_letters(stack, missed):
    rows = redis(stack, "LRANGE", "dead", "0", "-1")
    jobs = [json.loads(row) for row in rows]
    require(sorted(int(j["shipment_id"]) for j in jobs) == missed, "dead letter IDs")
    require(all(j["format"] == 2 for j in jobs), "dead letter format")
    return rows


def check_internal(stack):
    for cid in stack.ids.values():
        template = "{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}"
        names = run("docker", "inspect", "--format", template, cid).split()
        require(bool(names), "container has no network")
        for name in names:
            flag = run("docker", "network", "inspect", "--format", "{{.Internal}}", name)
            require(flag == "true", "network is not internal")


def source_sha(stack):
    code = "import hashlib;print(hashlib.sha256(open('/app/api.py','rb').read()).hexdigest())"
    return stack.execute("api", "python", "-c", code)


def image_id(tag):
    return run("docker", "image", "inspect", "--format", "{{.Id}}", tag)


def load_api(build_dir, tag):
    from server.hub_build_local import blob, verify_image

    summary = json.loads((build_dir / "summary.json").read_text())
    descriptor = json.loads((build_dir / f"{summary['builds']['api']}.json").read_text())["image"]
    layout = build_dir / "oci"
    verify_image(layout, descriptor)
    manifest = json.loads(blob(layout, descriptor))
    names = ("org.opencontainers.image.ref.name", "io.containerd.image.name")
    annotations = {**descriptor.get("annotations", {}), **{name: tag for name in names}}
    index = {"schemaVersion": 2, "manifests": [{**descriptor, "annotations": annotations}]}
    files = {
        "oci-layout": json.dumps({"imageLayoutVersion": "1.0.0"}).encode(),
        "index.json": json.dumps(index).encode(),
    }
    for item in [descriptor, manifest["config"], *manifest["layers"]]:
        files["blobs/" + item["digest"].replace(":", "/")] = blob(layout, item)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    run("docker", "image", "load", "--quiet", stdin=archive.getvalue(), timeout=180)


class SwapStack(Stack):
    def start(self, service, image, *cmd, env=None, flags=()):
        if service == "api":
            self.api_args = (cmd, dict(env or {}), flags)
        return super().start(service, image, *cmd, env=env or {}, flags=flags)

    def swap_api(self, image):
        cmd, env, flags = self.api_args
        run("docker", "stop", self.ids["worker"])
        run("docker", "rm", "-f", self.ids["api"])
        self.start("api", image, *cmd, env=env, flags=flags)
        code = "import urllib.request;urllib.request.urlopen('http://api:8000/orders',timeout=3)"
        self.wait("api", "python", "-c", code)
        run("docker", "start", self.ids["worker"])


@contextlib.contextmanager
def proxy(cid):
    """Expose ledger PG on a private Unix socket without publishing a port."""

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            command = ["docker", "exec", "-i", cid, "nc", "127.0.0.1", "5432"]
            subprocess.run(command, stdin=self.request, stdout=self.request, timeout=120)

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = str(Path(directory) / ".s.PGSQL.5432")
        with socketserver.ThreadingUnixStreamServer(path, Handler) as server:
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                yield directory
            finally:
                server.shutdown()


class Adapter:
    def __init__(self, stack, pid, iid, ids, digest):
        self.stack, self.pid, self.iid, self.digest = stack, pid, iid, digest
        self.allowed = frozenset(ids)
        self.calls = []
        self.lost = False
        self.hidden = False
        psql(stack, "CREATE TABLE compensation_ledger(key text PRIMARY KEY,order_id int UNIQUE);")

    def applied(self, key):
        sql = "SELECT count(*) FROM compensation_ledger WHERE key=:'key';"
        return psql(self.stack, sql, "-v", f"key={key}") == "1"

    def lookup(self, key):
        if self.hidden or not self.applied(key):
            return None
        return {"key": key, "applied": True}

    def execute(self, action, item, key):
        require(action == "reconcile_order" and item in self.allowed, "not approved")
        require(key == self.digest([self.pid, self.iid, action, item]), "bad operation key")
        self.calls.append(item)
        sql = f"""
WITH item AS (
  SELECT id FROM orders WHERE id={int(item)} AND format=2 AND state='incompatible' FOR UPDATE
), added AS (
  INSERT INTO compensation_ledger(key,order_id) SELECT :'key',id FROM item
  ON CONFLICT (key) DO NOTHING RETURNING order_id
), moved AS (
  UPDATE orders SET format=1,state='ready' WHERE id IN (SELECT order_id FROM added) RETURNING id
) SELECT count(*) FROM moved;
"""
        changed = psql(self.stack, sql, "-v", f"key={key}")
        require(changed == "1" or self.applied(key), "requeue failed")
        if changed == "1" and not self.lost:
            self.lost = self.hidden = True
            raise TimeoutError("simulated lost reply")
        return {"key": key, "applied": True}


def compensate(dsn, stack, missed):
    from server.db import DB
    from server.hub import catalog, identity, lifecycle, models, operations, store, worker, workflow

    database = DB(dsn)
    store.migrate(database)
    ids = [str(item) for item in missed]
    with database.connect() as db, db.transaction():
        actor_id, workspace_id, token = identity.issue(db, "synthetic-owner")
        actor = identity.authenticate(db, "Bearer " + token)
        project = models.Project(workspace_id=workspace_id, name="Lab")
        pid = catalog.create_project(db, actor, project)["id"]
        access = identity.grant(db, actor_id, pid)
        source = {"type": "github", "repo": "synthetic/orders"}
        service = models.Service(name="api", kind="app", source=source)
        sid = catalog.create_service(db, access, service)["id"]
        eid = catalog.environment(db, pid)["id"]
        lifecycle.enable(db, access, "compensation", True, "synthetic-lab")
        incidents = [
            operations.observe(
                db,
                pid,
                dict(
                    project_id=pid,
                    environment_id=eid,
                    service_id=sid,
                    deployment_id="v42",
                    kind="missing_order",
                    id="e" + item,
                    object_id=item,
                    at=500,
                ),
            )
            for item in ids
        ]
        require(len(set(incidents)) == 1, "expected one incident")
        iid = incidents[0]

    def scope(items):
        with database.connect() as db, db.transaction():
            version = operations.scope_compensation(db, pid, iid, "reconcile_order", items)
            return version, catalog.reviews(db, actor_id)[0]["id"]

    def approve(version, review, key):
        action = models.Action(action="approve_compensation", version=version, review_id=review)
        with database.connect() as db, db.transaction():
            workflow.act(db, access, "incidents", iid, action, key)

    old_version, old_review = scope(ids[:1])
    version, review = scope(ids)
    require(version != old_version and review != old_review, "review was not invalidated")
    adapter = Adapter(stack, pid, iid, ids, identity.digest)
    runner = worker.Worker(database, "lab", {"compensate": operations.Compensation(database, adapter)})
    for bad_version, bad_review, key in (
        (old_version, review, "old-version"),
        (version, old_review, "stale-review"),
    ):
        try:
            approve(bad_version, bad_review, key)
        except identity.Problem:
            pass
        else:
            require(False, f"accepted {key}")
    require(runner.tick() is None and not adapter.calls, "dispatched before approval")
    approve(version, review, "simulated-owner-approval")
    held = runner.tick()
    require(held["status"] == "held" and len(adapter.calls) == 1, "expected held operation")
    require(runner.reconcile(pid, held["id"]) is None, "hidden result reconciled")
    adapter.hidden = False
    require(bool(runner.reconcile(pid, held["id"])), "reconciliation failed")
    require(runner.tick()["status"] == "completed", "compensation incomplete")
    require(runner.tick() is None, "unexpected remaining work")
    require(sorted(adapter.calls) == sorted(ids), "each order must execute once")
    first = adapter.calls[0]
    key = identity.digest([pid, iid, "reconcile_order", first])
    adapter.execute("reconcile_order", first, key)
    return {
        "held_then_completed": True,
        "rejected": ["old-version", "stale-review"],
        "approval": "simulated test owner; no human approval",
        "replay_checked": first,
    }


def drill(build_dir):
    require(not os.environ.get("DOCKER_HOST"), "DOCKER_HOST must be unset")
    host = run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(host.startswith("unix://"), "local unix Docker context required")
    name = f"hub-repair-{secrets.token_hex(5)}"
    output = ROOT / "output" / name
    output.mkdir(parents=True)
    original = (PROJECT / "api/api.py").read_bytes()
    missed = [order["id"] for order in ORDERS]
    control = CONTROL["id"]
    new = [{**ORDERS[0], "id": 1122}, {**CONTROL, "id": 1123}]
    tags = []

    with contextlib.ExitStack() as cleanup:

        def remove_tags():
            for tag in reversed(tags):
                run("docker", "image", "rm", tag)

        cleanup.callback(remove_tags)
        api_tag = f"localhost/{name}:api"
        load_api(build_dir, api_tag)
        tags.append(api_tag)
        images = {"api": image_id(api_tag)}
        for service in ("worker", "observer", "web"):
            tag = f"localhost/{name}:{service}"
            context = None if service == "worker" else PROJECT / service
            images[service] = build(tag, service, context)
            tags.append(tag)
        arch = run("docker", "version", "--format", "{{.Server.Arch}}")
        pins = json.loads((PROJECT / "worker/v17.json").read_text())[arch]
        require(images["worker"] in pins.values(), "worker is not pinned v17")

        def stack(suffix, stack_images, kind=Stack):
            (output / suffix).mkdir()
            result = kind(f"{name}-{suffix}", stack_images, output / suffix)
            cleanup.callback(result.close)
            return result

        fault = stack("fault", images, SwapStack)
        exercised = fault.exercise(42)
        require(sorted(exercised["stores"]["rejected"]) == missed, "fault not reproduced")
        before_states = {**dict.fromkeys(missed, "incompatible"), control: "shipped"}
        settle(fault, before_states)
        before = probe(fault, ORDERS, missed)
        check_snapshot(before, before_states)
        check_receipts(before["receipts"], [control])
        dead = dead_letters(fault, missed)
        digest = hashlib.sha256(original).hexdigest()
        require(source_sha(fault) == digest, "running API differs from sample")

        fixed = repair(original.decode())
        fixed_tag = f"localhost/{name}:api-fixed"
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "api.py").write_bytes(fixed.encode())
            dockerfile = f"FROM {api_tag}\nCOPY api.py /app/api.py\n"
            Path(directory, "Dockerfile").write_text(dockerfile)
            run(
                "docker",
                "buildx",
                "build",
                "--network=none",
                "--load",
                "--pull=false",
                "-t",
                fixed_tag,
                directory,
                timeout=180,
            )
        tags.append(fixed_tag)
        fixed_id = image_id(fixed_tag)

        clean = stack("clean", {**images, "api": fixed_id})
        clean.boot(42)
        demo = probe(clean, ORDERS + ORDERS)
        settle(clean, dict.fromkeys(missed, "shipped"))
        check_snapshot(demo, dict.fromkeys(missed, "shipped"))
        check_receipts(demo["receipts"], missed)
        check_internal(clean)

        fault.swap_api(fixed_id)
        require(source_sha(fault) == hashlib.sha256(fixed.encode()).hexdigest(), "wrong API")
        watermark = max(r["at_ns"] for r in before["receipts"])
        probe(fault, new + new, [*missed, control])
        new_ids = [order["id"] for order in new]
        mixed = {**before_states, **dict.fromkeys(new_ids, "shipped")}
        settle(fault, mixed)
        swapped = probe(fault, new, mixed)
        check_snapshot(swapped, mixed)
        check_receipts(swapped["receipts"], [control, *new_ids], new_ids, watermark)
        require(dead_letters(fault, missed) == dead, "dead letters changed during swap")

        password = secrets.token_hex(16)
        ledger = stack("ledger", images)
        ledger.start(
            "ledger",
            PG,
            env={"POSTGRES_PASSWORD": password},
            flags=("--tmpfs", "/var/lib/postgresql/data"),
        )
        ledger.wait("ledger", "pg_isready", "-h", "127.0.0.1")
        with proxy(ledger.ids["ledger"]) as socket_dir:
            dsn = f"host={socket_dir} user=postgres password={password} sslmode=disable"
            compensation = compensate(dsn, fault, missed)

        expected = dict.fromkeys([*missed, control, *new_ids], "shipped")
        settle(fault, expected)
        after = probe(fault, [*ORDERS, CONTROL, *new], expected)
        check_snapshot(after, expected)
        check_receipts(after["receipts"], list(expected), new_ids, watermark)
        require(dead_letters(fault, missed) == dead, "dead letters changed")
        sql = "SELECT count(*),count(DISTINCT key),count(DISTINCT order_id) FROM compensation_ledger;"
        require(psql(fault, sql) == "16|16|16", "ledger count")
        check_internal(fault)
        check_internal(ledger)
        require((PROJECT / "api/api.py").read_bytes() == original, "sample was modified")

        diff = difflib.unified_diff(
            original.decode().splitlines(True), fixed.splitlines(True), "api.py", "api.py.fixed"
        )
        write(
            output / "receipt.json",
            {
                "head": run("git", "rev-parse", "HEAD"),
                "changes": run("git", "status", "--porcelain").splitlines(),
                "images": {**images, "api_fixed": fixed_id},
                "before": before,
                "after": after,
                "compensation": compensation,
                "counts": {
                    "orders": len(expected),
                    "ledger": 16,
                    "receipts": len(after["receipts"]),
                    "dead_letters_preserved": len(dead),
                    "unresolved": 0,
                    "real_effects": 0,
                },
                "diff": "".join(diff),
            },
        )
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True, help="trusted local B02 output")
    print(drill(parser.parse_args().build.resolve()))


if __name__ == "__main__":
    main()
