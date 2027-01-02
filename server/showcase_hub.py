"""A guest's Hub projection. External systems are never contacted or executed."""

from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException

from .hub import models

GATES = {"accept": "task", "approve_deployment": "deployment", "approve_compensation": "compensation"}
COLLECTIONS = ("services", "tasks", "environments", "deployments", "incidents")
WORKSPACE = {"id": "atlas", "name": "Atlas", "role": "owner"}


def require(ok, message="This record changed. Refresh before trying again."):
    if not ok:
        raise HTTPException(409, message)


def stamp():
    return datetime.now(timezone.utc).strftime("%H:%M:%S UTC")


def new_id(prefix):
    return prefix + "_" + uuid4().hex[:14]


def log(item, message):
    item["updated_at"] = stamp()
    item.setdefault("events", []).insert(0, dict(timestamp=item["updated_at"], message=message))
    del item["events"][24:]


def environment(key, name, kind, source, version=1):
    return dict(id=key, name=name, kind=kind, source_ref=source, version=version, status="ready")


def project(pid, name):
    return dict(
        id=pid,
        name=name,
        role="owner",
        workspace_id="atlas",
        base_status="ready",
        base_version=1,
        monitoring=True,
        services=[],
        tasks=[],
        deployments=[],
        incidents=[],
        environments=[
            environment("prod", "Production", "production", "Main"),
            environment("base", "Development Base", "base", "Synthetic seed"),
        ],
    )


def service(key, data):
    return dict(
        data,
        id=key,
        version=1,
        status="healthy",
        health="healthy",
        updated_at=stamp(),
        build_status="Ready · replay",
        environment_id="prod",
        dependencies=[],
    )


def seed():
    p = project("northwind", "Northwind Orders")
    observed = int(datetime.now(timezone.utc).timestamp())
    p["environments"][0]["snapshot"] = dict(
        mode="incident",
        reason=None,
        observed_at=observed,
        interval_seconds=None,
        planned=0,
        covered=0,
        gaps=[],
        gap_count=0,
        stale=False,
    )
    for key, name, deps in [
        ("web", "web", ["api"]),
        ("api", "api", ["pg", "redis"]),
        ("worker", "worker", ["api", "redis"]),
        ("cron", "cron", ["api"]),
        ("pg", "PostgreSQL", []),
        ("redis", "Redis", []),
    ]:
        kind = {"pg": "postgres", "redis": "redis"}.get(key, "app")
        source = (
            dict(type="github", repo="northwind/" + key, branch="main", path=".")
            if kind == "app"
            else dict(type="managed", mode="strict" if key == "pg" else "persistent")
        )
        s = service(key, dict(name=name, kind=kind, source=source))
        s["dependencies"] = [dict(service_id=d, kind="declared") for d in deps]
        s["telemetry"] = dict(
            latest_at=observed,
            status="current",
            logs=2,
            spans=3,
            traces=1,
            recovery_indexes=int(kind != "app"),
            recovery_status="current" if kind != "app" else "missing",
        )
        if kind == "app":
            s["config"] = dict(health_path="/health", port=8080)
            s["endpoint"] = key + ".northwind.internal"
        if key == "api":
            s["version"] = 3
        p["services"].append(s)
    p["deployments"].append(
        dict(
            id="initial",
            name="Northwind · initial release",
            version=1,
            service_id="api",
            service_name="api",
            environment_id="prod",
            status="deployed",
            revision_id="v3",
            evidence=["Six services passed their health checks in the sample environment."],
        )
    )
    return {"projects": [p], "receipts": {}}


def review_id(item):
    return f"review_{item['id']}_{item['version']}"


def directory(state):
    reviews = []
    projects = []
    for p in state["projects"]:
        projects.append({k: v for k, v in p.items() if k not in COLLECTIONS})
        for section in ("tasks", "incidents", "deployments"):
            for item in p[section]:
                for action in item.get("actions", []):
                    if action not in GATES:
                        continue
                    href = f"#/p/{p['id']}/{section}/{item['id']}"
                    reviews.append(
                        dict(
                            id=review_id(item),
                            project_id=p["id"],
                            target_id=item["id"],
                            kind=GATES[action],
                            version=item["version"],
                            title=item["name"],
                            status="pending",
                            href=href + ("?env=prod" if section == "deployments" else ""),
                        )
                    )
    return dict(
        user=dict(id="guest", name="Demo guest"),
        workspaces=[WORKSPACE],
        projects=projects,
        reviews=reviews,
    )


def find(items, key):
    for item in items:
        if item["id"] == key:
            return item
    raise HTTPException(404, "Record unavailable in this workspace.")


def read(p, section, key=None, env="prod", logs=False):
    if section == "history":
        return {"items": []}
    if section not in COLLECTIONS:
        raise HTTPException(404)
    items = p[section]
    if section in ("services", "deployments"):
        target = find(p["environments"], env)
        require(
            target["kind"] != "investigation",
            "Investigation is isolated. Open its incident to review evidence.",
        )
        if section == "services":
            items = [
                dict(
                    s, environment_id=env, version=target.get("versions", {}).get(s["id"], s["version"])
                )
                for s in items
            ]
        else:
            items = [s for s in items if s["environment_id"] == env]
    if logs:
        if section != "services":
            raise HTTPException(404)
        s = find(items, key)
        if s["status"] == "pending":
            return dict(service_id=key, environment_id=env, items=[])
        return dict(
            service_id=key,
            environment_id=env,
            items=[
                dict(timestamp=s["updated_at"], version=s["version"], message=message)
                for message in [f"Replay · {s['name']} ready in {target['name']}", "Health check passed"]
            ],
        )
    if key:
        return find(items, key)
    return dict(items=items, monitoring=True, environment_id=env)


def workflow(*steps):
    return {
        "steps": {
            name: dict(kind="approval", name=name, after=list(steps[i - 1 : i]) if i else [])
            for i, name in enumerate(steps)
        }
    }


def task(p, s, name, description, repair=False):
    key = new_id("task")
    env = environment(key, name, "task", "Development Base")
    env["versions"] = {x["id"]: x["version"] for x in p["services"]}
    p["environments"].append(env)
    t = dict(
        id=key,
        name=name,
        description=description,
        service_id=s["id"],
        service_name=s["name"],
        environment_id=key,
        environment_name=name,
        version=1,
        status="planning",
        base_version=p["base_version"],
        branch_id="relay/" + key,
        repair=repair,
        actions=["approve_plan", "steer", "archive"],
        candidates=[],
        plan=description
        + "\n\nInspect "
        + s["name"]
        + ", update the handler and verify the replay in QA and Preview.",
    )
    log(t, "Forked Development Base for planning · replay")
    p["tasks"].insert(0, t)
    return t


def candidate(t, run):
    repair = t["repair"]
    diff = (
        "- enqueue(order, 2)\n+ enqueue(order, 1)"
        if repair
        else '+ shipped = sum(state == "shipped" for _, state in rows)\n+ response["shipped_count"] = shipped'
    )
    cid = new_id("build")
    digest = sha256((t["plan"] + diff + cid).encode()).hexdigest()
    qa = dict(
        state="passed",
        service_version=t["base_version"],
        source_point="demo-" + t["environment_id"],
        checks={
            k: True
            for k in ("original_reproduced", "postgres", "redis", "worker", "page", "migration", "tests")
        },
    )
    build = dict(
        id=cid,
        version=len(t["candidates"]) + 1,
        digest=digest,
        diff=diff,
        status="passed",
        qa=qa,
        reason="Sample repair · replay" if repair else "Sample feature · shipped count replay",
        tests=["Order 7101 ships once", "Order 7102 ships once"]
        if repair
        else ["GET /orders returns shipped_count", "Empty orders return zero"],
    )
    t["candidates"].insert(0, build)
    t.update(
        run_id=run,
        candidate_id=cid,
        status="review",
        live_preview="sample",
        actions=["accept", "share_preview", "revise", "suspend", "archive"],
    )
    if t["repair"]:
        t["actions"].remove("archive")
    log(t, "Independent QA and Preview checks passed · replay")


class Journey:
    def __init__(self, engine, db, tenant, proof):
        self.engine, self.db, self.tenant, self.proof = engine, db, tenant, proof

    def start(self, *steps):
        return self.engine.start(self.tenant, new_id("run"), workflow(*steps), db=self.db)

    def build(self, t):
        require(len(t["candidates"]) < 6, "Build limit reached. Reset the demo to start again.")
        candidate(t, self.start("accept", "open_pr", "check_pr", "approve_deployment"))

    def write(self, state, path, body):
        if path == ["compute"]:
            return configure(state, body)
        if path == ["projects"]:
            data = models.Project(**body)
            require(
                data.workspace_id == "atlas" and len(state["projects"]) < 4,
                "Choose Atlas and use up to four demo projects.",
            )
            p = project(new_id("project"), data.name)
            state["projects"].append(p)
            return p["id"]
        if len(path) < 3 or path[0] != "projects":
            raise HTTPException(404)
        p = find(state["projects"], path[1])
        section = path[2]
        if path[2:] == ["services"]:
            data = models.Service(**body).model_dump(exclude_none=True)
            require(
                len(p["services"]) < 12
                and not any(s["name"].lower() == data["name"].lower() for s in p["services"]),
                "Choose a unique service name. Demo projects support up to 12 services.",
            )
            s = service(new_id("svc"), data)
            s.update(
                version=0,
                status="pending",
                health="pending",
                reason="Approve the first release in Reviews.",
            )
            p["services"].append(s)
            p["deployments"].insert(
                0,
                dict(
                    id=new_id("dep"),
                    name="Deploy " + s["name"],
                    version=1,
                    environment_id="prod",
                    service_id=s["id"],
                    service_name=s["name"],
                    status="pending",
                    run_id=self.start("approve_deployment"),
                    actions=["approve_deployment"],
                    revision_id="v1",
                    from_version="0",
                    source_ref=s["source"].get("repo") or s["source"].get("image") or s["kind"],
                    evidence=[
                        "Service registered in the guest workspace.",
                        "No external sources or credentials are used.",
                    ],
                ),
            )
            return s["id"]
        if path[2:] == ["tasks"]:
            data = models.Task(**body)
            s = find(p["services"], data.service_id)
            require(
                s["source"]["type"] == "github" and len(p["tasks"]) < 12,
                "Select a repository service with available task capacity.",
            )
            require(
                not any(
                    d["service_id"] == s["id"] and d["status"] == "pending" for d in p["deployments"]
                ),
                "Approve the pending release first.",
            )
            require(
                not any(
                    t["service_id"] == s["id"] and t["status"] not in ("completed", "cancelled")
                    for t in p["tasks"]
                ),
                "Complete the open task on this service first.",
            )
            t = task(p, s, data.name, data.description)
            ready = [pool for pool in compute(state)["pools"] if pool["status"] == "ready"]
            if ready:
                log(
                    t, "Simulated placement · " + ready[0]["name"] + " / " + ready[0]["nodes"][0]["name"]
                )
            return t["id"]
        if len(path) == 6 and path[2:4] == ["preview", "fixed"] and path[-1] == "comments":
            c = find([c for t in p["tasks"] for c in t["candidates"]], path[4])
            msg = body.get("message")
            require(
                c.get("shared")
                and body.get("digest") == c["digest"]
                and body.get("version") == c["version"]
            )
            require(
                isinstance(msg, str)
                and 0 < len(msg.strip()) <= 2000
                and len(c.get("comments", [])) < 10,
                "Check the feedback or start a new build.",
            )
            c.setdefault("comments", []).append(dict(name="Demo guest", timestamp=stamp(), message=msg))
            return c["id"]
        if (
            section not in ("tasks", "incidents", "deployments")
            or len(path) != 5
            or path[-1] != "actions"
        ):
            raise HTTPException(404)
        item = find(p[section], path[3])
        data = models.Action(**body)
        a = data.action
        require(a in item.get("actions", []) and data.version == item["version"])
        if a in GATES:
            require(data.review_id == review_id(item))
        if section == "deployments":
            require(data.environment_id == "prod")
        if a in ("share_preview", "accept", "open_pr"):
            require(data.candidate_id == item["candidate_id"])
        if a in (*GATES, "open_pr", "check_pr", "close"):
            self.engine.approve(self.tenant, item["run_id"], a, a, "guest", True, db=self.db)
        item["version"] += 1
        if section == "tasks":
            self.change_task(p, item, data)
        elif section == "deployments":
            self.deploy(p, item)
        elif a == "approve_compensation":
            item.update(
                status="resolved",
                recovery="healthy",
                compensation_status="completed",
                reason="18 orders verified",
                actions=["close"],
            )
            log(item, "16 delayed orders requeued · 18 shipped in replay")
        else:
            item.update(status="closed", actions=[], resolved=True)
            log(item, "Incident closed after reconciliation")
        return item["id"]

    def change_task(self, p, t, data):
        a = data.action
        require(not (t["repair"] and a == "archive"), "The incident repair cannot be abandoned.")
        if a == "steer":
            require(
                data.message and data.message.strip() and len(t["plan"]) + len(data.message) <= 7000,
                "Enter a shorter instruction.",
            )
            t["plan"] += "\n" + data.message.strip()
            log(t, "Plan updated from your instruction")
        elif a == "approve_plan":
            self.build(t)
        elif a == "share_preview":
            c = t["candidates"][0]
            c.update(shared=True, preview="sample")
            t["actions"].remove(a)
            p["environments"].append(
                dict(
                    environment(c["id"], "Preview · " + t["name"], "preview", c["digest"][:12]),
                    versions=find(p["environments"], t["id"])["versions"],
                )
            )
            log(t, "Pinned preview to this build")
        elif a == "accept":
            t.update(status="accepted", actions=["open_pr"])
            log(t, "Candidate accepted by guest")
        elif a == "open_pr":
            t.update(status="pr_open", actions=["check_pr"], pr_status="Pull request open · replay")
            log(t, "Opened a simulated pull request")
        elif a == "check_pr":
            t.update(status="completed", actions=[], pr_status="Integration passed · merged in replay")
            s = find(p["services"], t["service_id"])
            d = dict(
                id=new_id("dep"),
                name="Deploy " + t["name"],
                version=1,
                status="pending",
                environment_id="prod",
                service_id=s["id"],
                service_name=s["name"],
                run_id=t["run_id"],
                task=t["id"],
                from_version=str(s["version"]),
                revision_id="v" + str(s["version"] + 1),
                source_ref=t["candidates"][0]["digest"],
                evidence=[
                    "Integration passed against Development Base · replay",
                    "Awaiting production approval",
                ],
                actions=["approve_deployment"],
            )
            p["deployments"].insert(0, d)
            t["next_deployment"] = d["id"]
            log(t, "Deployment ready in Reviews")
        elif a == "suspend":
            t["resume_actions"] = t["actions"]
            t.update(status="suspended", actions=["resume"])
            find(p["environments"], t["id"])["status"] = "suspended"
        elif a == "resume":
            t.update(status="review", actions=t.pop("resume_actions"))
            find(p["environments"], t["id"])["status"] = "ready"
        elif a in ("archive", "revise"):
            if t.get("run_id"):
                self.engine.stop(self.tenant, t.pop("run_id"), a, db=self.db)
            if a == "archive":
                t.update(status="cancelled", actions=[])
                find(p["environments"], t["id"])["status"] = "archived"
            else:
                t.pop("candidate_id", None)
                t.pop("live_preview", None)
                t.update(
                    status="planning",
                    actions=["steer", "approve_plan"] + ([] if t["repair"] else ["archive"]),
                )
            log(t, "Task archived" if a == "archive" else "Returned to plan review")

    def deploy(self, p, d):
        s = find(p["services"], d["service_id"])
        require(str(s["version"]) == d["from_version"], "A newer release is already deployed.")
        s["version"] += 1
        s.update(health="healthy", status="healthy")
        s.pop("reason", None)
        s["updated_at"] = stamp()
        p["base_version"] += 1
        find(p["environments"], "prod")["version"] += 1
        find(p["environments"], "base")["version"] = p["base_version"]
        d.update(status="deployed", actions=[])
        d["evidence"][-1] = "Production health checks passed · replay"
        log(d, "Release approved and deployed in the sample workspace")
        if "task" not in d:
            return
        t = find(p["tasks"], d["task"])
        if p["id"] == "northwind" and s["id"] == "api" and (t["repair"] or not p["incidents"]):
            d["next_incident"] = "shipments"
        if t["repair"]:
            i = find(p["incidents"], "shipments")
            i.update(
                version=i["version"] + 1,
                recovery="healthy",
                production_version=str(s["version"]),
                status="recovered",
                compensation_status="pending",
                actions=["approve_compensation"],
                run_id=self.start("approve_compensation", "close"),
            )
            log(i, "New orders ship again. Review the 16 delayed orders separately.")
        elif p["id"] == "northwind" and not p["incidents"] and s["id"] == "api":
            api = find(p["services"], "api")
            fix = task(
                p,
                api,
                "Restore shipment compatibility",
                "Use queue format 1 and test both control orders.",
                True,
            )
            self.build(fix)
            p["environments"].append(
                environment("investigation", "Shipment investigation", "investigation", "Incident Point")
            )
            proof = self.proof
            i = dict(
                id="shipments",
                name="Express orders missing shipments",
                status="investigating",
                severity="P1",
                version=1,
                service_id="api",
                service_name="api",
                environment_id="investigation",
                environment_name="Shipment investigation",
                recovery="degraded",
                incident_version=str(api["version"]),
                production_version=str(api["version"]),
                compensation_count=16,
                compensation_status="blocked",
                linked_task=fix["id"],
                actions=[],
                reason="16 express orders delayed despite passing health checks",
                evidence=[
                    "Shipment monitor detected a queue format mismatch · replay",
                    "Separate archived Virtax trial · Point restored from worker-1 to worker-0",
                    f"Order 1105 · PostgreSQL {proof['postgres']} · Redis {proof['redis']} · memory marker {proof['marker']}",
                    "Prepared repair passed QA and Preview · replay",
                ],
            )
            log(i, "Investigation forked and repair ready for review · replay")
            p["incidents"].append(i)
            log(d, "Shipment monitor opened a P1 incident")


def compute(state):
    catalog = []
    pools = []
    for key, name, count in [("cluster", "Virtax cluster", 2), ("linux", "Linux host", 1)]:
        nodes = [
            dict(
                id=f"{key}-{n}",
                name=f"worker-{n}" if count == 2 else "linux-0",
                arch="x86_64",
                cpu=4,
                memory_mib=16384,
            )
            for n in range(count)
        ]
        catalog.append(
            dict(
                id=key,
                name=name,
                version="Sample",
                kind="cluster" if count == 2 else "host",
                compatible=True,
                nodes=nodes,
                capabilities=["Point", "Fork", "Restore"],
                checks=[
                    dict(label="Virtualization", ok=True, detail="KVM · simulated"),
                    dict(label="Storage", ok=True, detail="Shared Point storage · simulated"),
                ],
            )
        )
        saved = state.get("pools", {}).get(key)
        if saved:
            selected = [
                dict(n, capacity=2, used=0, active_run_id=None)
                for n in nodes
                if n["id"] in saved["nodes"]
            ]
            pools.append(
                dict(
                    saved,
                    id=key,
                    name=name,
                    nodes=selected,
                    capacity=2 * len(selected),
                    used=0,
                    active_jobs=0,
                )
            )
    return dict(
        tenant="atlas",
        role="owner",
        profile="atlas-owner",
        simulated=True,
        operator_enabled=state.get("operator", False),
        catalog=catalog,
        pools=pools,
    )


def configure(state, data):
    if type(data.get("operator_enabled")) is bool:
        state["operator"] = data["operator_enabled"]
        return "operator"
    key = data.get("pool_id")
    target = find(compute(state)["catalog"], key)
    pools = state.setdefault("pools", {})
    current = pools.get(key, dict(generation=0, status="unlinked"))
    require(data.get("generation") == current["generation"])
    action = data.get("action")
    if action == "link":
        nodes = data.get("nodes")
        require(
            current["status"] == "unlinked"
            and isinstance(nodes, list)
            and 0 < len(nodes) <= len(target["nodes"])
        )
        require(
            all(isinstance(n, str) and find(target["nodes"], n) for n in nodes)
            and len(set(nodes)) == len(nodes)
        )
        current.update(nodes=nodes, status="ready")
    else:
        transitions = {
            "disconnect": "disconnected",
            "stale": "stale",
            "reconnect": "ready",
            "unlink": "unlinked",
        }
        require(current["status"] != "unlinked" and isinstance(action, str) and action in transitions)
        current["status"] = transitions[action]
    current.update(generation=current["generation"] + 1, last_seen=stamp())
    pools[key] = current
    return key
