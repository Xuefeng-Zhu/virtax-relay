"""A real Hub repair on disposable Northwind VMs, ending at private candidate review."""

import re
import secrets
from contextlib import closing
from types import SimpleNamespace

from scripts import hub_repair_policy as policy
from scripts.hub_orders import commit_fixture
from scripts.hub_virtax_install import committed_producer
from scripts.hub_virtax_workspace import _check_vm, _plan_worker
from server import hub_preview
from server.hub import base, reproduction
from server.hub.editors import Editors
from server.hub.git_source import LocalSource
from server.hub.identity import digest, grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable
from server.hub.orchestrator import Controller
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub.workspace import tree_digest
from server.hub_build import source_for
from server.hub_virtax import require


def checkout(fixture, root):
    # Read only the pinned, synthetic API repository. Never source these files
    # from the investigation, its transcript or the disposable writer.
    files = {}
    for name in ("api.py", "cron.py"):
        path = fixture / name
        require(
            path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4096,
            "Source unavailable",
        )
        files[name] = path.read_bytes()
    files["cron.py"] = committed_producer(files["cron.py"].decode()).encode()
    require(tree_digest(files) == policy.CASE_TREES["original"], "Unpinned source")
    repo = root / "source"
    repo.mkdir(mode=0o700)
    for name, data in files.items():
        (repo / name).write_bytes(data)
    return repo, commit_fixture(repo, "api"), files


def dispatch(h, kind, driver, oid):
    worker = Worker(h.database, "incident-handoff", {kind: driver})
    worker.runner = Runner(h.database, seconds=300)
    result = worker.tick(oid)
    require(
        result and result["id"] == oid and result["status"] == "completed",
        "Unconfirmed handoff operation",
    )
    return result["receipt"]


def authorize(h, iid, diagnosis, authorization, observed, replay):
    with closing(
        Controller(h.database, h.owner, h.pid, {}, worker_id="case-policy", telemetry=None)
    ) as controller:
        evidence = diagnosis["diagnostics"]["evidence_digest"]
        prepare = policy.prepare(
            controller.investigation(iid, evidence),
            project_id=h.pid,
            incident_id=iid,
            service_id=h.sid,
            version=policy.incident_version(h.pid),
            evidence_digest=evidence,
            authorization=authorization,
            receipt=observed,
            tree=policy.CASE_TREES["original"],
            image=observed["image"],
        )

        def scoped(pid, case):
            proof = prepare(pid, case)
            if proof:
                return dict(proof, reproduction_id=replay, observation_digest=digest(observed))

        controller.repair_policy = scoped
        # Run just the policy lane. Recovery, notifications and release are
        # intentionally absent from this private handoff exercise.
        controller._repairs()
        controller._repairs()
        require(not controller.errors, "Repair policy declined")
    with h.database.connect() as db:
        rows = db.execute(
            """SELECT t.id,t.description,r.case_digest FROM hub_repair r
            JOIN hub_incident i ON i.id=r.incident_id AND i.linked_task=r.task_id
            JOIN hub_task t ON t.id=r.task_id AND t.project_id=i.project_id
            WHERE i.id=%s AND i.project_id=%s AND r.evidence_digest=%s""",
            (iid, h.pid, evidence),
        ).fetchall()
        require(
            len(rows) == 1
            and rows[0]["case_digest"] == policy.CASE
            and rows[0]["description"] == f"Regression case {policy.CASE} for {iid}",
            "Missing sanitized repair",
        )
        return rows[0]["id"]


def handoff(h, lab, *, incident_id, diagnosis, root, fixture, proposal):
    require(
        lab.state.get("repair_trial") is True and re.fullmatch(rb"\(order, 1\),\n?", proposal),
        "Unexpected repair input",
    )
    repo, lab.commit_sha, files = checkout(fixture, root)
    source = source_for("api", h.pid, 1, 1)
    authorization = dict(
        project_id=h.pid,
        source=source,
        installation_id=1,
        generation=1,
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
        active=True,
        write_repo_id=source["repo_id"],
    )
    mirror = LocalSource(
        {(h.pid, source["repo_id"], source["repo"]): repo}, base.revision_reader(h.database)
    )

    def record(event, oid, **values):
        lab.record(event, dict(operation_id=oid, project_id=h.pid, inventory=lab.inventory(), **values))

    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        init = base.initialize(db, owner, h.sid, lab.commit_sha)
    record("base-dispatch", init)
    lab.bind(init)
    primary = lab.source.id
    record("base-bound", init, machine_id=primary)
    challenge = secrets.token_hex(32)
    clean = lab.guest(primary, "read", challenge)
    require(
        clean["orders"] == clean["backlog"] == []
        and clean["value"] == "base"
        and clean["sync"] is False
        and primary != diagnosis["external_id"],
        "Dirty Base",
    )
    job = _plan_worker(h, lab, init, primary, challenge, clean, drop=False).tick(init)
    require(job and job["status"] == "completed", "Base publication failed")
    base_point = job["receipt"]["point_id"]
    require(base_point != diagnosis["point_id"], "Incident Point used as Base")
    record("base-complete", init, machine_id=primary, point_id=base_point)
    with h.database.connect() as db, db.transaction():
        for feature in ("tasks", "previews"):
            enable(db, owner, feature, True, "private repair drill")
        replay = reproduction.queue(
            db, owner, incident_id, h.sid, diagnosis["diagnostics"]["evidence_digest"], policy.CASE
        )

    used = {primary, diagnosis["external_id"]}
    results = lab.state["outcomes"] = {}

    def empty(mid):
        require(lab.guest(mid, "read", challenge) == clean, "Dirty or unrelated guest")

    def workload(op, mid, guard):
        guard()
        oid = op["id"]
        info = op["intent"]
        kind = "reproduction" if oid == replay else op["kind"]
        require(
            kind in ("reproduction", "fork", "qa", "preview")
            and mid not in used
            and kind not in results,
            "Reused guest",
        )
        used.add(mid)
        vm = _check_vm(lab, mid, oid, "machine", lab.trial)
        require((vm.on == lab.source.on) == (kind in ("qa", "preview")), "Wrong guest placement")
        if kind == "fork":
            require(
                info["read_only"] is True and info["point_id"] == base_point and info["task_id"] == tid,
                "Unapproved planning",
            )
            empty(mid)
            return dict(plan=policy.PLAN, writes=0, exploration=["api.py", "cron.py", "worker v17"])
        fixed = kind != "reproduction"
        if fixed:
            require(
                info["task_id"] == tid and info["digest"] == signature and info["point_id"] == before,
                "Candidate changed",
            )
        else:
            require(
                info["point_id"] == base_point and info["digest"] == policy.CASE, "Stale reproduction"
            )
        record(kind + "-bound", oid, machine_id=mid, point_id=info["point_id"])
        empty(mid)
        guard()
        variant = "fixed" if fixed else "original"
        build = lab.issue(mid, "build", variant)
        require(
            build["tree"] == policy.CASE_TREES[variant]
            and (not fixed or build["image"] == manifest["image"]),
            "Unexpected guest build",
        )
        guard()
        outcome = lab.issue(mid, "exercise", variant)
        observed = policy.check_run(outcome, fixed=fixed, **build)
        empty(primary)
        if fixed:
            empty(task)
        guard()
        results[kind] = outcome
        lab.save("confirmed-" + kind)
        if kind == "preview":
            return dict(
                url="https://review.invalid/" + info["candidate_id"],
                members_only=True,
                digest_candidate=signature,
            )
        return dict(
            report=dict(
                digest=info["digest"],
                source_point=info["point_id"],
                original_reproduced=True,
                postgres=True,
                redis=True,
                worker=True,
                page=True,
                migration=True,
                tests=True,
                observed=observed,
                case=policy.CASE,
                reproduction=digest(results["reproduction"]),
            )
        )

    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    drivers = platform.workspace_drivers(SimpleNamespace(run=workload), None, None)

    record("reproduction-dispatch", replay, point_id=base_point)
    receipt = dispatch(h, "reproduce", drivers["reproduce"], replay)
    lab.stop_guest(receipt["external_id"], replay)

    tid = authorize(h, incident_id, diagnosis, authorization, results["reproduction"], replay)
    path = h.path + "/tasks/" + tid
    pending = h.get(path)
    require(pending["status"] == "planning", "Repair did not enter planning")
    oid = pending["run_id"]
    record("task-dispatch", oid, task_id=tid, point_id=base_point)
    planned = dispatch(h, "fork", drivers["fork"], oid)
    task, before = planned["external_id"], planned["before_point"]
    require(before not in (base_point, diagnosis["point_id"]), "Missing Task Point")
    record("task-reconciled", oid, machine_id=task, point_id=before)
    running = h.get(path)
    require(running["status"] == "running" and "steer" in running["actions"], "Unexpected approval")
    empty(task)

    class Model:
        def in_scope(self, text):
            return False  # a changed instruction requires a new decision

        def propose(self, plan, original, instructions):
            require(plan == policy.PLAN and original == files and not instructions, "Unapproved change")
            old = b'(order, 2 if version == 42 and request["shipping"] == "express" else 1),'
            require(original["api.py"].count(old) == 1, "Unexpected producer")
            return {"api.py": original["api.py"].replace(old, proposal.strip())}

    def build(op, updated):
        require(
            op["intent"]["task_id"] == tid
            and op["intent"]["before_point"] == before
            and op["intent"]["repair_id"] == incident_id
            and tree_digest(updated) == policy.CASE_TREES["fixed"],
            "Unbound edit",
        )
        result = lab.issue(task, "build", "fixed")
        require(
            result["tree"] == tree_digest(updated)
            and result["image"] != results["reproduction"]["image"],
            "Mismatch between checkout and image",
        )
        return dict(
            tree_sha256=result["tree"],
            image=result["image"],
            services=["api"],
            migrations=[],
            tests=["express", "standard", "duplicate", "worker-retry", "order-page"],
        )

    checkouts = root / "checkouts"
    checkouts.mkdir(mode=0o700)
    editor = Editors(
        h.database,
        checkouts,
        source_reader=mirror,
        model_reader=lambda _: Model(),
        build=build,
        grant_reader=lambda _: authorization,
    )
    edited = dispatch(h, "agent", editor, running["run_id"])
    manifest = edited["manifest"]
    signature = digest(manifest)
    require(
        manifest["base_sha"] == lab.commit_sha
        and manifest["tree_sha256"] == policy.CASE_TREES["fixed"]
        and manifest["repo"] == source["repo"]
        and manifest["services"] == ["api"]
        and not manifest["migrations"],
        "Unverified patch",
    )
    for kind, state in (("qa", "testing"), ("preview", "preparing_preview")):
        current = h.get(path)
        require(
            current["status"] == state and current["candidates"][0]["digest"] == signature,
            "Unexpected repair state",
        )
        oid = current["run_id"]
        record(kind + "-dispatch", oid, source_id=task, point_id=before)
        receipt = dispatch(h, kind, drivers[kind], oid)
        require(receipt["point_id"] == before, "Wrong source Point")
        if kind == "qa":
            lab.stop_guest(receipt["external_id"], oid)

    reviewed = h.get(path)
    candidate = reviewed["candidate_id"]
    require(
        reviewed["status"] == "review"
        and reviewed["candidates"][0]["qa"]["state"] == "passed"
        and len(h.get(h.path + "/tasks")["items"]) == 1
        and len(h.get("")["reviews"]) == 1,
        "No private review",
    )
    with h.database.connect() as db, db.transaction():
        for actor in (h.owner, h.user):
            scope = hub_preview.resolve(db, grant(db, actor, h.pid), "fixed", candidate)
            require(
                scope.vm_id == receipt["external_id"] and scope.revision == signature,
                "Preview not shared",
            )
        require(
            not db.execute(
                """SELECT 1 FROM hub_operation WHERE project_id=%s
            AND kind IN ('deliver','deploy','compensate','recover')""",
                (h.pid,),
            ).fetchone(),
            "Unexpected release effect",
        )
    result = dict(
        task_id=tid,
        candidate_id=candidate,
        incident_id=incident_id,
        case=policy.CASE,
        incident_point=diagnosis["point_id"],
        base_point=base_point,
        before_point=before,
        commit=lab.commit_sha,
        signature=signature,
        image=manifest["image"],
        patch=digest(manifest["diff"]),
        status=reviewed["status"],
    )
    lab.state["repair_result"] = result
    record("review-verified", oid, machine_id=receipt["external_id"], task_id=tid)
    print("Repair ready for human review", tid, flush=True)
    return result
