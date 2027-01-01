"""Disposable duplicate-refund drill through the real Hub workflow."""

import argparse
import contextlib
import difflib
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import traceback
from pathlib import Path

from scripts.hub_build import PINS
from scripts.hub_orders import PG, PROJECT, REDIS, ROOT, Stack, commit_fixture, run
from scripts.hub_refund_model import fragments, generate
from scripts.hub_refund_point import Point
from scripts.hub_refund_preview import review
from server.hub.identity import digest
from server.hub.workspace import tree_digest

KINDS = ("fork", "agent", "qa")
CLEAN = {
    "orders": [[1105, "paid"], [1106, "paid"]],
    "refunds": 0,
    "effects": 0,
    "queue": 0,
    "ledger": [],
    "processed_ids": [],
    "done": 0,
}
SCHEMA = b"""CREATE TABLE refund_orders(id int PRIMARY KEY, state text NOT NULL);
CREATE TABLE refunds(order_id int, amount int, request_id text);
CREATE TABLE effects(order_id int, request_id text);
INSERT INTO refund_orders VALUES(1105,'paid'),(1106,'paid');
"""
APP = """import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from psycopg.rows import tuple_row
from api import db, cache
db.commit()
db.autocommit = True
def query(sql, args=()):
    with db.cursor(row_factory=tuple_row) as cursor:
        return cursor.execute(sql, args).fetchall()
class Handler(BaseHTTPRequestHandler):
    def send(self, value):
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self.send({"version": 41, "orders": query("SELECT id,state FROM refund_orders ORDER BY id")})
    def do_POST(self):
        item = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        rows = query("INSERT INTO refunds VALUES(%s,%s,%s) CONFLICT RETURNING 1",
                     (int(item["order_id"]), int(item["amount"]), str(item["request_id"])))
        if rows:
            cache.rpush("refunds", json.dumps(item))
        self.send({"accepted": bool(rows)})
HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
"""
WORKER = """import json, time
from api import db, cache
db.commit()
db.autocommit = True
while True:
    raw = cache.lpop("refunds")
    if not raw:
        time.sleep(0.05)
        continue
    item = json.loads(raw)
    with db.transaction():
        db.execute("INSERT INTO effects VALUES(%s,%s)", (item["order_id"], item["request_id"]))
        db.execute("UPDATE refund_orders SET state='refunded' WHERE id=%s", (item["order_id"],))
    cache.incr("done")
    print("processed", item["order_id"], item["request_id"], flush=True)
"""
TEST = """import json, sys, time
from urllib.request import urlopen
from psycopg.rows import tuple_row
from api import db, cache
db.commit()
db.autocommit = True
accepted = 0
for key in ("request-a", "request-b"):
    body = json.dumps({"order_id": 1105, "amount": 500, "request_id": key}).encode()
    with urlopen("http://127.0.0.1:8000/refund", body, timeout=5) as response:
        accepted += json.load(response)["accepted"]
for _ in range(100):
    if int(cache.get("done") or 0) == accepted:
        break
    time.sleep(0.05)
with db.cursor(row_factory=tuple_row) as cursor:
    effects, rows, ids = cursor.execute("SELECT (SELECT count(*) FROM effects),count(*),count(DISTINCT request_id) FROM refunds").fetchone()
passed = CHECK
print(json.dumps({"accepted": accepted, "passed": passed}))
sys.exit(0 if passed or "--report" in sys.argv else 1)
"""


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fixture(variant, proposal=None):
    conflict, migration, check = {
        "original": ("", "SELECT 1;", "effects == 1"),
        "candidate1": (
            "ON CONFLICT (request_id) DO NOTHING",
            "CREATE UNIQUE INDEX IF NOT EXISTS refunds_request ON refunds(request_id);",
            "effects == 1 and rows == ids",
        ),
        "candidate2": (
            "ON CONFLICT (order_id) DO NOTHING",
            "CREATE UNIQUE INDEX IF NOT EXISTS refunds_order ON refunds(order_id);",
            "effects == 1 and rows == 1",
        ),
    }[variant]
    if variant == "candidate2" and proposal is not None:
        conflict, migration, check = fragments(proposal["parts"])
    return {
        "app.py": APP.replace("CONFLICT RETURNING", conflict + " RETURNING").encode(),
        "worker.py": WORKER.encode(),
        "migration.sql": migration.encode(),
        "test_refund.py": TEST.replace("CHECK", check).encode(),
    }


def diff(before, after):
    return {
        name: "".join(
            difflib.unified_diff(
                before[name].decode().splitlines(True), after[name].decode().splitlines(True), name, name
            )
        )
        for name in before
        if before[name] != after[name]
    }


def check_docker(env, host):
    require(not env.get("DOCKER_HOST") and host.startswith("unix://"), "local Docker required")


def _verify_runs(evidence, turn):
    """Validate the observed prefix before the controller receives a fork or QA result."""
    require(turn in (0, 1, 2), "unknown refund attempt")
    proposal = evidence.get("proposal")
    require(digest(evidence.get("dev_before")) == digest(CLEAN), "dev not clean")
    images = set()
    networks = {evidence.get("dev_network")}
    require(None not in networks, "missing development network")
    runs = (("reproduction", 2), ("candidate1", 2), ("candidate2", 1))
    for name, effects in runs[: turn + 1]:
        seen = evidence.get(name) or {}
        ids = ["request-a", "request-b"][:effects]
        expected = {
            "orders": [[1105, "refunded"], [1106, "paid"]],
            "refunds": effects,
            "effects": effects,
            "queue": 0,
            "done": effects,
            "processed": effects,
            "ledger": [[1105, 500, key] for key in ids],
            "processed_ids": [[1105, key] for key in ids],
            "worker_log": ["processed 1105 " + key for key in ids],
            "accepted": effects,
            "test_passed": effects == 1,
            "page": True,
            "migration": True,
        }
        for key, value in expected.items():
            require(
                digest(seen.get(key)) == digest(value),
                f"{name}: bad {key}",
            )
        require(re.fullmatch("sha256:[0-9a-f]{64}", seen.get("image", "")), f"{name}: no image")
        require(seen.get("network") and seen["network"] not in networks, f"{name}: reused network")
        networks.add(seen["network"])
        images.add(seen["image"])
        require(digest(seen.get("initial")) == digest(CLEAN), f"{name}: initial state not clean")
        variant = "original" if name == "reproduction" else name
        files = fixture(variant, proposal)
        require(
            evidence.get("digests", {}).get(name)
            == {"tree": tree_digest(files), "build_image": seen["image"]},
            f"{name}: digest mismatch",
        )
        if name != "reproduction":
            changed = evidence.get("diffs", {}).get(name, {})
            require(changed == diff(fixture("original"), files), "candidate diff changed")
    require(
        len(images) == turn + 1 and evidence.get("dev_image") == evidence["reproduction"]["image"],
        "unexpected build reuse",
    )
    points = evidence.get("points") or {}
    require(points.get("fork") and points.get("qa") == [points["fork"]] * turn, "before point mismatch")


def qa_report(evidence, turn, intent):
    require(turn in (1, 2), "unknown QA attempt")
    _verify_runs(evidence, turn)
    require(intent["point_id"] == evidence["points"]["fork"], "QA point differs from fork")
    name = f"candidate{turn}"
    seen = evidence[name]
    once = seen["effects"] == seen["refunds"] == 1
    return dict(
        digest=intent["digest"],
        source_point=intent["point_id"],
        observed=digest([evidence["reproduction"], evidence["digests"][name], seen]),
        original_reproduced=evidence["reproduction"]["effects"] == 2,
        postgres=once,
        redis=once and seen["queue"] == 0 and seen["done"] == 1,
        worker=seen["processed"] == 1,
        page=seen["page"],
        migration=seen["migration"],
        tests=seen["test_passed"],
    )


def verify(evidence):
    _verify_runs(evidence, 2)
    require(digest(evidence.get("dev_after")) == digest(CLEAN), "dev not clean")
    require(evidence.get("statuses") == ["passed", "failed"], "candidate statuses wrong")


def load_base(build, tag):
    from server.hub_build import build_key
    from server.hub_build import tree_digest as source_tree
    from server.hub_build_local import blob, verify_image

    key = json.loads((build / "summary.json").read_text())["builds"]["api"]
    require(isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key), "bad build key")
    report = json.loads((build / f"{key}.json").read_text())
    inputs = report["inputs"]
    files = {p.name: p.read_bytes() for p in (PROJECT / "api").iterdir() if p.is_file()}
    require(
        report["key"] == key == build_key(**inputs)
        and inputs["commit"] == PINS["api"]
        and inputs["source"]["service"] == "api"
        and inputs["tree_sha256"] == source_tree(files),
        "Use an unmodified local Northwind API build",
    )
    desc = report["image"]
    layout = build / "oci"
    verify_image(layout, desc)
    manifest = json.loads(blob(layout, desc))
    names = {"org.opencontainers.image.ref.name": tag, "io.containerd.image.name": tag}
    entry = {**desc, "annotations": {**desc.get("annotations", {}), **names}}
    files = {
        "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
        "index.json": json.dumps({"schemaVersion": 2, "manifests": [entry]}).encode(),
    }
    for item in [desc, manifest["config"], *manifest["layers"]]:
        files["blobs/sha256/" + item["digest"].split(":")[1]] = blob(layout, item)
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    subprocess.run(["docker", "image", "load"], input=stream.getvalue(), check=True, capture_output=True)
    require(
        run("docker", "image", "inspect", "--format", "{{.Id}}", tag)
        in (desc["digest"], manifest["config"]["digest"]),
        "Unexpected imported image",
    )
    return desc["digest"]


class Lab:
    def __init__(self, cleanup, output):
        self.cleanup, self.output = cleanup, output
        self.prefix = "relay-refund-" + secrets.token_hex(6)
        self.base = f"localhost/{self.prefix}:api"
        self.count = 0
        self.point = Point()

    def tag(self, tag):
        self.cleanup.callback(run, "docker", "image", "rm", "--no-prune", tag)

    def image(self, files):
        self.count += 1
        tag = f"localhost/{self.prefix}:v{self.count}"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "files").mkdir()
            for name, data in files.items():
                (root / "files" / name).write_bytes(data)
            (root / "Dockerfile").write_text(f"FROM {self.base}\nCOPY files/ /app/\n")
            run(
                "docker",
                "buildx",
                "build",
                "--quiet",
                "--pull=false",
                "--network=none",
                "--load",
                "--provenance=false",
                "-t",
                tag,
                temp,
            )
            self.tag(tag)
        return run("docker", "image", "inspect", "--format", "{{.Id}}", tag)

    def sql(self, stack, data):
        return stack.execute(
            "pg", "psql", "-v", "ON_ERROR_STOP=1", "-U", "orders", "-d", "orders", "-tA", stdin=data
        )

    def deploy(self, tag, files):
        self.count += 1
        stack = Stack(f"{self.prefix}-{self.count}", {}, self.output)
        self.cleanup.callback(stack.close)
        require(
            run("docker", "network", "inspect", "-f", "{{.Internal}}", stack.network) == "true",
            "public network",
        )
        password, queue = secrets.token_hex(24), secrets.token_hex(24)
        data = "/var/lib/postgresql/data"
        stack.start(
            "pg",
            PG,
            env={"POSTGRES_USER": "orders", "POSTGRES_PASSWORD": password, "PGDATA": data},
            flags=("--tmpfs", data),
        )
        stack.start(
            "redis",
            REDIS,
            "sh",
            "-c",
            'exec redis-server --requirepass "$REDISCLI_AUTH" --save ""',
            env={"REDISCLI_AUTH": queue},
        )
        stack.wait("pg", "pg_isready", "-h", "127.0.0.1", "-U", "orders")
        stack.wait("redis", "sh", "-c", "redis-cli ping | grep -q PONG")
        self.point.setup(self, stack, SCHEMA)
        for _ in range(2):
            self.sql(stack, files["migration.sql"])
        env = {"PGPASSWORD": password, "QUEUE_PASSWORD": queue, "API_VERSION": "41"}
        stack.start("api", tag, "python", "-B", "app.py", env=env)
        stack.start("worker", tag, "python", "-B", "worker.py", env=env)
        stack.start(
            "web",
            self.base,
            "python",
            "-B",
            "/web.py",
            flags=("-v", f"{PROJECT / 'web/web.py'}:/web.py:ro"),
        )
        for alias, port, path in (("api", 8000, "orders"), ("web", 8080, "")):
            stack.wait(
                alias,
                "python",
                "-c",
                f"from urllib.request import urlopen; urlopen('http://127.0.0.1:{port}/{path}',timeout=2)",
            )
        return stack

    def snapshot(self, stack):
        value = json.loads(
            self.sql(
                stack,
                b"""SELECT json_build_object(
            'orders',(SELECT json_agg(json_build_array(id,state) ORDER BY id) FROM refund_orders),
            'refunds',(SELECT count(*) FROM refunds),'effects',(SELECT count(*) FROM effects),
            'ledger',(SELECT coalesce(json_agg(json_build_array(order_id,amount,request_id)
                ORDER BY request_id),'[]') FROM refunds),
            'processed_ids',(SELECT coalesce(json_agg(json_build_array(order_id,request_id)
                ORDER BY request_id),'[]') FROM effects))""",
            )
        )
        value["queue"] = int(stack.execute("redis", "redis-cli", "LLEN", "refunds"))
        value["done"] = int(stack.execute("redis", "redis-cli", "GET", "done") or 0)
        return value

    def drill(self, files, image):
        stack = self.deploy(image, files)
        initial = self.snapshot(stack)
        require(initial == CLEAN, "initial state not clean")
        result = json.loads(stack.execute("api", "python", "-B", "test_refund.py", "--report"))
        seen = self.snapshot(stack)
        html = stack.execute(
            "api",
            "python",
            "-B",
            "-c",
            "from urllib.request import urlopen; print(urlopen('http://web:8080/',timeout=5).read().decode())",
        )
        text = re.sub(r"<[^>]*>", " ", str(html))
        logs = run("docker", "logs", stack.ids["worker"])
        seen.update(
            initial=initial,
            image=image,
            network=stack.network,
            accepted=result["accepted"],
            worker_log=logs.splitlines(),
            test_passed=result["passed"],
            processed=len(re.findall(r"^processed 1105 ", str(logs), re.M)),
            page=bool(re.search(r"1105\W+refunded", text) and re.search(r"1106\W+paid", text)),
            migration=True,
        )  # Both migration runs succeeded under ON_ERROR_STOP.
        return seen


def workflow_drill(lab, evidence, *, kiro_retry=False):
    from scripts.hub_ui_worker import ReceiptFixture, point
    from server.db import DB
    from server.hub import (
        agent,
        base,
        catalog,
        development,
        identity,
        models,
        store,
        workflow,
        workspace,
    )
    from server.hub.editors import Editors
    from server.hub.git_source import LocalSource
    from server.hub.jobs import Runner
    from server.hub_build import source_for
    from server.local import postgres

    original = fixture("original")
    evidence["dev_image"] = lab.image(original)
    dev = lab.deploy(evidence["dev_image"], original)
    evidence["dev_network"] = dev.network
    with (
        tempfile.TemporaryDirectory(prefix="relay-refund-", dir="/tmp") as temp,
        postgres(Path(temp) / "ctrl") as dsn,
    ):
        database = DB(dsn)
        store.migrate(database)

        def tx(function):
            with database.connect() as db, db.transaction():
                return function(db)

        actor_id, workspace_id, token = tx(lambda db: identity.issue(db, "Owner"))
        actor = tx(lambda db: identity.authenticate(db, "Bearer " + token))
        pid = tx(
            lambda db: catalog.create_project(
                db, actor, models.Project(workspace_id=workspace_id, name="refund")
            )
        )["id"]
        access = tx(lambda db: identity.grant(db, actor_id, pid, "owner"))
        source = source_for("api", pid, 1, 1)
        binding = {k: source[k] for k in ("repo_id", "repo", "branch", "directory")}
        grant = dict(
            project_id=pid,
            source=source,
            installation_id=1,
            generation=1,
            repositories=[binding],
            active=True,
            write_repo_id=binding["repo_id"],
        )
        sid = tx(
            lambda db: catalog.create_service(
                db,
                access,
                models.Service(
                    name="api", kind="app", source={"type": "github", "repo": binding["repo"]}
                ),
            )
        )["id"]
        tid = tx(
            lambda db: catalog.create_task(
                db,
                access,
                models.Task(
                    name="Fix duplicate refund",
                    description="Refund order 1105 at most once",
                    service_id=sid,
                ),
            )
        )["id"]
        root = Path(temp).resolve()
        repo = root / "source"
        repo.mkdir(mode=0o700)
        for name, data in original.items():
            (repo / name).write_bytes(data)
        sha = evidence["base_sha"] = commit_fixture(repo, "refund")
        tx(
            lambda db: ReceiptFixture(database, actor_id).seed(
                db, pid, 42, sources=base.source_pins(db, pid, sid, sha, {})
            )
        )
        mirrors = {(pid, binding["repo_id"], binding["repo"]): repo}
        source_reader = LocalSource(mirrors, base.revision_reader(database))
        checkouts = root / "checkouts"
        checkouts.mkdir(mode=0o700)

        def task():
            return tx(lambda db: catalog.record(db, pid, "tasks", tid))

        def act(name):
            version = task()["version"]
            tx(
                lambda db: workflow.act(
                    db,
                    access,
                    "tasks",
                    tid,
                    models.Action(action=name, version=version),
                    secrets.token_hex(16),
                )
            )

        def stage(kind, driver):
            runner = Runner(database)
            lease = runner.claim("lab", [kind], task()["run_id"])
            require(lease, f"no {kind} job")
            runner.execute(lease, driver)

        built, fork_points = [], []
        evidence["points"] = {"fork": None, "qa": []}

        class Model:
            def in_scope(self, text):
                return "refund" in str(text).lower()

            def propose(self, plan, before, instructions):
                require(before == original and not built, "unexpected first attempt")
                after = fixture("candidate1")
                return {k: v for k, v in after.items() if before.get(k) != v}

            def propose_retry(self, plan, before, instructions, feedback):
                require(len(built) == 1 and before == built[0][0], "unexpected retry")
                require(
                    feedback["failed_tests"] == ["postgres", "redis", "worker", "tests"],
                    "wrong retry feedback",
                )
                evidence["feedback"] = feedback
                if kiro_retry:
                    evidence["proposal"] = generate()
                after = fixture("candidate2", evidence.get("proposal"))
                return {k: v for k, v in after.items() if before.get(k) != v}

        def build(op, files):
            name = f"candidate{len(built) + 1}"
            image = lab.image(files)
            built.append((dict(files), image))
            evidence["diffs"][name] = diff(original, files)
            evidence["digests"][name] = {"tree": workspace.tree_digest(files), "build_image": image}
            return {
                "tree_sha256": workspace.tree_digest(files),
                "image": image,
                "tests": ["test_refund.py"],
                "services": ["api"],
                "migrations": ["migration.sql"],
            }

        class Driver:
            project = staticmethod(development.project)

            def __init__(self, qa):
                self.qa = qa

            def apply(self, op, guard):
                guard()
                if self.qa:
                    turn = len(evidence["points"]["qa"]) + 1
                    require(len(built) == turn and fork_points, "candidate or fork point missing")
                    before = fork_points[0]
                    point_id = op["intent"]["point_id"]
                    require(point_id == before, "QA point differs from fork")
                    evidence["points"]["qa"].append(str(point_id))
                    evidence[f"candidate{turn}"] = lab.drill(*built[-1])
                else:
                    evidence["dev_before"] = lab.snapshot(dev)
                    before = tx(lambda db: point(db, pid, op["environment_id"]))
                    fork_points.append(before)
                    evidence["points"]["fork"] = before
                    evidence["reproduction"] = lab.drill(original, evidence["dev_image"])
                    evidence["digests"]["reproduction"] = {
                        "tree": workspace.tree_digest(original),
                        "build_image": evidence["dev_image"],
                    }
                    _verify_runs(evidence, 0)
                result = dict(
                    operation_id=op["id"],
                    generation=op["generation"],
                    digest=op["digest"],
                    external_id=f"{lab.prefix}-{op['id']}",
                    ready=True,
                    isolated=True,
                    production_access=False,
                    point_id=op["intent"]["point_id"],
                    before_point=before,
                    plan="Enforce one refund per order",
                    exploration=["Two request IDs for order 1105"],
                    writes=0,
                )
                if self.qa:
                    result["report"] = qa_report(evidence, turn, op["intent"])
                return result

        act("plan")
        stage(KINDS[0], Driver(False))
        require(
            not built
            and not list(checkouts.iterdir())
            and all((repo / name).read_bytes() == data for name, data in original.items()),
            "edited before approval",
        )
        evidence["before_approval"] = tree_digest(original)
        act("approve_plan")
        for _ in range(2):
            editor = Editors(
                database,
                checkouts,
                source_reader=source_reader,
                model_reader=lambda op: Model(),
                build=build,
                grant_reader=lambda op: grant,
            )
            stage(KINDS[1], editor)
            stage(KINDS[2], Driver(True))
        require(len(evidence["points"]["qa"]) == 2, "two QA runs required")
        candidates = tx(lambda db: workflow.detail(db, access, "tasks", tid))["candidates"]
        evidence["statuses"] = [c["status"] for c in candidates]
        evidence["review_diffs"] = {}
        for index, candidate in enumerate(reversed(candidates), 1):
            delta = agent.plan_diff(original, built[index - 1][0])
            require(candidate["diff"] == delta, "incomplete review diff")
            evidence["review_diffs"][f"candidate{index}"] = hashlib.sha256(delta.encode()).hexdigest()
        evidence["qa"] = tx(
            lambda db: db.execute(
                """SELECT id,version,digest,report,qa_id FROM hub_candidate
            WHERE task_id=%s ORDER BY version""",
                (tid,),
            ).fetchall()
        )
        require([c["report"]["passed"] for c in evidence["qa"]] == [False, True], "QA outcomes changed")
        require(len({c["qa_id"] for c in evidence["qa"]}) == 2, "QA environment reused")
        require(
            all(
                c["digest"] == c["report"]["digest"]
                and c["report"]["source_point"] == evidence["points"]["fork"]
                for c in evidence["qa"]
            ),
            "QA report binding changed",
        )
        evidence["dev_after"] = lab.snapshot(dev)
        verify(evidence)
        evidence["preview"] = review(lab, database, access, token, tid, *built[-1])
        require(
            evidence["preview"]["network"]
            not in {
                dev.network,
                *(evidence[key]["network"] for key in ("reproduction", "candidate1", "candidate2")),
            },
            "shared preview network",
        )
        evidence["source_data"] = lab.point.report()
        require(evidence["source_data"]["restored"] == 4, "expected four independent restores")
        evidence["dev_after"] = lab.snapshot(dev)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument(
        "--kiro-retry", action="store_true", help="Use Kiro credits on a synthetic retry"
    )
    args = parser.parse_args(argv)
    build = args.build.resolve()
    check_docker(
        os.environ, run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    )
    require(
        re.search(r"^Driver:\s+docker$", run("docker", "buildx", "inspect"), re.M),
        "Use the local Docker builder",
    )
    head = run("git", "-C", str(ROOT), "rev-parse", "HEAD")
    dirty = set()
    for command in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
        dirty.update(run("git", "-C", str(ROOT), *command).splitlines())
    output = ROOT / "output" / f"hub-refund-{secrets.token_hex(6)}"
    output.mkdir(parents=True)
    evidence = {"diffs": {}, "digests": {}}
    report = {
        "head": head,
        "dirty_files": sorted(dirty),
        "status": "failed",
        "evidence": evidence,
        "simulated": [
            "predefined B1" if args.kiro_retry else "deterministic model",
            "GitHub grant",
            "point and VM metadata",
            "owner approval",
        ],
    }
    try:
        with contextlib.ExitStack() as cleanup:
            lab = Lab(cleanup, output)
            report["api_base"] = load_base(build, lab.base)
            lab.tag(lab.base)
            report["prefix"] = lab.prefix
            report["inputs"] = {
                str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (
                    *Path(__file__).resolve().parent.glob("hub_refund*.py"),
                    PROJECT / "web/web.py",
                )
            }
            workflow_drill(lab, evidence, kiro_retry=args.kiro_retry)
            require(("proposal" in evidence) == args.kiro_retry, "wrong model mode")
            verify(evidence)
        report["status"] = "passed"
    except Exception as error:
        # Messages may contain container arguments, including passwords.
        report["error"] = type(error).__name__
        if error.__cause__ is not None:
            report["cause"] = type(error.__cause__).__name__
            report["cause_lines"] = [
                f.lineno for f in traceback.extract_tb(error.__cause__.__traceback__)
            ]
        report["traceback"] = [
            {"file": frame.filename, "line": frame.lineno}
            for frame in traceback.extract_tb(error.__traceback__)
        ]
    (output / "report.json").write_text(json.dumps(report, indent=2))
    print(output / "report.json")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
