"""Cross-check two restores of the original Northwind cut after a source reboot."""

import copy
import hashlib
import json
import os
import secrets
import sys
import time
from dataclasses import replace
from pathlib import Path

from scripts.hub_virtax import console, guest, locked
from scripts.hub_virtax_boot import begin, read
from scripts.hub_virtax_receiver import canaries, web
from scripts.hub_virtax_resume import WEEK, incident_points, stopped
from scripts.hub_virtax_rolling import INCIDENT, MIN_FREE, pool
from scripts.hub_virtax_trial import Trial
from scripts.hub_virtax_wake import window_journal
from server.hub_virtax import HubVirtax, require

ROLES = ("a", "b")
PAIR = Path("incident-measurement/isolated-pair")


def pair_journal(t, source, cleanup):
    (cut,) = [r for r in source["points"].values() if r["status"] == "ready"]

    def review(state, event):
        require(
            state["binding"] == source["binding"] and state["origin"] == cut["point_id"],
            "Wrong retained source",
        )
        rows = state.get("environments", {})
        require(rows.keys() <= set(ROLES), "Unexpected clone")
        ends = {row["expires_at"] for row in rows.values()}
        if "deadline" in state:
            ends.add(state["deadline"])
        require(len(ends) == 1, "Missing or conflicting pair deadlines")
        if rows:
            require(state["target"] == ["worker-1", t.layout["subjects"][2]], "Wrong clone host")
        for role, row in rows.items():
            require(
                row["environment_id"] == role
                and row["generation"] == t.generation
                and row["point_id"] == state["origin"],
                "Wrong clone identity",
            )
        # The first trial ended with the last release, before the separate
        # inventory receipt existed. Require evidence for both restores there.
        legacy = (
            "deadline" not in state
            and event == "released"
            and state.get("verified")
            and set(rows) == set(ROLES)
        )
        if legacy and not cleanup:
            require(t.inventory() == state["inventory"], "Legacy inventory drift")
        complete = event == "inventory-restored" or legacy
        return ends.pop(), complete and all(r["status"] == "released" for r in rows.values())

    return window_journal(PAIR, t.layout["deadline"], review, cleanup=cleanup)


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class OriginalCut(HubVirtax):
    """The frozen writer predates the restart. Check the two guest nonces independently."""

    def _probe_pair(self, p, retained, clone):
        challenge = self.state["pair_challenge"]
        return challenge, retained["evidence"], self._observe_guest(clone, challenge)

    def _verify_copy(self, original, restored, retained, cold):
        # The original W1 journal retained a response but not the original random
        # challenge. Only compare the durable content here. Prove memory separately.
        require(
            not cold
            and original == retained["evidence"]
            and original["sync"] is True
            and original["orders"] == original["backlog"] == [1105]
            and original["cache"] == "pending"
            and original["value"] == "base"
            and restored == dict(original, memory=restored["memory"]),
            "Original order, disks or sync configuration changed",
        )

    def _verify_source_sync(self, p, retained, challenge):
        require(self.guest(p.source_id, "replication", "")["sync"] is True, "Source lost protection")
        self._safe_point(p, retained)


def compare_copies(adapter, rows, first_nonce):
    require(len(rows) == 2, "Both restores required")
    a, b = rows
    require(
        a["machine_id"] != b["machine_id"]
        and a["point_id"] == b["point_id"]
        and a["evidence"] == b["evidence"]
        and set(a["networks"].values()).isdisjoint(b["networks"].values())
        and set(a["disks"].values()).isdisjoint(b["disks"].values()),
        "Restore identity, memory or isolation mismatch",
    )
    second = secrets.token_hex(32)
    require(second != first_nonce, "Repeated challenge")
    replies = [adapter._observe_guest(row["machine_id"], second) for row in rows]
    require(
        replies[0] == replies[1]
        and replies[0]["memory"] != a["evidence"]["memory"]
        and replies[0] == dict(a["evidence"], sync=False, memory=replies[0]["memory"]),
        "Guest did not answer both challenges or the copy retained a sync dependency",
    )
    return dict(
        challenges=2,
        matches=2,
        original_nonce_available=False,
        restored_orders=replies[0]["orders"],
        backlog=replies[0]["backlog"],
        cache=replies[0]["cache"],
        marker_digest=fingerprint(replies[0]["markers"]),
        detached=True,
    )


def authorized(t, state, intent, action):
    p = t(intent, action)
    allowed = {t.source_id, read("peer")}
    require(not t.client.port.list(), "Unexpected public port")
    for m in t.client.machine.list():
        if m.id in allowed or (stopped(m) and m.wanted == "stopped"):
            continue
        match = [
            r["resources"]["machine"]
            for r in state["environments"].values()
            if "machine" in r["resources"] and r["resources"]["machine"]["labels"] == m.labels
        ]
        require(len(match) == 1 and match[0]["id"] in (None, m.id), "Unrelated running machine")
        allowed.add(m.id)
    require(len(allowed) <= 4 and (action != "create-machine" or len(allowed) < 4), "Guest limit")
    return replace(p, slots=2)


def live(t):
    t(t.intent("source"), "read")
    require(web(t)["orders"] == INCIDENT, "Unexpected source orders")
    stream = console(t.client, t.source_id, "replication", "")
    require(stream["sync"] and stream["policy"] and stream["through"], "No synchronous receiver")


def exercise(t, source, rolling, state, commit, cleanup):
    c = t.client
    require(t.docker, "Only the original Docker lab")
    incident_points(c, t, source, rolling)
    (original,) = [r for r in source["points"].values() if r["status"] == "ready"]
    pid = original["point_id"]
    if cleanup:
        require(
            state and state["origin"] == pid and state["binding"] == source["binding"], "Wrong journal"
        )
    else:
        require(not state, "Inspect existing journal before reuse")
        live(t)
        target = pool(c)["hosts"]["worker-1"]
        require(
            target["limit"] - target["used"] >= MIN_FREE
            and t.fingerprints[2]["available_kib"] >= 8 * 1024**2,
            "Target pressure",
        )
        require(
            min(t.layout["deadline"], c.point.get(pid).made.timestamp() + WEEK) > time.time() + 600,
            "Short window",
        )
        require(
            set(console(c, t.source_id, "probe", "source").values()) == {True}, "Witness unavailable"
        )
        baseline = canaries(t)
        state.update(
            origin=pid,
            binding=source["binding"],
            deadline=t.layout["deadline"],
            points={original["operation_id"]: copy.deepcopy(original)},
            inventory=t.inventory(),
            pair_challenge=secrets.token_hex(32),
        )
        commit(t.intent("source"), "bounded-pair", state)
    api = OriginalCut(
        c,
        state=state,
        guard=lambda i, action: authorized(t, state, i, action),
        journal=commit,
        guest=lambda *args: guest(c, *args),
    )
    try:
        if not cleanup:
            rows = []
            for role in ROLES:
                start = time.monotonic()
                row = api.fork(t.intent(role), pid, t.layout["deadline"])
                print(
                    "verified disks",
                    role,
                    "restore_seconds",
                    round(time.monotonic() - start, 3),
                    flush=True,
                )
                blocked = console(c, row["machine_id"], "probe", role)
                require(
                    blocked == dict(connection=False, schedule=False, retry=False), "Witness reachable"
                )
                rows.append(row)
            for role in ROLES:
                api.reconcile(t.intent(role))
            result = compare_copies(api, rows, state["pair_challenge"])
            require(baseline == canaries(t), "Witness changed")
            live(t)
            require(all(console(c, t.source_id, "probe", "source").values()), "Lost positive control")
            require(len(canaries(t)) == len(baseline) + 3, "Unverified receipt delta")
            result.update(
                isolation_checks=6,
                foreign_deliveries=0,
                peak_guests=4,
                source_orders=INCIDENT,
                source_sync=True,
                workers=["worker-0", "worker-1"],
            )
            state["verified"] = result
            commit(t.intent("source"), "pair-verified", state)
    finally:
        for role in reversed(ROLES):
            if role in state["environments"]:
                api.release(t.intent(role))
        require(t.inventory() == state["inventory"], "Inventory drift")
        incident_points(c, t, source, rolling)
        commit(t.intent("source"), "inventory-restored", state)
        print("prior inventory restored", flush=True)
    if not cleanup:
        print(json.dumps(state["verified"], sort_keys=True))


def main():
    require(sys.argv[1:] in (["exercise"], ["cleanup"]), "Expected exercise or cleanup")
    os.umask(0o077)
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        cleanup = sys.argv[1] == "cleanup"
        with (
            locked(Path("exercise")) as (source, _),
            locked(Path("incident-measurement/journal")) as (rolling, _),
            locked(pair_journal(t, source, cleanup)) as (state, commit),
        ):
            exercise(t, source, rolling, state, commit, cleanup)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
