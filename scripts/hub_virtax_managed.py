"""Connect ProjectBuilder to a private, single-generation Virtax EFI worker."""

import re
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from scripts.hub_host_docker import DockerHost
from scripts.hub_virtax import console, initialize_base_disks, runtime_guest
from scripts.hub_virtax_allocate import DATA_BYTES, allocate
from scripts.hub_virtax_base_guest import BOOT_STAGES, SEED
from scripts.hub_virtax_boot import SIZE as BOOT_BYTES
from scripts.hub_virtax_payload import prepare
from server.hub.base_build import ProjectBuilder
from server.hub.catalog import environment
from server.hub.managed_base import ManagedBase, check_separation
from server.hub.runtime import Journal, _deployed
from server.hub.virtax import Virtax
from server.hub_build import digest, northwind_services
from server.hub_virtax import FENCES, Placement, require
from server.provider import Pending, ReviewRequired

BASE_MEMORY = 2 << 30
# Budget a full checkpoint and 1 GiB of slack alongside all three Northwind disks.
BASE_STORAGE = BOOT_BYTES + 2 * DATA_BYTES + BASE_MEMORY + (1 << 30)


def scope(op):
    return op["project_id"], op["environment_id"], op["generation"]


def _check_base_space(pool, worker, *, uploaded=False):
    """Admission for the single-volume EFI lab. A sample does not reserve capacity."""
    try:
        (volume,) = pool.volumes
        (share,) = (row for row in volume.by if row.node == worker)
        reserve, size, used = pool.reserve, volume.size, volume.used
        handed, local_used = share.handed, share.used
    except (AttributeError, TypeError, ValueError) as exc:
        raise ReviewRequired("Unknown Base storage capacity") from exc
    require(
        all(type(n) is int for n in (reserve, size, used, handed, local_used))
        and 0 <= reserve <= size
        and 0 <= local_used <= used <= size
        and local_used <= handed <= size,
        "Invalid Base storage capacity",
    )
    budget = BASE_STORAGE - (BOOT_BYTES if uploaded else 0)
    require(handed - local_used >= budget, "Insufficient Base worker storage")
    require(size - used - budget >= reserve, "Base would consume pool reserve")


class Guest:
    """Inspect an already booted release. This adapter cannot deploy or change routes."""

    def __init__(self, client, machine, spec):
        self.client, self.machine_id, self.spec = client, machine, spec
        self.scope = tuple(spec["scope"])
        self.binding = digest(spec)

    def call(self, action):
        row = console(self.client, self.machine_id, action, self.binding)
        require(
            isinstance(row, dict) and row.get("binding") == self.binding and "result" in row,
            "Receipt from another Base",
        )
        if action == "base-ready" and row["result"] is False:
            stage = row.get("stage")
            if isinstance(stage, str) and stage in BOOT_STAGES:
                require(False, f"Base boot failed during {stage}")
        return row["result"]

    def wait(self, guard, timeout=660):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            require(guard() is not False, "Boot lease refused")
            try:
                require(self.call("base-ready") is True, "Invalid boot receipt")
                return
            except (Pending, TimeoutError):
                time.sleep(1)
        raise Pending("Base did not answer the startup probe")

    def target(self, release):
        require(release == self.spec["release"], "Wrong Base release")
        return DockerHost.target(release)

    def ensure(self, release):
        self.target(release)
        require(self.call("base-ready") is True, "Base not ready")

    def read_route(self):
        return self.call("base-route")

    def inspect(self, release):
        target = self.target(release)
        actual = self.call("base-inspect")
        require(
            isinstance(actual, dict)
            and actual.keys()
            == {"ready", "target", "tls", "domain", "migrations", "gateway", "services", "configs"}
            and _deployed(actual, release)
            and actual["target"] == target
            and actual["migrations"] == ["orders-v1"]
            and actual["configs"] == self.spec["configs"]
            and re.fullmatch(r"relay-h-[0-9a-f]{16}\.northwind\.test", actual["domain"])
            and re.fullmatch("[0-9a-f]{32}", actual["gateway"]["epoch"]),
            "Base service verification failed",
        )
        ids = [s["container_id"] for s in actual["services"].values()]
        ids.append(actual["gateway"]["container_id"])
        require(
            all(
                row.keys() == {"ready", "version", "started", "container_id", "image"}
                for row in actual["services"].values()
            )
            and actual["gateway"].keys() == {"epoch", "inventory", "container_id"}
            and len(set(ids)) == len(ids)
            and all(re.fullmatch("[0-9a-f]{64}", cid) for cid in ids),
            "Missing or overlapping service identities",
        )
        return actual

    def data(self, release):
        self.target(release)
        require(
            self.call("base-data") == {"seed": SEED, "revision_id": release["id"]},
            "Unconfirmed development seed",
        )


class Provider:
    """A fresh Base requires an independently reserved worker and a pinned EFI template."""

    def __init__(self, platform, compiler, assets, template, scratch):
        self.platform, self.compiler = platform, compiler
        self.assets, self.template, self.scratch = map(Path, (assets, template, scratch))

    def _plan(self, op, release):
        plan = Journal(self.platform.database, op, "base-build/" + op["id"], None).state
        require(
            plan["operation_id"] == op["id"]
            and plan["generation"] == op["generation"]
            and plan["digest"] == op["digest"]
            and plan["release"] == release,
            "Base build changed",
        )
        return plan

    def _reserve(self, op):
        p = self.platform.placement(op, "", "allocate")
        with self.platform.database.connect() as db:
            production = environment(db, op["project_id"])["observed"]
        require(
            isinstance(p, Placement)
            and p.trial_id
            and p.source_id == ""
            and p.source_worker
            and p.valid_until > time.time()
            and FENCES <= p.fences
            and p.nics == {"lan"},
            "Missing isolated Base reservation",
        )
        check_separation(p, production)
        return p

    def _provision(self, op, placement, payload, guard, *, binding):
        from scripts.hub_virtax_base_disk import stage_image
        from scripts.hub_virtax_base_upload import upload

        raw = payload.parent / "base.raw"
        guard()
        client = self.platform.client
        _check_base_space(client.cluster.pool(), placement.source_worker)
        sha = stage_image(self.template, raw, payload, binding=binding)
        guard()
        _check_base_space(client.cluster.pool(), placement.source_worker)
        boot = upload(client, op, placement, raw, sha, guard)
        return allocate(client, op, placement, boot, guard, memory=BASE_MEMORY)

    def allocate(self, op, release, guard):
        journal = Journal(self.platform.database, op, "base-efi/" + op["id"], guard)
        require(journal.version is None, "Base EFI dispatch already recorded")
        plan = self._plan(op, release)
        reserved = self._reserve(op)
        intent = SimpleNamespace(operation_id=op["id"])

        def permitted():
            current = guard()
            require(current is not False and self._reserve(op) == reserved, "Base reservation changed")
            return current

        with tempfile.TemporaryDirectory(dir=self.scratch) as work:
            payload = Path(work) / "payload"
            spec = prepare(payload, self.compiler, plan, scope(op), self.assets, permitted)
            journal(intent, "base.efi.prepared", {"spec": spec})
            permitted()
            mid = self._provision(op, reserved, payload, permitted, binding=digest(spec))
        guard()
        current = self.platform.placement(op, mid, "inspect")
        require(
            isinstance(current, Placement)
            and current.source_id == mid
            and current.source_worker == reserved.source_worker
            and current.source_host == reserved.source_host
            and current.trial_id == reserved.trial_id
            and current.valid_until == reserved.valid_until
            and current.nics == reserved.nics
            and current.valid_until > time.time()
            and FENCES <= current.fences,
            "Wrong boot placement",
        )
        journal(intent, "base.efi.booting", {"spec": spec, "machine_id": mid})
        Guest(self.platform.client, mid, spec).wait(permitted)
        return mid

    def attach(self, op, release, machine_id):
        plan = self._plan(op, release)
        stored = Journal(self.platform.database, op, "base-efi/" + op["id"], None).state
        spec = stored["spec"]
        require(
            stored["machine_id"] == machine_id
            and tuple(spec["scope"]) == scope(op)
            and spec["operation"] == op["id"]
            and spec["plan"] == digest(plan)
            and spec["release"] == release,
            "Detached Base journal",
        )
        return Guest(self.platform.client, machine_id, spec)

    @staticmethod
    def seed(host, release, guard):
        host.target(release)
        require(guard() is not False, "Seed lease refused")
        try:
            require(
                host.call("base-seed") == {"seed": SEED, "revision_id": release["id"]},
                "Wrong Base seed receipt",
            )
        except (TimeoutError, Pending):
            # The order may already have shipped. A repeated POST is never needed.
            require(guard() is not False, "Seed verification lease refused")
            host.data(release)

    @staticmethod
    def read_development(host, release):
        host.data(release)
        # The guest checked its private network, exact environments and synthetic records.
        # ManagedBase verifies exclusive SDK placement and ownership around this read.
        return dict(
            machine_id=host.machine_id,
            revision_id=release["id"],
            seed=SEED,
            synthetic_only=True,
            production_access=False,
            control_access=False,
        )


def managed_base(platform, compiler, *, assets, template, scratch):
    provider = Provider(platform, compiler, assets, template, scratch)
    return ManagedBase(platform, provider, seed_id=SEED, initialize_disks=initialize_base_disks)


def workspace_drivers(
    database,
    client,
    placement,
    compiler,
    read_base,
    tip,
    workloads,
    *,
    assets,
    template,
    scratch,
    api_version=41,
):
    """Bind Base publication and descendants to one private Virtax inventory."""
    platform = Virtax(database, client, placement, runtime_guest(client))
    runtime = managed_base(platform, compiler, assets=assets, template=template, scratch=scratch)
    builder = ProjectBuilder(
        database,
        read_base,
        compiler,
        lambda catalog, images: northwind_services(images, api_version),
        runtime,
        reuse={"cron": "api"},
    )
    return platform.workspace_drivers(workloads, builder, tip)
