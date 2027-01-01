"""Compare the two retained Docker cuts with the writer and witness stopped.

Read-only fixed console checks in disposable copies. Neither legacy capture
retains a challenge. Never admit a copy, detach replication or send a write.
"""

import copy
import json
import secrets
import sys
import time
from pathlib import Path

from scripts.hub_virtax import console, locked
from scripts.hub_virtax_boot import begin, read
from scripts.hub_virtax_guest import SERVICES
from scripts.hub_virtax_resume import WEEK, identify, stopped
from scripts.hub_virtax_rolling import MIN_FREE, pool
from scripts.hub_virtax_trial import Trial
from scripts.hub_virtax_wake import inspect
from server.hub_virtax import FENCES, HubVirtax, Placement, devices, require
from server.provider import Pending


class Quarantine(HubVirtax):
    def _source(self, p):
        m = self.client.machine.get(p.source_id)
        require(
            m.id == p.source_id
            and stopped(m)
            and m.wanted == "stopped"
            and m.labels == {"relay-hub": p.trial_id, "hub-role": "northwind-source"},
            "Original guest changed",
        )
        disks, nets = devices(m.shape)
        require(
            nets.keys() == {"lan"}
            and nets["lan"].network == read("synthetic")
            and nets["lan"].egress is False,
            "Original NIC changed",
        )
        return m, disks, nets

    def observe(self, intent, point_id, expires):
        started = time.monotonic()
        p, retained, row, m = self._restore_isolated(intent, point_id, expires, cold=False)
        require(
            "challenge" not in retained and row["status"] != "active",
            "Only the two legacy cuts may be sampled",
        )

        def probe(key, arg=""):
            self._check_clone(self._admit(intent, "inspect", target=True), row)
            return self.guest(m.id, key, arg)

        require(
            probe("status") == dict(stage="ready", state="active", daemon="active"), "Guest not ready"
        )
        receipt = dict(
            point_id=point_id,
            machine_id=m.id,
            host=p.target_worker,
            orders=None,
            services=None,
            status_seconds=round(time.monotonic() - started, 3),
            status="ready",
            verified_memory=False,
            investigable=False,
            detached=False,
            clock_and_ttl="unverified",
        )
        try:
            health = probe("health")
        except Pending:
            receipt["health"] = "unavailable"
        else:
            require(
                health.get("ok") is True
                and health["services"] == list(SERVICES)
                and type(health["orders"]) is int,
                "Incomplete guest health",
            )
            receipt.update(orders=health["orders"], services=len(health["services"]), health="returned")
        try:
            sample = probe("read", secrets.token_hex(32))
        except Pending:
            receipt["sample"] = "unavailable"
        else:
            receipt.update(
                sample="returned",
                order_ids=sample["orders"],
                sync=sample["sync"],
                backlog=sample["backlog"],
                cache=sample["cache"],
            )
        self._check_clone(self._admit(intent, "inspect", target=True), row)
        return receipt


def placement(t, state, intent, action):
    t.verify()
    require(
        intent.lease == t.lease
        and intent.actor_id == "northwind-lab"
        and intent.generation == t.generation
        and intent.source_id == t.source_id
        and not t.client.port.list(),
        "Changed lab scope",
    )
    resources = state["environments"].get(intent.environment_id, {}).get("resources", {})
    slot = resources.get("machine")
    clones = 0
    for machine in t.client.machine.list():
        if slot and machine.labels == slot["labels"] and slot["id"] in (None, machine.id):
            clones += 1
        else:
            identify(t, t.layout, machine)
            require(stopped(machine) and machine.wanted == "stopped", "Other guest running")
    require(clones <= 1 and (action != "create-machine" or not clones), "Guest limit")
    return Placement(
        t.trial,
        t.source_id,
        "worker-0",
        t.layout["subjects"][1],
        t.layout["deadline"],
        "worker-1",
        t.layout["subjects"][2],
        1,
        frozenset(FENCES),
        frozenset({"lan"}),
    )


def exercise(t, source, rolling, state, commit, cleanup):
    cuts = []
    for ledger in (source, rolling):
        (cut,) = [r for r in ledger["points"].values() if r["status"] == "ready"]
        cuts.append(cut)
    points = {r["operation_id"]: copy.deepcopy(r) for r in cuts}
    if not cleanup:
        require(not state, "Reused reservation")
        inspect(t, source, rolling)
        require(
            min(t.layout["deadline"], t.client.point.get(cuts[0]["point_id"]).made.timestamp() + WEEK)
            > time.time() + 480,
            "Insufficient window",
        )
        state.update(binding=source["binding"], inventory=t.inventory(), points=points, observations=[])
        commit(t.intent("original"), "quarantine", state)
    require(
        state["binding"] == source["binding"] == rolling["binding"]
        and state["points"].keys() == points.keys()
        and all(state["points"][k]["point_id"] == v["point_id"] for k, v in points.items()),
        "Changed source",
    )
    adapter = Quarantine(
        t.client,
        state=state,
        journal=commit,
        guard=lambda i, a: placement(t, state, i, a),
        guest=lambda *a: console(t.client, *a),
    )
    for role, cut in zip(("original", "incident"), cuts, strict=True):
        op = t.intent(role)
        try:
            if not cleanup:
                room = pool(t.client)["hosts"]["worker-1"]
                require(
                    room["limit"] - room["used"] >= MIN_FREE + (4 << 30)
                    and t.fingerprints[2]["available_kib"] >= 6 * 1024**2,
                    "Target pressure",
                )
                receipt = adapter.observe(op, cut["point_id"], t.layout["deadline"])
                print(role, json.dumps(receipt, sort_keys=True), flush=True)
                state["observations"].append(receipt)
                commit(op, "observed", state)
        finally:
            if role in state["environments"]:
                adapter.release(op)
        if not cleanup:
            require(t.inventory() == state["inventory"], "Inventory drift")
            inspect(t, source, rolling)
    require(t.inventory() == state["inventory"], "Outstanding inventory")
    inspect(t, source, rolling)
    commit(t.intent("original"), "inventory-restored", state)
    print("Original inventory restored", flush=True)
    if not cleanup:
        counts = [r["orders"] for r in state["observations"]]
        require(None not in counts, "Order count unavailable")
        require(counts == [1, 2], "Order count mismatch")


def main():
    args = sys.argv[1:]
    require(
        args in (["exercise"], ["cleanup"], ["recheck"], ["cleanup", "recheck"]),
        "Expected exercise, recheck or cleanup [recheck]",
    )
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        base = Path("incident-measurement")
        path = base / "quarantine" / str(layout["deadline"])
        cleanup = args[0] == "cleanup"
        with (
            locked(Path("exercise")) as (source, _),
            locked(base / "journal") as (rolling, _),
        ):
            if args[-1] == "recheck":
                if not cleanup:
                    require((path / "ledger.json").is_file(), "Missing prior quarantine trial")
                    with locked(path) as (prior, _):
                        require(
                            prior["inventory"] == t.inventory()
                            and prior["binding"] == source["binding"]
                            and set(prior["environments"]) == {"original", "incident"}
                            and all(
                                row["status"] == "released" for row in prior["environments"].values()
                            ),
                            "Prior quarantine incomplete",
                        )
                path = path / "recheck"
            require((path / "ledger.json").exists() == cleanup, "Check outstanding quarantine inventory")
            with locked(path) as (state, commit):
                exercise(t, source, rolling, state, commit, cleanup)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
