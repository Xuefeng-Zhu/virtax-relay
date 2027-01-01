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

from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_github import BASE
from test_hub_github import api as api
from test_hub_merge_build import dispatch, merge, report

from scripts.hub_build import PINS, lab_sources
from scripts.hub_host_oci import load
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
from server.hub import lifecycle, merge_build, sources
from server.hub.app_source import AppSource
from server.hub.identity import digest
from server.hub_build import northwind_services, revision, tree_digest
from server.hub_build_local import FILES, Builder
from server.hub_github import blob_id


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


def seed_git(api, sha, files, parents=()):
    entries = {}
    for name, raw in files.items():
        oid = blob_id(raw)
        api.files[oid] = raw
        entries[name] = ("100644", oid)
    api.seed(sha, entries, parents)


def drill(h, api, root, cleanup):
    commits = history(root)
    compiler = Builder(root / "oci-build")
    configs = {}
    for name in ("observer", "web", "worker"):
        tag = "relay-merge-" + secrets.token_hex(10) + ":" + name
        configs[name] = build(tag, name, None if name == "worker" else PROJECT / name)
        cleanup.callback(run, "docker", "image", "rm", tag)
    lock = json.loads((PROJECT / "worker/v17.json").read_text())[compiler.platform.split("/")[1]]
    assert configs["worker"] in lock.values()
    mapping, scope = lab_sources()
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
        image = load(compiler.layout, record["image"], cleanup)
        saved[label] = image
        stack = IsolatedOrders("relay-merge-" + secrets.token_hex(10), configs | {"api": image}, root)
        with ExitStack() as stop:
            stop.callback(stack.close)
            stack.boot(42)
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

    def transition():
        # A local merge and a newer tip are served through the GitHub REST fixture.
        sha, files = commits["merged"]
        seed_git(api, sha, files, [commits["main"][0], api.pr["head"]["sha"]])
        api.pr["merge_commit_sha"] = sha
        seed_git(api, *commits["later"], [sha])
        api.refs["main"] = commits["later"][0]
        with h.database.connect() as db, db.transaction():
            rid = lifecycle.save_revision(db, h.pid, live)
            db.execute("UPDATE hub_environment SET revision_id=%s WHERE id=%s", (rid, h.eid))

    job, sha = merge(h, api, files=commits["candidate"][1], prior=prior, transition=transition)
    assert sha == commits["merged"][0]
    reads = len(api.writes)

    def verify(op, release, guard):
        guard()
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
        (review,) = db.execute("SELECT * FROM hub_deployment WHERE project_id=%s", (h.pid,)).fetchall()
        assert review["status"] == "review" and review["approval"] is None
        assert review["binding"]["merge"]["commit_sha"] == sha
        assert review["binding"]["merge"]["evidence"] == digest(result)
        assert review["binding"]["image"] == result["merged"]["image"]
        assert not db.execute(
            "SELECT 1 FROM hub_operation WHERE project_id=%s AND kind='deploy'", (h.pid,)
        ).fetchone()
    print(
        json.dumps(
            dict(
                head=run("git", "rev-parse", "HEAD"),
                changes=run("git", "status", "--porcelain").splitlines(),
                scope="local Git and Docker, simulated PR and App",
                api_version=42,
                worker=lock,
                later_tip=commits["later"][0],
                checks=result,
                review=review["binding"]["merge"],
                deployments_started=0,
            ),
            sort_keys=True,
        )
    )


def test_local_merge(hub, api, tmp_path):
    with tempfile.TemporaryDirectory(dir=tmp_path) as path, ExitStack() as cleanup:
        drill(hub, api, Path(path).resolve(), cleanup)
