"""G05 lab only. Archive a Task and a member-shared preview, then restore both.

The fixture candidate changes one data marker on a pinned image. No source
delivery, public route, acceptance, or production credentials participate.
"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

from scripts.hub_virtax_workspace import _check_vm
from server import hub_preview
from server.hub import development, retention
from server.hub.identity import digest, grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_virtax import require


def fixture(lab):
    files = {"value": hashlib.sha256(b"a").hexdigest()}
    return dict(
        repo="Xuefeng-Zhu/relay-lab-northwind-api",
        branch="main",
        base_sha=lab.commit_sha,
        files=files,
        tree_sha256=digest(files),
        image=lab.services["api"]["image"].split("@")[-1],
        diff="--- a/value\n+++ b/value\n@@ -1 +1 @@\n-base\n+a\n",
        migrations=[],
        tests=["Northwind marker and order isolation"],
        services=["api"],
        scope="synthetic-archive-only",
    )


def complete(worker, oid):
    job = worker.tick(oid)
    require(job and job["id"] == oid and job["status"] == "completed", "Unconfirmed archive step")
    return job["receipt"]


def recovered(h, drivers, oid, *, kind="restore"):
    """Lose a real allocation response after the SDK inventory was journalled."""
    applied = []

    def lose(op, guard):
        applied.append(drivers[kind].apply(op, guard))
        raise TimeoutError("Lost restore response")

    sender = Worker(h.database, "archive-sender", {kind: SimpleNamespace(apply=lose)})
    sender.runner = Runner(h.database, seconds=300)
    require(
        sender.tick(oid)["status"] == "held" and len(applied) == 1, "No completed restore to reconcile"
    )
    receipt = Worker(h.database, "archive-replacement", drivers).reconcile(h.pid, oid)
    require(receipt == applied[0], "Restore inventory changed")
    return receipt


def exercise(h, lab, record, summary, challenge, initial, *, wake=False):
    tid = summary["task_id"]
    task_eid = summary["environment_id"]
    task_vm = summary["machine_id"]
    before = summary["before_point"]
    path = h.path + "/tasks/" + tid
    edited = dict(initial, value="a")
    candidate = fixture(lab)
    signature = digest(candidate)

    def check(mid, expected):
        require(lab.guest(mid, "read", challenge) == expected, "Workspace evidence changed")

    def act(name):
        task = h.get(path)
        body = dict(action=name, version=task["version"])
        if name == "share_preview":
            body.update(candidate_id=task["candidate_id"])
        h.post(path + "/actions", body, h.token if name == "archive" else h.dev, key=f"{name}-{tid}")
        return h.get(path)

    def manifest(op, guard):
        guard()
        require(
            op["intent"]["task_id"] == tid
            and op["environment_id"] == task_eid
            and op["intent"]["before_point"] == before,
            "Wrong marker source",
        )
        check(task_vm, edited)
        return dict(
            operation_id=op["id"],
            generation=op["generation"],
            digest=op["digest"],
            external_id="marker-" + signature,
            manifest=candidate,
        )

    def workload(op, mid, guard):
        guard()
        info = op["intent"]
        kind, oid = op["kind"], op["id"]
        require(
            kind in ("qa", "preview")
            and info["point_id"] == before
            and info["task_id"] == tid
            and info["digest"] == signature,
            "Wrong candidate",
        )
        vm = _check_vm(lab, mid, oid, "machine", lab.trial)
        require(vm.on == lab.source.on and mid not in (task_vm, lab.source.id), "Unexpected placement")
        record(kind + "-bound", oid, machine_id=mid)
        # Read proves the same volatile identity, schema, queue, PG, and Redis as
        # before the Task edited the marker. The pinned image needs no migration.
        check(mid, initial)
        guard()
        record(kind + "-install", oid, machine_id=mid)
        require(lab.guest(mid, "write", "a") == {"ok": True}, "Marker not installed")
        check(mid, edited)
        if kind == "preview":
            return dict(
                url="https://review.invalid/" + info["candidate_id"],
                members_only=True,
                digest_candidate=signature,
            )
        # 'advance' performs the guest's actual HTTP POST via web, waits for
        # Worker and rejects a missing or duplicate order. Read back both stores.
        guard()
        record("qa-advance", oid, machine_id=mid)
        require(lab.guest(mid, "advance", "") == {"ok": True}, "QA web request failed")
        orders = [1105, 1106]
        verified = dict(edited, orders=orders, backlog=orders)
        check(mid, verified)
        check(task_vm, edited)
        check(lab.source.id, initial)
        return dict(
            report=dict(
                digest=signature,
                source_point=before,
                original_reproduced=True,
                postgres=True,
                redis=True,
                worker=True,
                page=True,
                migration=not candidate["migrations"],
                tests=True,
                scenario=candidate["scope"],
                observed=digest(verified),
            )
        )

    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    drivers = platform.workspace_drivers(SimpleNamespace(run=workload), None, None)
    drivers["agent"] = SimpleNamespace(apply=manifest, project=development.project)
    worker = Worker(h.database, "lab-archive", drivers)
    worker.runner = Runner(h.database, seconds=300)
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        enable(db, owner, "previews", True, "private archival fixture")
    running = act("approve_plan")
    complete(worker, running["run_id"])
    qa = h.get(path)
    require(qa["status"] == "testing", "Expected independent QA")
    record("qa-dispatch", qa["run_id"], source_id=task_vm, worker=lab.source.on)
    qa_result = complete(worker, qa["run_id"])
    require(qa_result["point_id"] == before and h.get(path)["status"] == "passed", "QA failed")
    review = act("share_preview")
    oid, cid = review["run_id"], review["candidate_id"]
    record("preview-dispatch", oid, source_id=task_vm, worker=lab.source.on)
    result = complete(worker, oid)
    preview_vm = result["external_id"]
    require(
        result["point_id"] == before
        and h.get(path)["status"] == "review"
        and len({task_vm, lab.source.id, qa_result["external_id"], preview_vm}) == 4,
        "Preview did not fork independently",
    )

    def scope(actor):
        with h.database.connect() as db, db.transaction():
            return hub_preview.resolve(db, grant(db, actor, h.pid), "fixed", cid)

    inventory = lab.inventory()
    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(scope, (h.owner, h.user))
    require(
        left == right
        and left.vm_id == preview_vm
        and left.revision == signature
        and inventory == lab.inventory(),
        "Shared candidate binding changed",
    )
    check(left.vm_id, edited)
    record("preview-write", oid, machine_id=left.vm_id)
    require(lab.guest(left.vm_id, "write", "b") == {"ok": True}, "Review marker not written")
    check(right.vm_id, dict(edited, value="b"))
    record("preview-advance", oid, machine_id=right.vm_id)
    require(lab.guest(right.vm_id, "advance", "") == {"ok": True}, "Review order missing")
    reviewed = dict(edited, value="b", orders=[1105, 1106], backlog=[1105, 1106])
    check(left.vm_id, reviewed)
    check(task_vm, edited)
    check(lab.source.id, initial)

    if wake:
        from scripts.hub_virtax_preview import exercise_wake

        result = exercise_wake(
            h,
            lab,
            record,
            drivers,
            worker,
            cid,
            signature,
            left,
            check,
            reviewed,
            lab.client.machine.get(task_vm).on,
        )
        check(task_vm, edited)
        check(lab.source.id, initial)
        require(h.get(path)["status"] == "review", "Review was advanced")
        record("wake-verified", result["job"], **result)
        return result

    envs = {task_eid: (task_vm, edited), left.environment_id: (preview_vm, reviewed)}
    destinations = {
        eid: lab.source.on if mid == task_vm else lab.client.machine.get(task_vm).on
        for eid, (mid, _) in envs.items()
    }
    require(act("archive")["status"] == "abandoned", "Archive not requested")
    with h.database.connect() as db, db.transaction():
        jobs = retention.stage(db, owner, tid)
        require(len(jobs) == 2 and retention.stage(db, owner, tid) == jobs, "Repeated freeze")
    for job in jobs:
        record("freeze-dispatch", job)
        complete(worker, job)
        require(set(inventory["machine"]) == set(lab.inventory()["machine"]), "Early VM release")
    with h.database.connect() as db:
        archives = db.execute("""SELECT * FROM hub_archive WHERE task_id=%s""", (tid,)).fetchall()
        releases = db.execute(
            """SELECT id,environment_id FROM hub_operation
            WHERE project_id=%s AND kind='archive_release' AND intent->>'task_id'=%s""",
            (h.pid, tid),
        ).fetchall()
    require(
        len(archives) == len(releases) == 2
        and {a["environment_id"] for a in archives}
        == set(envs)
        == {r["environment_id"] for r in releases}
        and len({a["point_id"] for a in archives}) == 2
        and all(
            a["status"] == "retained" and a["expires_at"] - a["archived_at"] == timedelta(days=7)
            for a in archives
        ),
        "Missing archive seals",
    )
    snaps = {a["environment_id"]: a["point_id"] for a in archives}
    for release in releases:
        job, eid = release["id"], release["environment_id"]
        record("release-dispatch", job)
        receipt = complete(worker, job)
        require(
            receipt["released"]
            and receipt["point_id"] == snaps[eid]
            and receipt["external_id"] == envs[eid][0],
            "Missing release",
        )
    detached = lab.inventory()
    require(
        set(detached["machine"]) == set(inventory["machine"]) - {task_vm, preview_vm}
        and set(snaps.values()) <= set(detached["point"]),
        "Original VMs still present",
    )
    record("both-detached", job, points=snaps, expires_at=archives[0]["expires_at"].isoformat())

    restored = {}
    for eid, (parent, expected) in envs.items():
        key = "restore-" + eid
        body = dict(environment_id=eid)
        job = h.post(path + "/restore", body, h.dev, key=key)["id"]
        require(h.post(path + "/restore", body, h.dev, key=key) == {"id": job}, "Restore repeated")
        prior = record("restore-dispatch", job, source_id=parent, worker=destinations[eid])
        receipt = recovered(h, drivers, job)
        replacement = receipt["external_id"]
        current = record("restore-bound", job, machine_id=replacement, worker=destinations[eid])
        require(
            receipt["point_id"] == snaps[eid]
            and replacement not in inventory["machine"]
            and set(current["machine"]) == set(prior["machine"]) | {replacement}
            and current["point"] == prior["point"],
            "Restored allocation changed",
        )
        _check_vm(lab, replacement, job, "machine", lab.trial)
        check(replacement, expected)
        restored[eid] = replacement
    for eid, mid in restored.items():
        check(mid, envs[eid][1])
    check(lab.source.id, initial)
    require(h.get(path)["status"] == "abandoned", "Original Task changed")
    result = dict(
        task_id=tid,
        points=snaps,
        restored=restored,
        source_released=True,
        expires_at=archives[0]["expires_at"].isoformat(),
        sample_only=True,
    )
    record("archives-verified", job, **result)
    return result
