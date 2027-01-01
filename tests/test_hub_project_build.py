"""ProjectBuilder through the real Hub queue, using an offline Virtax inventory."""

from copy import deepcopy

import pytest
from test_hub_base_inputs import PIN, TIP, approve, init
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_tracking import add
from test_hub_workspace_points import Inventory

from server.hub import sources
from server.hub.base_build import ProjectBuilder, _directory
from server.hub.identity import grant
from server.hub.jobs import Unbuilt
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_build import build_key, digest, northwind_services, tree_digest
from server.hub_delivery import DeliveryError

WORKER = "relay/worker@sha256:" + "b" * 64


def test_service_directory_must_match_in_full():
    assert _directory({"apps/v1/run.py": b"ok"}, "apps/v1") == {"run.py": b"ok"}
    with pytest.raises(ValueError, match="outside"):
        _directory({"apps/v1/run.py": b"ok", "apps/v10/run.py": b"other"}, "apps/v1")


def configure(h, worker=WORKER, api_tip=TIP, web_tip=PIN):
    web = add(h, "web", "web")
    approve(h, h.sid, "api", api_tip)
    approve(h, web, "web", web_tip)
    cron = add(h, "cron", "api")
    approve(h, cron, "api", api_tip)
    for name, kind, source in (
        ("worker", "app", dict(type="image", image=worker)),
        ("pg", "postgres", dict(type="managed", mode="strict")),
        ("redis", "redis", dict(type="managed", mode="cache")),
    ):
        h.post(h.path + "/services", dict(name=name, kind=kind, source=source))
    return web, cron


class Compiler:
    def __init__(self):
        self.images = {}

    def build(self, source, commit, files, scope):
        assert scope()["source"] == source
        inputs = dict(
            source=source,
            commit=commit,
            tree_sha256=tree_digest(files),
            platform="linux/amd64",
            recipe_sha256=digest("recipe"),
            dependencies={},
        )
        key = build_key(**inputs)
        self.images[key] = dict(inputs=inputs, key=key, exit_code=0, image=dict(digest="sha256:" + key))
        return deepcopy(self.images[key])

    def inspect(self, key):
        return deepcopy(self.images[key])


class Runtime:
    def __init__(self, lab):
        self.lab = lab
        self.starts = 0
        self.actual = None

    def start(self, op, release, guard):
        guard()
        self.starts += 1
        self.lab.source.labels["hub-op"] = op["id"]
        self.actual = dict(
            ready=True,
            tls=True,
            services={
                name: dict(ready=True, version=digest(svc), image=svc["image"])
                for name, svc in release["services"].items()
            },
        )
        return self.lookup(op, release)

    def lookup(self, op, release):
        return self.actual | dict(
            machine_id=self.lab.source.id,
            operation_id=op["id"],
            generation=op["generation"],
            environment_id=op["environment_id"],
            isolated=True,
            production_access=False,
            synthetic_only=True,
        )


def dispatch(h, lab, reader, compiler, runtime, tip, profile=None):
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    profile = profile or (lambda catalog, images: northwind_services(images))
    builder = ProjectBuilder(h.database, reader, compiler, profile, runtime, reuse={"cron": "api"})
    drivers = platform.workspace_drivers(None, builder, tip)
    return Worker(h.database, "build", drivers), drivers["base_init"]


def lose_reply(publisher):
    original = publisher.apply

    def lost(*args):
        original(*args)
        raise TimeoutError("lost after checkpoint")

    publisher.apply = lost


@pytest.mark.parametrize(
    "fault",
    [
        "lost",
        "changed_image",
        "mistimed",
        "bad_commit",
        "extra_path",
        "revoked",
        "wrong_profile",
        "wrong_version",
        "missing_runtime_image",
        "changed_runtime_image",
        "wrong_start_image",
        "withdrawn_read",
    ],
)
def test_publish_only_observed_images(hub, fault):
    h = hub
    web, cron = configure(h)
    lab, compiler = Inventory(), Compiler()
    runtime = Runtime(lab)
    reads = []

    def read(op, sid):
        reads.append(sid)
        if fault == "withdrawn_read":
            raise DeliveryError("Source unavailable")
        if fault == "revoked" and len(reads) == 2:
            with h.database.connect() as db, db.transaction():
                sources.decide(db, grant(db, h.owner, h.pid), web, "revoke", 2)
        commit = op["intent"]["base_inputs"][sid]["sha"]
        path = "app/other" if fault == "extra_path" else "app.py"
        return ("f" * 40 if fault == "bad_commit" else commit), {path: b"pass"}

    def profile(catalog, images):
        if fault == "wrong_profile":
            images["web"] = images["api"]
        return northwind_services(images)

    worker, publisher = dispatch(h, lab, read, compiler, runtime, lambda *_: TIP, profile)
    oid = init(h)
    if fault == "wrong_start_image":
        def wrong_start(op, release, guard):
            actual = Runtime.start(runtime, op, release, guard)
            actual["services"]["web"]["image"] = release["services"]["api"]["image"]
            return actual

        runtime.start = wrong_start
        assert worker.tick(oid)["status"] == "held"
        assert not lab.cuts and runtime.starts == 1
        return
    lose_reply(publisher)
    result = worker.tick(oid)
    if fault in ("bad_commit", "extra_path", "revoked", "wrong_profile", "withdrawn_read"):
        assert result["status"] == "failed"
        assert not lab.cuts and runtime.starts == 0
        if fault != "revoked":
            assert init(h) != oid
        return
    assert result["status"] == "held"
    assert len(lab.cuts) == 1 and set(reads) == {h.sid, web}
    if fault == "changed_image":
        next(iter(compiler.images.values()))["image"]["digest"] = "sha256:" + "0" * 64
    if fault == "mistimed":
        runtime.lookup = lambda op, release: Runtime.lookup(runtime, op, release) | {"generation": 2}
    if fault == "wrong_version":
        runtime.actual["services"]["worker"]["version"] = digest("different")
    if fault == "missing_runtime_image":
        del runtime.actual["services"]["redis"]["image"]
    if fault == "changed_runtime_image":
        runtime.actual["services"]["cron"]["image"] = "sha256:" + "c" * 64

    # Fresh driver. No source fetch, compilation or creation is allowed on lookup.
    def blocked(*args):
        pytest.fail("unexpected dispatch")

    compiler.build = blocked
    worker, _ = dispatch(h, lab, blocked, compiler, runtime, lambda *_: TIP)
    if fault != "lost":
        with pytest.raises(ValueError):
            worker.reconcile(h.pid, oid)
        with h.database.connect() as db:
            assert not db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()
    else:
        receipt = worker.reconcile(h.pid, oid)
        assert receipt["source_commits"] == {h.sid: TIP, web: PIN, cron: TIP}
        assert receipt["services"]["api"]["image"] == receipt["services"]["cron"]["image"]
        assert receipt["services"]["worker"]["image"] == WORKER
    assert len(lab.cuts) == runtime.starts == 1 and len(reads) == 2


def test_late_build_error_never_releases_a_dispatched_base(hub):
    h = hub
    configure(h)
    lab = Inventory()

    def read(op, sid):
        return op["intent"]["base_inputs"][sid]["sha"], {"app.py": b"pass"}

    runtime = Runtime(lab)

    def late(op, release, guard):
        Runtime.start(runtime, op, release, guard)
        raise Unbuilt("lost reply after dispatch")

    runtime.start = late
    worker, _ = dispatch(h, lab, read, Compiler(), runtime, lambda *_: TIP)
    oid = init(h)
    assert worker.tick(oid)["status"] == "held"
    assert oid == init(h) and runtime.starts == 1
