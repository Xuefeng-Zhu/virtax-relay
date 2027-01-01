"""Real HTTP/DB/Docker exercise. Only ephemeral environments and the local synthetic Northwind app."""

import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from server.app import application
from server.db import DB, uid
from server.hub.catalog import environment
from server.hub.identity import grant, issue
from server.hub.jobs import Runner
from server.hub.lifecycle import save_revision
from server.hub.orchestrator import Controller
from server.hub.runtime import Hosting, provision
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision
from server.hub_host import require
from server.local import ROOT, postgres

from . import hub_app_recovery_lab
from .hub_host import DockerHost, images, seed

CRASH = 79
LEASE_SECONDS = 3


def inventory(runtime):
    containers = runtime.inventory()
    volumes = sorted(runtime.volumes())
    networks = runtime.networks()
    require(
        len(containers) == 8
        and volumes == [runtime.name + "-pg", runtime.name + "-redis"]
        and len(networks) == 1
        and runtime.docker("network", "inspect", "-f", "{{.Internal}}", networks[0]) == "true",
        "Unexpected provisioned resources",
    )
    return {
        "containers": containers,
        "volumes": runtime.docker(
            "volume", "inspect", "-f", "{{.Name}} {{.CreatedAt}}", *volumes
        ).splitlines(),
        "network": networks[0],
        "orders": runtime.tls()["orders"],
        "redis": runtime._exec("redis", "redis-cli", "--raw", "HGET", "status", "1121"),
    }


def crash_worker(url, scope, private, built, request):
    class Interrupted(DockerHost):
        def inspect(self, rev):
            actual = super().inspect(rev)
            seed(self)
            evidence = {"actual": actual, "inventory": inventory(self), "worker_pid": os.getpid()}
            (private / "before.json").write_text(json.dumps(evidence))
            # Kill the entire worker including its heartbeat before either success receipt.
            os._exit(CRASH)

    database = DB(url)
    runtime = Interrupted(scope, private, built)
    worker = Worker(database, "crash-host", {"provision": Hosting(database, lambda _: runtime)})
    worker.runner = Runner(database, seconds=LEASE_SECONDS)
    worker.tick(request)
    raise AssertionError("Worker survived provision")


def recover_provision(database, actor, scope, private, built, request, stack):
    pid, base, generation = scope
    # Own cleanup even when the child fails before writing the evidence file.
    stack.callback(DockerHost(scope, private, built).close)
    child = multiprocessing.get_context("spawn").Process(
        target=crash_worker, args=(database.url, scope, private, built, request)
    )
    child.start()
    try:
        child.join(240)
        require(child.exitcode == CRASH, "Worker failed outside the selected crash point")
    finally:
        if child.is_alive():
            child.kill()
            child.join()
    before = json.loads((private / "before.json").read_text())
    require(
        before["worker_pid"] == child.pid != os.getpid()
        and before["inventory"]["orders"] == [[1121, "shipped"]]
        and before["inventory"]["redis"] == "shipped",
        "Missing worker or order evidence",
    )
    with database.connect() as db:
        lease = db.execute(
            """SELECT s.due_at,clock_timestamp() AS observed FROM hub_operation o
            JOIN dw_steps s ON s.run_id=o.id AND s.path='apply'
            JOIN hub_external_state j ON j.project_id=o.project_id AND j.scope=%s
            WHERE o.id=%s AND o.status='running' AND o.receipt IS NULL
              AND s.status='running' AND s.attempt=1 AND s.worker='crash-host'
              AND j.state->'operations'->o.id->>'action'='ensure'
              AND j.state->'operations'->o.id->'result' IS NULL""",
            (f"hosting/{base}/{generation}", request),
        ).fetchone()
        require(lease and lease["due_at"] > lease["observed"], "Expected a live, unacknowledged lease")
        time.sleep((lease["due_at"] - lease["observed"]).total_seconds())
        expired = db.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]
        require(expired >= lease["due_at"], "Lease still live")

    runtime = DockerHost(scope, private, built)
    lookups = []

    class RecoveryOnly(Hosting):
        def apply(self, op, guard):
            raise AssertionError("Must not replay provision after losing the reply")

        def lookup(self, op):
            lookups.append(op["id"])
            return super().lookup(op)

    drivers = {"provision": RecoveryOnly(database, lambda _: runtime)}
    telemetry = SimpleNamespace(signals=lambda _: (), overloaded=lambda _: True)
    with closing(
        Controller(database, actor, pid, drivers, worker_id="recovery", telemetry=telemetry)
    ) as ctl:
        for _ in range(2):
            ctl.tick()
            require(ctl.wait_idle(90) and not ctl.errors, "Controller failed to reconcile")

    with database.connect() as db:
        require(
            lookups == [request]
            and db.execute(
                "SELECT 1 FROM hub_operation WHERE id=%s AND status='completed' AND receipt IS NOT NULL",
                (request,),
            ).fetchone(),
            "Controller did not complete provision before redelivery",
        )
    duplicate = Worker(database, "redelivery", drivers)
    require(duplicate.tick(request) is None, "Provision redelivered")
    repeated = duplicate.reconcile(pid, request)
    with database.connect() as db:
        row = db.execute(
            """SELECT o.receipt,s.attempt FROM hub_operation o
            JOIN dw_steps s ON s.run_id=o.id AND s.path='apply'
            JOIN hub_external_state j ON j.project_id=o.project_id AND j.scope=%s
            WHERE o.id=%s AND o.status='completed' AND s.status='succeeded'
            AND o.receipt=s.output AND j.state->'operations'->o.id->'result'=o.receipt->'actual'""",
            (f"hosting/{base}/{generation}", request),
        ).fetchone()
        events = [
            r["event"]
            for r in db.execute(
                "SELECT event FROM hub_audit WHERE object_id=%s ORDER BY seq", (request,)
            )
        ]
        logs = db.execute(
            "SELECT count(*) AS n FROM hub_log WHERE environment_id=%s", (base,)
        ).fetchone()
    require(
        row
        and row["attempt"] == 1
        and logs["n"] == 6
        and events == ["queued", "before:ensure", "lease_expired", "completed"]
        and all(row["receipt"]["actual"][k] == v for k, v in before["actual"].items())
        and repeated == row["receipt"]
        and lookups == [request],
        "Provision replayed or inventory mismatch",
    )
    after = inventory(runtime)
    require(after == before["inventory"], "Resources or order changed during recovery")
    return runtime, {
        "operation": request,
        "exit_code": child.exitcode,
        "lease_seconds": LEASE_SECONDS,
        "observed": lease["observed"].isoformat(),
        "due": lease["due_at"].isoformat(),
        "expired": expired.isoformat(),
        "before": before,
        "after": after,
        "events": events,
        "inventory_lookups": lookups,
        "attempts": row["attempt"],
        "receipt": row["receipt"],
        "readiness_logs": logs["n"],
    }


def collect_gateway(db_url, client, actor, target, service_ids, revision_id):
    """Separate worker with no runtime credentials. Check the user-facing projections."""
    pid, eid, generation = target.scope
    receipt = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-B",
                "-m",
                "server.hub.collect",
                "--once",
                "--project",
                pid,
                "--actor",
                actor,
                "--environment",
                eid,
                "--generation",
                str(generation),
                "gateway",
                "--name",
                target.name,
            ],
            env={**os.environ, "RELAY_DATABASE_URL": db_url},
            cwd=ROOT,
            timeout=30,
        )
    )
    require(receipt["state"] == "observed" and receipt["batch_size"] > 0, "No gateway evidence")
    counts, spans = {}, {}
    for name in ("web", "api"):
        sid = service_ids[name]
        row = client.get(f"/api/hub/projects/{pid}/services/{sid}/telemetry").json()
        require(
            row["revision_id"] == revision_id
            and row["environment_id"] == eid
            and row["generation"] == generation
            and row["status"] == "current"
            and row["logs"] == row["spans"] == row["traces"] > 0
            and row["recovery_indexes"] == 0,
            "Missing scoped request diagnostics",
        )
        logged = {
            (r["detail"]["trace_id"], r["detail"]["span_id"])
            for r in row["samples"]
            if r["kind"] == "log" and r["detail"]["code"] == "request_ok"
        }
        require(
            any(
                r["kind"] == "span"
                and r["detail"]["status"] == "ok"
                and (r["detail"]["trace_id"], r["detail"]["span_id"]) in logged
                for r in row["samples"]
            ),
            "Uncorrelated gateway sample",
        )
        counts[name] = {field: row[field] for field in ("logs", "spans", "traces")}
        spans[name] = [r["detail"] for r in row["samples"] if r["kind"] == "span"]
    require(
        receipt["batch_size"] == sum(v["logs"] + v["spans"] for v in counts.values()),
        "Gateway samples crossed releases",
    )
    parents = {(s["trace_id"], s["span_id"]) for s in spans["web"]}
    children = {(s["trace_id"], s.get("parent_span_id")) for s in spans["api"]}
    require(
        parents == children and len(parents) == counts["api"]["spans"] == counts["web"]["spans"],
        "Incomplete Web to API traces",
    )
    return dict(**counts, linked_requests=len(parents))


def exercise(db_url, built, private, stack):
    database = DB(db_url)
    client = stack.enter_context(TestClient(application(db_url, "hub")))
    with database.connect() as db, db.transaction():
        actor, workspace, token = issue(db, "Local acceptance")
    client.headers["Authorization"] = "Bearer " + token

    def send(path, **data):
        response = client.post("/api/hub" + path, json=data, headers={"Idempotency-Key": uuid4().hex})
        require(response.status_code == 200, "Hub request failed")
        return response.json()

    pid = send("/projects", name="Northwind", workspace_id=workspace)["id"]
    project = "/projects/" + pid
    svc_ids = {}
    for name in sorted(northwind_services(built)):
        kind = {"pg": "postgres", "redis": "redis"}.get(name, "app")
        if name in ("worker", "web"):
            source = dict(type="image", image=f"lab/{name}@" + built[name])
        elif kind == "app":
            source = dict(type="github", repo="Xuefeng-Zhu/relay-lab-northwind-api")
        else:
            source = dict(type="managed", mode="persistent" if name == "redis" else "strict")
        svc_ids[name] = send(project + "/services", name=name, kind=kind, source=source)["id"]
    initial = revision(northwind_services(built, 41))
    with database.connect() as db, db.transaction():
        access = grant(db, actor, pid)
        base = uid("env")
        db.execute(
            """INSERT INTO hub_environment(id,project_id,name,kind,status)
            VALUES (%s,%s,'Base','development_base','unconfigured')""",
            (base, pid),
        )
        rid = save_revision(db, pid, initial)
        request = provision(db, access, "seed", base, rid)
    runtime, recovery = recover_provision(
        database, actor, (pid, base, 1), private, built, request, stack
    )
    rows = client.get("/api/hub" + project + "/services", params={"environment_id": base}).json()[
        "items"
    ]
    require(len(rows) == 6 and all(r["status"] == "ready" for r in rows), "Incomplete projection")
    # These synthetic operator attestations apply only to this disposable local database.
    with database.connect() as db, db.transaction():
        prod = environment(db, pid)["id"]
    home = private / "isolated"
    home.mkdir(mode=0o700)
    target = DockerHost((pid, prod, 1), home, built)
    stack.callback(target.close)
    release_worker = Worker(
        database, "local-release", {"deploy": Hosting(database, lambda scope: target, local_lab=True)}
    )

    def operator(command, body):
        options = (
            ["--manifest"] if command == "stage-release" else ["--feature", body["feature"], "--receipt"]
        )
        raw = json.dumps(body, sort_keys=True).encode()
        with tempfile.NamedTemporaryFile(dir=private) as file:
            file.write(raw)
            file.flush()
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "server.hub.operator",
                        "--project",
                        pid,
                        "--actor",
                        actor,
                        command,
                        *options,
                        file.name,
                        "--sha256",
                        hashlib.sha256(raw).hexdigest(),
                    ],
                    env={**os.environ, "RELAY_DATABASE_URL": db_url},
                    cwd=ROOT,
                    timeout=30,
                )
            )

    scope = dict(project_id=pid, environment_id=prod, generation=1)
    releases = []
    for version, previous in ((41, None), (42, rid)):
        manifest = northwind_services(built, version)
        staged = operator(
            "stage-release",
            dict(scope, service_id=svc_ids["api"], from_version=previous, services=manifest),
        )
        did, new = staged["deployment_id"], staged["revision_id"]
        require(
            staged["status"] == "review" and ("launch_digest" in staged) == (previous is None),
            "Incorrect release scope",
        )
        (review,) = client.get("/api/hub").json()["reviews"]
        require(review["target_id"] == did, "Wrong review")
        path = project + "/deployments/" + did + "/actions"
        approval = dict(
            action="approve_deployment",
            version=review["version"],
            review_id=review["id"],
            environment_id=prod,
        )
        checks = {
            key: f"synthetic-local-only/{version}/{key}"
            for key in ("failover", "sync", "isolation", "latency", "joint_drill", "release")
        }
        receipt = dict(scope, feature="release", revision_id=rid, passed=True, checks=checks)
        rejection = None
        if previous is None:
            require(new == rid, "Unexpected initial revision")
            receipt["launch_digest"] = staged["launch_digest"]
        else:
            rejected = client.post(
                "/api/hub" + path, json=approval, headers={"Idempotency-Key": uuid4().hex}
            )
            require(
                rejected.status_code == 409 and rejected.json()["error"]["code"] == "unavailable",
                "Launch gate authorized an upgrade",
            )
            rejection = rejected.status_code
        gate = operator("activate", receipt)
        require(
            gate["enabled"] and not gate["replay"] and release_worker.tick() is None,
            "Invalid gate or unapproved release dispatched",
        )
        with database.connect() as db:
            require(
                not db.execute(
                    """SELECT 1 FROM hub_operation WHERE environment_id=%s AND intent->>'target'=%s
                   UNION ALL SELECT 1 FROM hub_production_write WHERE environment_id=%s""",
                    (prod, did, prod),
                ).fetchone(),
                "Production effect scheduled before approval",
            )
        if previous is None:
            before = dict(
                containers=target.inventory(), volumes=target.volumes(), networks=target.networks()
            )
            require(not any(before.values()), "Resources created before approval")
        else:
            before = inventory(target)
            require(before == releases[0]["inventory"], "Upgrade took effect before approval")
        send(path, **approval)
        deployed = release_worker.tick()
        require(
            deployed and deployed["status"] == "completed" and release_worker.tick() is None,
            "Release missing or duplicated",
        )
        services = client.get("/api/hub" + project + "/services").json()["items"]
        actual = deployed["receipt"]["actual"]
        observed = inventory(target)
        require(
            actual["runtime"] == "local-docker"
            and actual["tls"] is True
            and set(actual["services"]) == set(manifest) == {r["name"] for r in services}
            and all(r["status"] == "ready" for r in services)
            and target.tls()["version"] == version
            and not observed["orders"]
            and not observed["redis"],
            "Incomplete or contaminated release",
        )
        releases.append(
            dict(
                stage=staged,
                gate=gate,
                launch_gate_rejection=rejection,
                before_approval=before,
                inventory=observed,
                actual=actual,
                gateway_evidence=collect_gateway(db_url, client, actor, target, svc_ids, new),
            )
        )
    live = releases[0]["actual"]
    with database.connect() as db:
        require(
            not db.execute("SELECT 1 FROM hub_capture WHERE environment_id=%s", (prod,)).fetchone(),
            "Routine evidence triggered a snapshot",
        )
    require(
        live["gateway"]["epoch"] != actual["gateway"]["epoch"],
        "Gateway reused the previous route epoch",
    )
    require(
        all(observed[k] == releases[0]["inventory"][k] for k in ("volumes", "network")),
        "Upgrade replaced persistent resources",
    )
    require(
        [s for s in live["services"] if live["services"][s] != actual["services"][s]] == ["api"],
        "Unrelated change",
    )
    require(
        runtime.tls()["orders"] == [[1121, "shipped"]] and target.tls()["orders"] == [],
        "Cross-environment order leakage",
    )
    report = {
        "scope": "isolated local Docker",
        "web_fixture": "examples/hub/traced-web",
        "provision_recovery": recovery,
        "local_releases": releases,
        "release_checks": "synthetic local-only operator evidence",
        "new_revision": new,
        "changed": ["api"],
        "base": base,
        "release": did,
        "services": {r["name"]: r["status"] for r in services},
        "base_orders": runtime.tls()["orders"],
        "target_orders": target.tls()["orders"],
        "pending_reviews": client.get("/api/hub").json()["reviews"],
        "actual": actual,
    }
    checks = {
        key: f"synthetic-local-only/42/{key}"
        for key in ("failover", "sync", "isolation", "latency", "joint_drill", "recovery")
    }
    gate = operator(
        "activate", dict(scope, feature="recovery", revision_id=new, passed=True, checks=checks)
    )
    require(gate["enabled"], "Missing trial recovery gate")
    report["application_recovery"] = hub_app_recovery_lab.run(database, actor, target, svc_ids, rid, new)
    return report


def main():
    parent = ROOT / "output"
    parent.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=parent, prefix="hub-runtime-"))
    print(out, flush=True)
    for filename, cmd in (
        ("revision", "rev-parse HEAD"),
        ("changes", "status --short --untracked-files=all"),
    ):
        (out / (filename + ".txt")).write_bytes(subprocess.check_output(["git", *cmd.split()], cwd=ROOT))
    with ExitStack() as stack:
        private = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        db_url = stack.enter_context(postgres(private / "pg"))
        result = exercise(db_url, images(stack, traced_web=True), private, stack)
    (out / "summary.json").write_text(json.dumps(result, indent=2))
    print("PASS", flush=True)


if __name__ == "__main__":
    main()
