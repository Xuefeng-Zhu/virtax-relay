"""Launch exactly one approved Northwind v42 EFI guest in a private lab.

The operator pins the original, same-project Base build digest and the queued
deployment ID independently of the browser. Worker.tick must target that ID.
No upgrade, customer data, development disk or existing VM is accepted.
"""

import json
import secrets
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from scripts.hub_virtax_allocate import DATA_BYTES, allocate, efi_input
from scripts.hub_virtax_base_disk import _small, _unique, stage_image
from scripts.hub_virtax_base_guest import release_spec
from scripts.hub_virtax_base_upload import upload
from scripts.hub_virtax_managed import BASE_MEMORY, BOOT_BYTES, _check_base_space, scope
from scripts.hub_virtax_release import ReleaseLab, _sample
from server.hub.catalog import service
from server.hub.identity import digest, require
from server.hub.jobs import operation
from server.hub.managed_base import private_inventory
from server.hub.runtime import Journal, _manifest, assert_release, check_allocation
from server.hub.virtax import Runtime
from server.hub_virtax import FENCES, Placement, _host_id


class ReleaseLauncher:
    def __init__(
        self,
        platform,
        project_id,
        owner,
        service_id,
        operation_id,
        *,
        binding,
        payload,
        template,
        scratch,
    ):
        self.platform, self.database = platform, platform.database
        self.pid, self.owner, self.sid = project_id, owner, service_id
        self.oid, self.binding = operation_id, binding
        self.payload, self.template, self.scratch = map(Path, (payload, template, scratch))
        self.key = "release-efi/" + operation_id

    def _scope(self, op):
        require(
            op["kind"] == "deploy"
            and op["id"] == self.oid
            and op["actor_id"] == self.owner
            and op["service_id"] == self.sid
            and op["project_id"] == self.pid
            and op["intent"]["binding"].get("launch"),
            409,
            "launch",
            "Expected the owner's first deployment",
        )

    def _approved(self, op):
        self._scope(op)
        with self.database.connect() as db, db.transaction():
            binding = assert_release(db, op)
            require(service(db, self.pid, self.sid)["name"] == "api")
            return _manifest(db, self.pid, binding["revision_id"])

    def _reserve(self, op):
        p = self.platform.placement(op, "", "allocate")
        require(
            isinstance(p, Placement)
            and p.source_id == ""
            and p.trial_id
            and p.source_worker
            and _host_id(p.source_host)
            and p.nics == {"lan"}
            and FENCES <= p.fences
            and p.valid_until > time.time(),
            409,
            "placement",
            "Missing private launch reservation",
        )
        return p

    def _attach(self, op, state):
        self._scope(op)
        spec = state["spec"]
        require(
            state["digest"] == op["digest"]
            and spec["base_binding"] == self.binding
            and efi_input(op, spec)
        )
        return ReleaseLab(self.platform, state["machine_id"], spec, self.owner, self.sid)

    def _inventory(self, op, lab):
        mid = lab.source.machine_id
        p, inventory = private_inventory(self.platform, op, mid)
        allocation = lab._inventory(op, mid)
        require(inventory == dict(allocation, hardware=inventory["hardware"]))
        hardware = inventory["hardware"]
        require(
            hardware["memory"] == BASE_MEMORY
            and hardware["cpus"] == 2
            and hardware["architecture"] == "x86-64"
            and all(
                self.platform.client.disk.get(did).size == (BOOT_BYTES if role == "boot" else DATA_BYTES)
                for role, did in inventory["disks"].items()
            )
        )
        return p, inventory

    def _verify(self, op, lab, state):
        mid = lab.source.machine_id
        observation = self.platform.guest(mid, "read", state["challenge"])
        require(
            Runtime._identity(observation) == state["identity"]
            and state["identity"]["sync"] is False
            and self._inventory(op, lab)[1] == state["inventory"],
            409,
            "identity",
            "Launch guest or attachments changed",
        )

    def apply(self, op, guard):
        require(op["status"] == "running" and guard() == op)
        manifest = self._approved(op)
        base = json.loads(_small(self.payload / "base.json"), object_pairs_hook=_unique)
        require(digest(base) == self.binding, 409, "binding", "Unexpected Base build")
        spec = release_spec(base, scope(op), self.oid, manifest["id"])
        require(manifest == spec["release"] and efi_input(op, spec))
        reserved = self._reserve(op)

        def permitted():
            current = guard()
            require(current == op and self._approved(op) == manifest)
            require(self._reserve(op) == reserved, 409, "placement", "Launch reservation changed")
            return current

        journal = Journal(self.database, op, self.key, permitted)
        require(journal.version is None, 409, "dispatched", "Launch already dispatched")
        intent = SimpleNamespace(operation_id=self.oid)
        client = self.platform.client
        state = dict(spec=spec, digest=op["digest"])
        _check_base_space(client.cluster.pool(), reserved.source_worker)
        with tempfile.TemporaryDirectory(dir=self.scratch) as tmp:
            raw = Path(tmp) / "release.raw"
            sha = stage_image(self.template, raw, self.payload, binding=self.binding, launch=spec)
            state["raw_sha256"] = sha
            journal(intent, "release.efi.prepared", state)
            _check_base_space(client.cluster.pool(), reserved.source_worker)
            boot = upload(client, op, reserved, raw, sha, permitted, launch=spec)
        state["boot"] = boot
        journal(intent, "release.efi.uploaded", state)
        _check_base_space(client.cluster.pool(), reserved.source_worker, uploaded=True)
        mid = allocate(client, op, reserved, boot, permitted, memory=BASE_MEMORY, launch=spec)
        state.update(machine_id=mid, challenge=secrets.token_hex(32))
        journal(intent, "release.efi.booting", state)
        lab = self._attach(op, state)
        p, inventory = self._inventory(op, lab)
        require(p == replace(reserved, source_id=mid) and inventory["disks"]["boot"] == boot)
        with self.database.connect() as db:
            check_allocation(db, op, inventory, fresh=True)
        lab.source.wait(permitted)
        # The release guest initializes fresh random markers during first boot.
        # A worker must never send a seed or order while provisioning a writer.
        require(_sample(lab.source, allow_empty=True) is None)
        identity = Runtime._identity(self.platform.guest(mid, "read", state["challenge"]))
        state.update(inventory=inventory, identity=identity)
        self._verify(op, lab, state)
        journal(intent, "release.efi.verified", state)
        receipt = lab.drivers()["deploy"].apply(op, permitted)
        permitted()
        self._verify(op, lab, state)
        return receipt

    def lookup(self, op):
        """Resolve a lost Hosting reply using only the sealed machine, route and guest identity."""
        require(op["status"] == "held")
        self._approved(op)
        state = Journal(self.database, op, self.key, None).state
        if "identity" not in state:
            return None
        host = Journal(self.database, op, f"hosting/{op['environment_id']}/{op['generation']}", None)
        if self.oid not in host.state.get("operations", {}):
            return None
        lab = self._attach(op, state)
        self._verify(op, lab, state)
        receipt = lab.drivers()["deploy"].lookup(op)
        self._verify(op, lab, state)
        return receipt

    def _state(self, db):
        return require(
            db.execute(
                "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s FOR SHARE",
                (self.pid, self.key),
            ).fetchone()
        )["state"]

    def project(self, db, op, receipt):
        state = self._state(db)
        lab = self._attach(op, state)
        require(
            state["identity"]["sync"] is False
            and state["inventory"]
            == dict(receipt["allocation"], hardware=state["inventory"]["hardware"])
            and receipt["allocation"]["vm"] == lab.source.machine_id
        )
        lab.drivers()["deploy"].project(db, op, receipt)

    def open(self):
        """Reconnect the collector and Points workers after a committed first deployment."""
        with self.database.connect() as db, db.transaction():
            op = operation(db, self.pid, self.oid)
            require(op["status"] == "completed")
            state = self._state(db)
            lab = self._attach(op, state)
            lab._writer(db)
        self._verify(op, lab, state)
        return lab
