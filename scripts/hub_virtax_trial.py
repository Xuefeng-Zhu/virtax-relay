"""A synthetic, private EFI exercise across separate Azure lab zones.

This narrower test cannot certify independent WAL protection or a production
deployment. It requires proof of the exact three host assignments, original
builder resources and private networking. No cloud management API is invoked.
"""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from scripts.hub_virtax import console, guest, locked
from scripts.hub_virtax_boot import Builder, begin, read
from scripts.resident_native import deadline
from server.hub_virtax import FENCES, HubVirtax, Intent, Placement, devices, require
from server.native import _running
from server.provider import ReviewRequired

TRIAL = Path("exercise")


def identities(layout):
    scope = json.loads(Path("placement.json").read_text())
    rows = [scope[f"relay{i}"] for i in range(3)]
    require(
        len(set(r["region"] for r in rows)) == 1 and len({r["zone"] for r in rows}) == 3,
        "Wrong cloud placement",
    )
    result = []
    for i, row in enumerate(rows):
        remote = subprocess.check_output(
            [
                str(Path.cwd() / "bin" / "ssh"),
                f"relay{i}",
                "sudo -n cat /sys/class/dmi/id/product_uuid; grep '^MemAvailable:' /proc/meminfo",
            ],
            env={"PATH": "/usr/bin:/bin"},
            text=True,
            timeout=15,
        )
        value, capacity = remote.strip().splitlines()
        digest = hashlib.sha256(value.strip().lower().encode()).hexdigest()
        require(digest == row["vm_id_sha256"] == layout["subjects"][i], "Azure identity mismatch")
        result.append(
            dict(zone=row["zone"], identity_sha256=digest, available_kib=int(capacity.split()[1]))
        )
    return result


class Trial(Builder):
    def __init__(self, c, layout):
        super().__init__(c, layout)
        self.verify()
        self.source_id = read("northwind-source")
        self.fingerprints = identities(layout)
        self.lease = secrets.token_hex(32)
        self.generation = 1
        self.placement = json.loads(Path("placement.json").read_text())
        self.attested_sha = hashlib.sha256(Path("transferred.json").read_bytes()).hexdigest()
        self.reject = None

    def intent(self, env):
        return Intent(
            "op_" + uuid4().hex, env, self.generation, "northwind-lab", self.lease, self.source_id
        )

    def __call__(self, intent, action):
        self.verify()
        require(
            intent.actor_id == "northwind-lab"
            and intent.lease == self.lease
            and intent.generation == self.generation
            and intent.source_id == self.source_id
            and self.source_id == read("northwind-source")
            and self.placement == json.loads(Path("placement.json").read_text())
            and self.attested_sha == hashlib.sha256(Path("transferred.json").read_bytes()).hexdigest(),
            "Reservation changed",
        )
        c = self.client
        vm = _running(c.machine.get(self.source_id))
        require(
            vm.on == "worker-0"
            and vm.labels == self.labels("northwind-source")
            and vm.inside is None
            and not c.port.list(machine=vm.id),
            "Untrusted source",
        )
        disks, nets = devices(vm.shape)
        for name, did in disks.items():
            role = "system" if name == "boot" else name
            require(
                did == read(role) and c.disk.get(did).labels == self.labels(role), "Wrong physical disk"
            )
        require(
            set(nets) == {"lan"}
            and nets["lan"].egress is False
            and nets["lan"].network == read("synthetic"),
            "Unfenced source interface",
        )
        net = c.network.get(nets["lan"].network)
        expected = {vm.id}
        if self.docker:
            peer = _running(c.machine.get(read("peer")))
            lan = json.loads(Path("lan.json").read_text())
            (nic,) = [d for d in peer.shape.devices if getattr(d, "network", None)]
            require(
                peer.labels == self.labels("peer")
                and peer.on == "worker-0"
                and not c.port.list(machine=peer.id)
                and nic.egress is False
                and nic.network == net.id
                and nic.address == lan["peer"]
                and nets["lan"].address == lan["source"],
                "Observer mismatch",
            )
            expected.add(peer.id)
        require(
            net.extern is None
            and net.labels == self.labels("synthetic")
            and {m.id for m in c.machine.list(network=net.id)} == expected,
            "Untrusted network",
        )
        # The synthetic source may have one explicitly bound witness. Each clone
        # receives a fresh, empty network with no route to the witness or the API.
        p = Placement(
            self.trial,
            self.source_id,
            "worker-0",
            self.layout["subjects"][1],
            self.layout["deadline"],
            "worker-1",
            self.layout["subjects"][2],
            3,
            frozenset(FENCES),
            frozenset(nets),
        )
        if self.reject == "host":
            return replace(p, target_host=p.source_host)
        if self.reject == "nic":
            return replace(p, nics=frozenset())
        if self.reject in FENCES:
            return replace(p, fences=p.fences - {self.reject})
        return p

    def inventory(self):
        return {
            kind: sorted(x.id for x in getattr(self.client, kind).list())
            for kind in ("disk", "machine", "point", "network", "port")
        }


def exercise(t, command):
    c = t.client
    with locked(TRIAL) as (state, commit):

        def journal(intent, event, values):
            if command == "lose-create" and event == "after:create-boot":
                raise InterruptedError("Deliberately dropped response")
            if command == "lose-remove" and event == "after:remove-machine":
                raise InterruptedError("Deliberately dropped response")
            commit(intent, event, values)

        a = HubVirtax(c, state=state, guard=t, journal=journal, guest=lambda *args: guest(c, *args))
        src = t.intent("source")
        p = t(src, "preflight")
        baseline = TRIAL / "before.json"
        if command == "capture":
            require(not baseline.exists(), "Use the retained trial")
            require(
                t.fingerprints[2]["available_kib"] >= 8 * 1024**2, "Insufficient development capacity"
            )
            health = console(c, t.source_id, "health", "")
            require(health["ok"] and health["orders"] == 0, "Unexpected guest data")
            if t.docker:
                sync = console(c, t.source_id, "replication", "")
                require(
                    sync["policy"] and sync["sync"] and sync["through"], "Unconfirmed physical receiver"
                )
                canary = console(c, t.source_id, "probe", "source")
                require(all(canary.values()), "Missing pre-capture peer")
                commit(src, "source-synchronous", state)
            baseline.write_text(
                json.dumps(
                    {
                        "ids": t.inventory(),
                        "placement": t.fingerprints,
                        "health": health,
                        "at": time.time(),
                    }
                )
            )
            a.prepare(src)
            print("Seed placed", flush=True)
            point = a.capture(t.intent("source"))
            print("Point shared-ready", point["shared_ready_ms"], "ms", flush=True)
            return
        if command == "inventory":
            print("resource counts", {k: len(v) for k, v in t.inventory().items()})
            print("environments", {k: v["status"] for k, v in state["environments"].items()})
            print("points", [v["status"] for v in state["points"].values()])
            return
        if command == "finish":
            require(all(env["status"] == "released" for env in state["environments"].values()), "environments not released")
            retained = a.reconcile(src)
            if retained["status"] == "ready":
                a.retire(src, retained["point_id"])
            require(a.reconcile(src)["status"] == "released", "source not released")
            expected = json.loads(baseline.read_text())["ids"]
            for item in state.get("retained", {}).values():
                require(item["status"] == "ready", "retained point not ready")
                expected["point"].append(item["point_id"])
                expected["disk"].extend(item["frozen"].values())
            actual = t.inventory()
            require(
                {key: sorted(value) for key, value in actual.items()}
                == {key: sorted(value) for key, value in expected.items()},
                "inventory mismatch",
            )
            require(a.verify_value(src, "base")["orders"] == [1105, 1106], "source orders mismatch")
            print("finish ok")
            return
        if command in ("release", "reconcile"):
            for key, row in state["environments"].items():
                if row["status"] != "released":
                    getattr(a, command)(t.intent(key))
            print("Completed", command)
            return
        point = a.reconcile(src)
        require(point["status"] == "ready", "Missing ready Point")
        pid = point["point_id"]
        if command == "advance":
            require(a.verify_value(src, "base")["orders"] == [1105], "Unexpected source state")
            a.prepare(src, advance=True)
            require(a.verify_value(src, "base")["orders"] == [1105, 1106], "Source advance failed")
            print("Source continued after capture")
            return
        if command == "reject":
            before = t.inventory()
            for fault in [*sorted(FENCES), "host", "nic"]:
                t.reject = fault
                try:
                    a.fork(t.intent("denied-" + fault), pid, p.valid_until)
                except ReviewRequired as e:
                    require(
                        str(e)
                        in (
                            "Physical isolation or pre-resume fence missing",
                            "Unfenced source interface",
                        ),
                        "Unexpected rejection",
                    )
                else:
                    raise AssertionError("Unsafe fork")
                require(t.inventory() == before, "Unexpected allocation")
                print("Rejected before allocation:", fault)
                commit(src, "rejected:" + fault, state)
            return
        if command == "lose-create":
            a.fork(t.intent("interrupted"), pid, p.valid_until)
            raise AssertionError("Expected interruption")
        if command == "lose-remove":
            a.release(t.intent("a"))
            raise AssertionError("Expected interruption")
        if command in ("cold", "a", "b", "c"):
            name = command
            if command == "cold" and command in state["environments"]:
                require(
                    state["environments"][command]["status"] == "released", "Prior cold control exists"
                )
                name += "-" + uuid4().hex[:8]
            started = time.monotonic()
            print("Forking", name, flush=True)
            row = a.fork(t.intent(name), pid, p.valid_until, cold=command == "cold")
            print("verified", name, "seconds", round(time.monotonic() - started, 2), flush=True)
            require(
                row["source_evidence"]["orders"] == [1105, 1106] and row["evidence"]["orders"] == [1105],
                "Order cut changed",
            )
            if t.docker:
                result = console(c, row["machine_id"], "probe", command)
                require(
                    set(result) == {"connection", "schedule", "retry"} and not any(result.values()),
                    "Witness reachable",
                )
                commit(src, "blocked-peer:" + name, state)
            if command == "cold":
                a.release(t.intent(name))
            elif name in ("a", "b"):
                a.verify_value(t.intent(name), name, write=True)
            else:
                a.verify_value(t.intent(name), "base")
            commit(src, "verified:" + name, state)
            return
        if command in ("check-all", "check-bc"):
            keys = "abc" if command == "check-all" else "bc"
            for key in keys:
                require(
                    a.verify_value(t.intent(key), key if key != "c" else "base")["orders"] == [1105],
                    "Wrong order cut",
                )
            require(a.verify_value(src, "base")["orders"] == [1105, 1106], "Source changed")
            require(a.reconcile(src)["point_id"] == pid, "Retained Point changed")
            try:
                a.retire(src, pid)
            except ReviewRequired as exc:
                require("live or uncertain" in str(exc), "Unexpected rejection")
            else:
                raise AssertionError("Live Point was lost")
            if command == "check-all":
                try:
                    a.fork(t.intent("no-slot"), pid, p.valid_until)
                except ReviewRequired as exc:
                    require("available VM slot" in str(exc), "Unexpected quota result")
                else:
                    raise AssertionError("Quota bypass")
            commit(src, "verified:" + command, state)
            print("Same file, row and key isolated", keys, "source and Point retained")
            return
        raise ValueError("Unknown trial command")


if __name__ == "__main__":
    os.umask(0o077)
    provider, layout = begin()
    try:
        with deadline(900):
            trial = Trial(provider.client, layout)
            for command in sys.argv[1:]:
                try:
                    exercise(trial, command)
                except InterruptedError as exc:
                    if str(exc) != "Deliberately dropped response":
                        raise
                    print("Interrupted", command)
    finally:
        provider.close()
