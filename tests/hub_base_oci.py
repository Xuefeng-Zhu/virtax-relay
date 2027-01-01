"""Opt-in Northwind Git -> OCI -> Docker integration. Real local services, offline VM inventory.
Run with pytest tests/hub_base_oci.py. No registry upload, production service or public port.
"""

import io
import json
import os
import secrets
import subprocess
import tarfile
import tempfile
from contextlib import ExitStack
from pathlib import Path

from test_hub_base_inputs import init
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_project_build import configure, dispatch, lose_reply
from test_hub_workspace_points import Inventory

from scripts.hub_build import PINS
from scripts.hub_host import seed
from scripts.hub_host_docker import DockerHost, command
from scripts.hub_orders import PROJECT, build, commit_fixture, source_repo
from server.hub import base, sources
from server.hub.git_source import LocalSource
from server.hub.identity import grant
from server.hub.jobs import Unbuilt
from server.hub.lifecycle import enable
from server.hub_build import REPOSITORIES
from server.hub_build_local import Builder, blob, fetch_github, verify_image


def load(layout, descriptor, cleanup):
    """Import only this verified manifest via stdin. No daemon pull or shared tags."""
    verify_image(layout, descriptor)
    manifest = json.loads(blob(layout, descriptor))
    tag = "relay-base-" + secrets.token_hex(10) + ":fixture"
    index = {
        "schemaVersion": 2,
        "manifests": [
            descriptor
            | {
                "annotations": {
                    "io.containerd.image.name": "docker.io/library/" + tag,
                    "org.opencontainers.image.ref.name": tag,
                }
            }
        ],
    }
    with tempfile.TemporaryFile() as temp:
        with tarfile.open(mode="w", fileobj=temp) as archive:

            def append(path, raw):
                header = tarfile.TarInfo(path)
                header.size = len(raw)
                archive.addfile(header, io.BytesIO(raw))

            append("oci-layout", (layout / "oci-layout").read_bytes())
            append("index.json", json.dumps(index).encode())
            for part in [descriptor, manifest["config"], *manifest["layers"]]:
                append("blobs/sha256/" + part["digest"][7:], blob(layout, part))
        temp.seek(0)
        subprocess.run(["docker", "image", "load", "--quiet"], stdin=temp, check=True, timeout=90)
    cleanup.callback(command, "docker", "image", "rm", tag)
    identity = command("docker", "image", "inspect", "-f", "{{.Id}}", tag)
    assert identity in (descriptor["digest"], manifest["config"]["digest"])
    return identity


class LocalHost(DockerHost):
    def _start(self, alias, image, *args, **kwargs):
        return super()._start(alias, self.ids.get(image, image), *args, **kwargs)


def exercise(h, root, cleanup, monkeypatch):
    monkeypatch.setenv("RELAY_BUILD_BROKER_CANARY", "private-fixture-" + secrets.token_hex(24))
    compiler = Builder(root / "builder")
    lock = json.loads((PROJECT / "worker/v17.json").read_text())[compiler.platform.split("/")[1]]
    images = {}
    for name in ("worker", "observer"):
        tag = "relay-base-" + secrets.token_hex(10) + ":" + name
        images[name] = build(tag, name, None if name == "worker" else PROJECT / name)
        cleanup.callback(command, "docker", "image", "rm", tag)
    assert images["worker"] in lock.values()
    # Count actual Docker builds, even if a second compilation would produce the same digest.
    docker_builds = []
    execute = subprocess.run

    def observe_build(args, *pos, **kwargs):
        reply = execute(args, *pos, **kwargs)
        if args[:3] == ["docker", "buildx", "build"]:
            service = args[args.index("-t") + 1].split(":")[-1]
            docker_builds.append((service, reply.returncode))
        return reply

    monkeypatch.setattr(subprocess, "run", observe_build)
    worker_ref = "northwind/worker@" + lock["manifest"]
    web, cron = configure(h, worker_ref, PINS["api"], PINS["web"])
    assert {name: source_repo(name, root) for name in PINS} == PINS
    roots = {}
    for name, (repo_id, repo) in REPOSITORIES.items():
        (root / name).chmod(0o700)
        roots[h.pid, repo_id, repo] = (root / name).resolve()
    registry = sources.Registry(h.database)
    calls = []

    def read(op, sid):
        calls.append(sid)

        def scope():
            return registry(op, service_id=sid)

        source = scope()["source"]
        sha = op["intent"]["base_inputs"][sid]["sha"]
        data = LocalSource(roots, lambda *_: sha)(op, source)
        if os.getenv("RELAY_HUB_TEST_GITHUB") == "1" and sha == PINS[source["service"]]:
            remote = fetch_github(source, scope)
            assert remote == data
            return remote
        return data

    materialized = {}
    jobs = []

    def run(sha, *, initial=False, unchanged=None):
        lab = Inventory()

        class Runtime:
            host = None

            def start(self, op, rev, guard):
                assert self.host is None
                guard()
                records = json.loads((compiler.layout / "index.json").read_text())["manifests"]
                refs = {r["digest"]: {k: r[k] for k in ("digest", "size", "mediaType")} for r in records}
                runtime_images = {
                    name: rev["services"][name]["image"] for name in ("worker", "api", "web")
                }
                for name in ("api", "web"):
                    ref = runtime_images[name]
                    if ref not in materialized:
                        materialized[ref] = load(compiler.layout, refs[ref], cleanup)
                runtime_images["observer"] = images["observer"]
                scope = (h.pid, op["environment_id"], op["generation"])
                directory = root / op["id"]
                directory.mkdir(mode=0o700)
                live = self.host = LocalHost(scope, directory, runtime_images)
                live.ids = materialized | {worker_ref: images["worker"]}
                cleanup.callback(live.close)
                guard()
                live.ensure(rev)
                seed(live)
                lab.source.labels["hub-op"] = op["id"]
                jobs.append(
                    dict(
                        operation=op["id"],
                        revision=rev["id"],
                        images=runtime_images,
                        seed=live.development_point(rev)["seed"],
                    )
                )
                return self.lookup(op, rev)

            def lookup(self, op, rev):
                live = self.host
                actual = live.inspect(rev)
                assert live.scope == (h.pid, op["environment_id"], op["generation"])
                assert live.development_point(rev)["seed"] == "northwind-standard-1121"
                assert live.docker("network", "inspect", "-f", "{{.Internal}}", live.name) == "true"
                for name, row in actual["services"].items():
                    spec = rev["services"][name]["image"]
                    resolved = live.docker("image", "inspect", "-f", "{{.Id}}", live.ids.get(spec, spec))
                    assert live.docker("inspect", "-f", "{{.Image}}", row["container_id"]) == resolved
                return actual | dict(
                    machine_id=lab.source.id,
                    operation_id=op["id"],
                    environment_id=op["environment_id"],
                    generation=op["generation"],
                    isolated=True,
                    synthetic_only=True,
                    production_access=False,
                )

        runtime = Runtime()

        def tip(pid, sid):
            assert (pid, sid) == (h.pid, h.sid)
            return sha

        worker, publisher = dispatch(h, lab, read, compiler, runtime, tip)
        if initial:
            oid = init(h, sha)
            lose_reply(publisher)
        else:
            with h.database.connect() as db, db.transaction():
                assert base.queue_tip(db, h.pid, h.sid, sha)
                oid = base.stage(db, grant(db, h.owner, h.pid), tip)
        # Worker records unknown outcomes without exporting provider exceptions.
        # Retain the underlying failure for the integration test only.
        failures = []
        apply = publisher.apply

        def observe(*args):
            try:
                return apply(*args)
            except Exception as error:
                failures.append(error)
                raise

        publisher.apply = observe
        result = worker.tick(oid)
        if unchanged:
            assert (
                result["status"] == "failed" and len(failures) == 1 and isinstance(failures[0], Unbuilt)
            )
            assert not lab.cuts and not runtime.host
            builds = {
                item["name"]: item["base_build"]
                for item in h.get(h.path + "/services")["items"]
                if "base_build" in item
            }
            assert builds == {
                "api": dict(status="failed", sha=sha),
                "cron": dict(status="failed", sha=sha),
                "web": dict(status="failed", sha=PINS["web"]),
            }
            (failure,) = compiler.root.glob("*.failed.json")
            info = json.loads(failure.read_text())
            assert info["inputs"]["commit"] == sha and info["exit_code"] != 0
            with h.database.connect() as db, db.transaction():
                assert not base.queue_tip(db, h.pid, h.sid, sha)
                assert (
                    db.execute("SELECT point_id FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()[
                        "point_id"
                    ]
                    == unchanged
                )
            return
        if failures and not (initial and len(lab.cuts) == 1 and isinstance(failures[0], TimeoutError)):
            raise failures[0]
        if initial:
            assert result["status"] == "held" and len(lab.cuts) == 1
            calls_before = list(calls)
            worker, _ = dispatch(h, lab, read, compiler, runtime, tip)
            receipt = worker.reconcile(h.pid, oid)
            assert calls == calls_before and len(lab.cuts) == 1
        else:
            assert result["status"] == "completed"
            receipt = result["receipt"]
        assert receipt["source_commits"] == {h.sid: sha, web: PINS["web"], cron: sha}
        with h.database.connect() as db:
            assert (
                db.execute("SELECT point_id FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()[
                    "point_id"
                ]
                == receipt["point_id"]
            )
        return receipt

    first = run(PINS["api"], initial=True)
    assert sorted(docker_builds) == [("api", 0), ("web", 0)]
    with h.database.connect() as db, db.transaction():
        enable(db, grant(db, h.owner, h.pid), "tasks", True, "local isolated trial")
        assert not base.queue_tip(db, h.pid, web, PINS["web"])
    path = root / "api" / "api.py"
    original = path.read_bytes()
    path.write_bytes(b"def incomplete(")
    broken = commit_fixture(path.parent, "broken API")
    run(broken, unchanged=first["point_id"])
    assert len(docker_builds) == 3 and docker_builds[2][0] == "api" and docker_builds[2][1] != 0
    assert len(jobs) == 1
    prior_reads = len(calls)
    path.write_bytes(original + b"\n# isolated revision 2\n")
    updated = commit_fixture(path.parent, "api refresh")
    second = run(updated)
    assert docker_builds[3:] == [("api", 0)]
    assert len(jobs) == 2 and len(calls) == prior_reads + 2 and len(materialized) == 3
    assert {name for name, spec in first["services"].items() if spec != second["services"][name]} == {
        "api",
        "cron",
    }
    print(
        json.dumps(
            {
                "observations": jobs,
                "verified_oci": len(materialized),
                "source": "github+local" if os.getenv("RELAY_HUB_TEST_GITHUB") == "1" else "local",
                "grant": "fixture",
                "vm_and_points": "offline inventory",
                "first_reply_lost": True,
                "source_reads": len(calls),
                "commits": PINS | {"broken_api": broken, "updated_api": updated},
                "failed_build_kept_base": True,
                "docker_builds": docker_builds,
                "head": command("git", "rev-parse", "HEAD"),
                "changes": command("git", "status", "--porcelain").splitlines(),
            },
            sort_keys=True,
        )
    )


def test_oci_base(hub, tmp_path, monkeypatch):
    with tempfile.TemporaryDirectory(dir=tmp_path) as scratch, ExitStack() as cleanup:
        exercise(hub, Path(scratch).resolve(), cleanup, monkeypatch)
