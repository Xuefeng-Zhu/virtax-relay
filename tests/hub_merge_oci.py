"""Opt-in O02 lab. Local Git merge, simulated GitHub, PostgreSQL and real Docker.
Use pytest tests/hub_merge_oci.py explicitly. No cloud publishing or production changes.
"""

import hashlib
import json
import os
import secrets
import tempfile
from contextlib import ExitStack
from pathlib import Path

import pytest
from hub_registry_oci import private_registry
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_github import BASE
from test_hub_github import api as api
from test_hub_launch import approve, evidence, plan
from test_hub_launch import invoke as invoke
from test_hub_merge_build import dispatch, merge, report

from scripts.hub_build import PINS, lab_sources
from scripts.hub_controller_lab import inventory
from scripts.hub_host import seed
from scripts.hub_host_docker import wait
from scripts.hub_host_oci import BuiltHost, load
from scripts.hub_orders import CONTROL, ORDERS, PROJECT, Stack, build, run, source_repo
from scripts.hub_repair_lab import (
    check_internal,
    check_receipts,
    check_snapshot,
    dead_letters,
    probe,
    repair,
    settle,
    source_sha,
)
from scripts.hub_virtax_install import COMMITTED_CRON, W1_CRON, committed_producer
from server.hub import lifecycle, merge_build, sources
from server.hub.app_source import AppSource
from server.hub.identity import digest
from server.hub.runtime import Hosting
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision, tree_digest
from server.hub_build_local import FILES, Builder
from server.hub_github import blob_id
from server.hub_host import HostingError
from server.hub_registry import RegistryBuilder


def history(root):
    repo = root / "api"
    assert source_repo("api", root) == PINS["api"]
    env = dict(
        PATH=os.environ["PATH"],
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_DATE="2024-01-02T00:00:00+0000",
        GIT_COMMITTER_DATE="2024-01-02T00:00:00+0000",
    )

    def git(*args):
        return run(
            "git",
            "-c",
            "user.name=Relay Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
            cwd=repo,
            env=env,
        )

    def snapshot():
        return git("rev-parse", "HEAD"), {name: (repo / name).read_bytes() for name in FILES["api"]}

    # Keep W1 reproducible. Use the Virtax trial's post-commit producer in all four
    # local builds so a worker cannot consume a job before its queued state is visible.
    cron = repo / "cron.py"
    assert hashlib.sha256(cron.read_bytes()).hexdigest() == W1_CRON
    cron.write_text(committed_producer(cron.read_text()))
    assert hashlib.sha256(cron.read_bytes()).hexdigest() == COMMITTED_CRON
    git("commit", "-qam", "Publish fixture jobs after committing queued orders")
    assert git("rev-parse", "HEAD^") == PINS["api"]
    path = repo / "api.py"
    old = snapshot()
    git("switch", "-q", "-c", "repair")
    path.write_text(repair(path.read_text()))
    git("commit", "-qam", "Restore compatible express payload")
    candidate = snapshot()
    git("switch", "-q", "main")
    path.write_bytes(b"# unrelated mainline change\n" + path.read_bytes())
    git("commit", "-qam", "Update source comment")
    main = snapshot()
    git("merge", "-q", "--no-ff", "repair", "-m", "Merge the accepted repair")
    merged = snapshot()
    assert git("show", "-s", "--format=%P", merged[0]).split() == [main[0], candidate[0]]
    path.write_bytes(path.read_bytes() + b"\n# later unrelated change\n")
    git("commit", "-qam", "Advance branch after merge")
    later = snapshot()
    return dict(fault=old, main=main, candidate=candidate, merged=merged, later=later)


def check_producer(container):
    observed = run("docker", "exec", container, "sha256sum", "/app/cron.py")
    assert observed.split()[0] == COMMITTED_CRON
    return COMMITTED_CRON


def seed_git(api, sha, files, parents=()):
    entries = {}
    for name, raw in files.items():
        oid = blob_id(raw)
        api.files[oid] = raw
        entries[name] = ("100644", oid)
    api.seed(sha, entries, parents)


def launch(h, invoke, root, cleanup, compiler, images, baseline, fault_id):
    """Launch the faulty release with a separate operator gate in a disposable project."""
    for name, spec in baseline["services"].items():
        if name == "api":
            continue
        kind = {"pg": "postgres", "redis": "redis"}.get(name, "app")
        if kind == "app":
            source = dict(type="image", image="lab/" + name + "@" + spec["image"])
        else:
            source = dict(type="managed", mode="persistent" if name == "redis" else "strict")
        h.post(h.path + "/services", dict(name=name, kind=kind, source=source))
    private = root / "release"
    private.mkdir(mode=0o700)
    host = BuiltHost((h.pid, h.eid, 1), private, images, ids={images["api"]: fault_id})
    # Imported tags must outlive every running container, including a later upgrade.
    artifacts = cleanup.enter_context(ExitStack())
    cleanup.callback(host.close)
    imports = []

    def materialize(runtime, proof, commit):
        assert runtime is host
        docker_id = runtime.allow_api(compiler, proof, commit, artifacts)
        imports.append(dict(commit=commit, proof=proof, docker_id=docker_id))

    driver = Hosting(h.database, lambda _: host, local_lab=True, materialize=materialize)
    worker = Worker(h.database, "local-approval", {"deploy": driver})
    stage = invoke(plan(h, services=baseline["services"]))
    proof = evidence(h, stage)
    invoke(proof)
    assert worker.tick() is None and not host.inventory()
    approve(h, stage)
    assert worker.tick()["status"] == "completed"
    # The one-off launch evidence is ineligible for a subsequent upgrade.
    assert invoke({key: value for key, value in proof.items() if key != "launch_digest"})["enabled"]
    check_producer(host.inventory()["cron"])
    seed(host)
    assert host.tls(ORDERS[0])["created"]
    wait(lambda: [ORDERS[0]["id"], "incompatible"] in host.tls()["orders"])
    wait(lambda: host._exec("redis", "redis-cli", "LLEN", "dead") == "1")
    before = inventory(host)
    assert before["redis"] == "shipped" and not imports
    source = host.read_route()
    assert source == host.target(baseline)
    return host, worker, imports, source, before, stage


def cutover(h, running, review, compiler, cleanup, incident=None):
    host, worker, imports, source, before, initial = running
    merged = review["binding"]["merge"]
    stage = dict(deployment_id=review["id"])
    assert review["from_version"] == initial["revision_id"]
    assert not imports and worker.tick() is None and inventory(host) == before
    approve(h, stage, token=h.dev, status=409)
    assert not imports and worker.tick() is None and host.read_route() == source
    with pytest.raises(HostingError):
        host.allow_api(compiler, merged["artifact"], "0" * 40, cleanup)
    changes = []
    switch = host.switch

    def lost(old, new):
        changes.append([old, new])
        switch(old, new)
        raise TimeoutError("Injected loss after gateway commit")

    host.switch = lost
    approve(h, stage)
    approve_path = h.path + "/deployments/" + review["id"]
    assert h.get(approve_path)["status"] == "queued" and host.read_route() == source
    # A held release is intentionally opaque to API clients. Preserve the
    # underlying exception in this disposable drill for local diagnosis.
    failure = []
    execute = worker.runner.execute

    def observe(*args):
        try:
            return execute(*args)
        except Exception as error:
            failure.append(error.__cause__ or error)
            raise

    worker.runner.execute = observe
    release = worker.tick()
    if failure:
        raise failure[0]
    assert release["status"] == "completed"
    actual = release["receipt"]["actual"]
    target = host.read_route()
    assert source != target and changes == [[source, target]]
    assert worker.tick() is None and worker.reconcile(h.pid, release["id"]) == release["receipt"]
    detail = h.get(approve_path)
    assert detail["status"] == "deployed"
    assert detail["source_ref"] == merged["artifact"]["image"]
    assert f"Verified running image · {detail['source_ref']}" in detail["evidence"]
    (loaded,) = imports
    assert loaded["commit"] == merged["commit_sha"] and loaded["proof"] == merged["artifact"]
    assert actual["services"]["api"]["image"] == merged["artifact"]["image"]
    after = inventory(host)
    check_producer(after["containers"]["cron"])
    assert source not in after["containers"]
    assert target in after["containers"] and after["containers"][target] != before["containers"][source]
    assert host.docker("inspect", "-f", "{{.Image}}", after["containers"][target]) == loaded["docker_id"]
    assert {k: v for k, v in before["containers"].items() if k != source} == {
        k: v for k, v in after["containers"].items() if k != target
    }
    for key in ("orders", "redis", "volumes", "network"):
        assert before[key] == after[key]
    order = dict(ORDERS[1], id=1122) if incident else ORDERS[1]
    assert host.tls(order)["created"] and not host.tls(order)["created"]
    wait(lambda: [order["id"], "shipped"] in host.tls()["orders"])
    assert host._exec("redis", "redis-cli", "--raw", "HGET", "status", str(order["id"])) == "shipped"
    dead = len(ORDERS) if incident else 1
    assert host._exec("redis", "redis-cli", "LLEN", "dead") == str(dead)
    assert host._sql("SELECT id FROM relay_migrations") == "orders-v1"
    with h.database.connect() as db:
        active = db.execute(
            "SELECT revision_id,observed FROM hub_environment WHERE id=%s", (h.eid,)
        ).fetchone()
        assert active["revision_id"] == review["revision_id"]
        assert active["observed"][h.sid]["image"] == merged["artifact"]["image"]
        assert not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()
    return dict(
        before=before,
        after=after,
        deployment=review["id"],
        release=release["id"],
        switches=changes,
        loaded=loaded,
        orders=host.tls()["orders"],
        dead=dead,
        lost_switch_reply=True,
        approval="synthetic owner via Hub HTTP",
        revision=review["revision_id"],
    )


def drill(h, api, root, cleanup, invoke=None):
    artifacts = cleanup.enter_context(ExitStack())
    commits = history(root)
    compiler = Builder(root / "oci-build")
    if os.getenv("RELAY_HUB_TEST_REGISTRY") == "1":
        registry = cleanup.enter_context(private_registry(h.pid))
        compiler = RegistryBuilder(compiler, registry, root / "runtime")
    configs = {}
    for name in ("observer", "web", "worker"):
        tag = "relay-merge-" + secrets.token_hex(10) + ":" + name
        configs[name] = build(tag, name, None if name == "worker" else PROJECT / name)
        cleanup.callback(run, "docker", "image", "rm", tag)
    lock = json.loads((PROJECT / "worker/v17.json").read_text())[compiler.platform.split("/")[1]]
    assert configs["worker"] in lock.values()
    mapping, scope = lab_sources()
    mapping["api"]["project_id"] = scope["project_id"] = h.pid
    result = {}
    saved = {}

    class IsolatedOrders(Stack):
        def start(self, service, image, *args, **kw):
            # A one-service upgrade must never replace Cron with the API candidate.
            return super().start(service, saved["fault"] if service == "cron" else image, *args, **kw)

    def trial(label, record):
        sha, files = commits[label]
        assert record["inputs"]["commit"] == sha
        assert record["inputs"]["tree_sha256"] == tree_digest(files)
        image = load(compiler.layout, record["image"], artifacts)
        saved[label] = image
        stack = IsolatedOrders("relay-merge-" + secrets.token_hex(10), configs | {"api": image}, root)
        with ExitStack() as stop:
            stop.callback(stack.close)
            stack.boot(42)
            producer = check_producer(stack.ids["cron"])
            check_internal(stack)
            assert source_sha(stack) == hashlib.sha256(files["api.py"]).hexdigest()
            failed = label in ("fault", "main")
            ids = [row["id"] for row in ORDERS]
            expected = dict.fromkeys(ids, "incompatible" if failed else "shipped") | {
                CONTROL["id"]: "shipped"
            }
            orders = ORDERS + [CONTROL]
            probe(stack, orders)
            settle(stack, expected)
            observed = probe(stack, orders, expected)
            check_snapshot(observed, expected)
            accepted = [CONTROL["id"]] if failed else list(expected)
            check_receipts(observed["receipts"], accepted)
            dead_letters(stack, ids if failed else [])
            result[label] = dict(
                commit=sha,
                producer=producer,
                sha256=record["inputs"]["tree_sha256"],
                image=record["image"]["digest"],
                orders=len(orders),
                submissions=len(orders) * 2,
                shipped=len(accepted),
                rejected=len(expected) - len(accepted),
                receipts=len(observed["receipts"]),
            )

    for label in ("fault", "main", "candidate"):
        sha, files = commits[label]
        trial(label, compiler.build(mapping["api"], sha, files, lambda: scope))
    prior = commits["fault"][1]
    seed_git(api, BASE, prior)
    service_images = dict(api=result["fault"]["image"], web=configs["web"], worker=configs["worker"])
    live = revision(northwind_services(service_images, 42))
    running = None
    if invoke:
        running = launch(
            h,
            invoke,
            root,
            cleanup,
            compiler,
            service_images | {"observer": configs["observer"]},
            live,
            saved["fault"],
        )

    def transition():
        # A local merge and a newer tip are served through the GitHub REST fixture.
        sha, files = commits["merged"]
        seed_git(api, sha, files, [commits["main"][0], api.pr["head"]["sha"]])
        api.pr["merge_commit_sha"] = sha
        seed_git(api, *commits["later"], [sha])
        api.refs["main"] = commits["later"][0]
        if not running:
            with h.database.connect() as db, db.transaction():
                rid = lifecycle.save_revision(db, h.pid, live)
                db.execute("UPDATE hub_environment SET revision_id=%s WHERE id=%s", (rid, h.eid))

    incident = None
    if os.getenv("RELAY_HUB_TEST_IMPACT") == "1":
        from hub_impact_oci import Incident

        assert running is not None, "An impact drill needs the local release target"
        incident = Incident(h, running[0], running[-1]["revision_id"], result)
        running = (*running[:4], inventory(running[0]), running[-1])
    job, sha = merge(
        h,
        api,
        files=commits["candidate"][1],
        prior=prior,
        transition=transition,
        start_repair=incident.start if incident else None,
    )
    assert sha == commits["merged"][0]
    reads = len(api.writes)

    def verify(op, release, guard):
        guard()
        if incident:
            assert op["intent"]["repair"] == incident.case
        assert [n for n, spec in release["services"].items() if spec != live["services"][n]] == ["api"]
        found = [json.loads(p.read_text()) for p in compiler.root.glob("*.json")]
        (record,) = [r for r in found if r["inputs"]["commit"] == sha]
        assert record["image"]["digest"] == release["services"]["api"]["image"]
        trial("merged", record)
        return report(op, release, guard) | dict(evidence=digest(result))

    app = AppSource(sources.Registry(h.database), None, lambda: "offline-jwt")
    driver = merge_build.MergeBuild(h.database, app.read_merge, compiler, verify)
    worker = dispatch(h, driver)
    failures = []
    original = driver.apply

    def observe(*args):
        try:
            return original(*args)
        except Exception as exc:
            failures.append(exc)
            raise

    driver.apply = observe
    outcome = worker.tick(job["id"])
    if failures:
        raise failures[0]
    assert outcome["status"] == "completed"
    assert len(api.writes) == reads and api.token_scopes[-1] == {"contents": "read"}
    assert len({case["image"] for case in result.values()}) == 4
    with h.database.connect() as db:
        (review,) = db.execute(
            "SELECT * FROM hub_deployment WHERE project_id=%s AND status='review'", (h.pid,)
        ).fetchall()
        assert review["status"] == "review" and review["approval"] is None
        assert review["binding"]["merge"]["commit_sha"] == sha
        assert review["binding"]["merge"]["evidence"] == digest(result)
        assert review["binding"]["image"] == result["merged"]["image"]
        assert not db.execute(
            "SELECT 1 FROM hub_operation WHERE project_id=%s AND kind='deploy' AND intent->>'target'=%s",
            (h.pid, review["id"]),
        ).fetchone()
    release = cutover(h, running, review, compiler, cleanup, incident) if running else None
    business = incident.finish(review, release) if incident else None
    return dict(
        head=run("git", "rev-parse", "HEAD"),
        changes=run("git", "status", "--porcelain").splitlines(),
        scope="local Git and Docker, simulated PR and App",
        registry="localhost TLS" if isinstance(compiler, RegistryBuilder) else "layout",
        api_version=42,
        original_source=PINS["api"],
        worker=lock,
        later_tip=commits["later"][0],
        checks=result,
        review=review["binding"]["merge"],
        deployments_before_approval=0,
        deployments_started=int(bool(running)),
        cutover=release,
        business=business,
    )


def test_local_merge(hub, api, tmp_path, invoke, capsys):
    with tempfile.TemporaryDirectory(dir=tmp_path) as path, ExitStack() as cleanup:
        result = drill(
            hub,
            api,
            Path(path).resolve(),
            cleanup,
            invoke if os.getenv("RELAY_HUB_TEST_CUTOVER") == "1" else None,
        )
    with capsys.disabled():
        print(json.dumps(result, sort_keys=True))
