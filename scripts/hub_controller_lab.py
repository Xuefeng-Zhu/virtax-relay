"""Real HTTP/DB/Docker exercise. Only ephemeral environments and the local synthetic Northwind app."""

import json
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from server.app import application
from server.db import DB, uid
from server.hub.catalog import environment
from server.hub.identity import grant, issue
from server.hub.lifecycle import enable, save_revision
from server.hub.operations import deployment
from server.hub.runtime import Hosting, provision
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision
from server.hub_host import require
from server.local import ROOT, postgres

from .hub_host import DockerHost, images, seed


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
        if name == "worker":
            source = dict(type="image", image="lab/worker@" + built["worker"])
        elif kind == "app":
            source = dict(
                type="github",
                repo="Xuefeng-Zhu/relay-lab-northwind-" + ("web" if name == "web" else "api"),
            )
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
    runtime = DockerHost((pid, base, 1), private, built)
    stack.callback(runtime.close)
    host = Hosting(database, lambda scope: runtime)
    worker = Worker(database, "local-host", {"provision": host})
    first = worker.tick(request)
    require(
        first and first["status"] == "completed" and not worker.tick(request),
        "Startup failed or replayed",
    )
    seed(runtime)
    rows = client.get("/api/hub" + project + "/services", params={"environment_id": base}).json()[
        "items"
    ]
    require(len(rows) == 6 and all(r["status"] == "ready" for r in rows), "Incomplete projection")
    # A separately allocated deployment target represents synthetic production, with no production access.
    # Bootstrap it under a non-routing credential and attest its initial inventory before requesting a release.
    with database.connect() as db, db.transaction():
        prod = environment(db, pid)["id"]
    home = private / "isolated"
    home.mkdir(mode=0o700)
    target = DockerHost((pid, prod, 1), home, built)
    stack.callback(target.close)
    target.ensure(initial)
    live = target.inspect(initial)
    require(live["ready"] and live["runtime"] == "local-docker", "Invalid lab inventory")
    with database.connect() as db, db.transaction():
        db.execute("UPDATE hub_environment SET revision_id=%s,status='ready' WHERE id=%s", (rid, prod))
        db.execute(
            "INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,%s)",
            (pid, f"hosting/{prod}/1", Jsonb({"revision": initial, "scope": target.scope})),
        )
        enable(db, grant(db, actor, pid), "release", True, "controlled local Docker only")
        new = save_revision(db, pid, revision(northwind_services(built, 42)))
        did = deployment(db, pid, svc_ids["api"], prod, new)
    release_worker = Worker(
        database, "local-release", {"deploy": Hosting(database, lambda scope: target)}
    )
    require(release_worker.tick() is None, "Unapproved release dispatched")
    review = client.get("/api/hub").json()["reviews"][0]
    send(
        project + "/deployments/" + did + "/actions",
        action="approve_deployment",
        version=1,
        review_id=review["id"],
        environment_id=prod,
    )
    deployed = release_worker.tick()
    require(
        deployed and deployed["status"] == "completed" and release_worker.tick() is None,
        "Release missing or duplicated",
    )
    services = client.get("/api/hub" + project + "/services").json()["items"]
    actual = deployed["receipt"]["actual"]
    require(actual["runtime"] == "local-docker" and actual["tls"] is True, "Incorrect runtime")
    require(
        [s for s in live["services"] if live["services"][s] != actual["services"][s]] == ["api"],
        "Unrelated change",
    )
    require(
        runtime.tls()["orders"] == [[1121, "shipped"]] and target.tls()["orders"] == [],
        "Cross-environment order leakage",
    )
    return {
        "scope": "isolated local Docker",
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
        result = exercise(db_url, images(stack), private, stack)
    (out / "summary.json").write_text(json.dumps(result, indent=2))
    print("PASS", flush=True)


if __name__ == "__main__":
    main()
