"""Create and audit seven-day retention points: `hold` or `audit`.

Assumes the SDK has a read-only c.point.get(id). Audit uses it because
c.point.ready is treated as a mutating call. Restore and cleanup are out of scope.
"""
import secrets
import sys
import time
from pathlib import Path

from scripts.hub_virtax import guest, locked
from scripts.hub_virtax_boot import begin
from scripts.hub_virtax_trial import Trial

NAMES = ("a", "b")
DISKS = {"boot", "postgres", "redis"}
WEEK = 7 * 24 * 60 * 60


def need(condition):
    if not condition:
        raise RuntimeError("check failed")


def healthy(item):
    need(item.ready and not item.failed and not item.doubtful)


def source(c, env, placement):
    need(env["status"] == "active" and env["expires_at"] > time.time())
    need(set(env["disks"]) == DISKS and len(set(env["disks"].values())) == 3)
    need(set(env["networks"]) == {"lan"})
    vm = c.machine.get(env["machine_id"])
    need(vm.id == env["machine_id"])
    need(dict(vm.labels) == env["resources"]["machine"]["labels"])
    need(vm.on == placement.target_worker and vm.phase == "running")
    return vm


def read_guest(c, vm_id, name, challenge):
    evidence = guest(c, vm_id, "read", challenge)
    need(isinstance(evidence["memory"], str) and evidence["memory"])
    need(isinstance(evidence["markers"], dict))
    need(evidence["orders"] == [1105] and evidence["sync"] is False)
    need(evidence["value"] == name)
    return evidence


def check_point(c, point, record):
    healthy(point)
    need(point.id == record["point_id"] and point.of == record["machine_id"])
    need(dict(point.labels) == record["labels"])
    items = list(point.disks)
    need(len(items) == 3 and {d.name for d in items} == DISKS)
    frozen = {d.name: d.disk for d in items}
    need(len(set(frozen.values())) == 3)
    for disk_name, disk_id in frozen.items():
        disk = c.disk.get(disk_id)
        healthy(disk)
        need(disk.id == disk_id and disk.frozen)
        need(disk.size == record["sizes"][disk_name])
    return frozen


def hold(c, t, state, commit):
    t.verify()
    placement = t(t.intent("source"), "hold")
    retained = state.setdefault("retained", {})
    need(not any(name in retained for name in NAMES))
    environments = state["environments"]
    for name in NAMES:
        source(c, environments[name], placement)
    source_ids = {i for n in NAMES for i in environments[n]["disks"].values()}
    need(len(source_ids) == 6)
    used = set(source_ids)

    def journal(name, event):
        t.verify()
        commit(t.intent(name), event, state)

    for name in NAMES:
        env = environments[name]
        vm = source(c, env, placement)
        sizes = {k: c.disk.get(v).size for k, v in env["disks"].items()}
        challenge = secrets.token_hex(32)
        evidence = read_guest(c, vm.id, name, challenge)
        uid = secrets.token_hex(16)
        labels = {"relay-hub": t.trial, "hold": name, "batch": uid}
        record = retained[name] = {
            "status": "capturing", "uid": uid, "machine_id": vm.id,
            "labels": labels, "sizes": sizes, "challenge": challenge,
            "evidence": evidence, "deadline": time.time() + WEEK,
        }
        journal(name, "retain-intent")

        t.verify()
        source(c, env, placement)
        point = c.machine.capture(vm.id, labels=dict(labels))
        record["point_id"] = point.id
        journal(name, "retain-captured")

        t.verify()
        point = c.point.ready(point.id)
        frozen = check_point(c, point, record)
        need(not used.intersection(frozen.values()))
        used.update(frozen.values())
        source(c, env, placement)
        need(read_guest(c, vm.id, name, challenge) == evidence)
        need(record["deadline"] > time.time())
        record.update(frozen=frozen, status="ready")
        journal(name, "retain-ready")
        print(name, "ready", int(record["deadline"] - time.time()), len(frozen))


def audit(c, t, state):
    t.verify()
    used, results, expired = set(), [], False
    for name in NAMES:
        record = state["retained"][name]
        need(record["status"] == "ready")
        need(record["labels"] == {
            "relay-hub": t.trial, "hold": name, "batch": record["uid"]})
        if record["deadline"] <= time.time():
            results.append((name, "expired", 0, len(record["frozen"])))
            expired = True
            continue
        frozen = check_point(c, c.point.get(record["point_id"]), record)
        need(frozen == record["frozen"] and not used.intersection(frozen.values()))
        used.update(frozen.values())
        remaining = int(record["deadline"] - time.time())
        status = "ready" if remaining > 0 else "expired"
        expired |= remaining <= 0
        results.append((name, status, max(0, remaining), len(frozen)))
    for result in results:
        print(*result)
    need(not expired)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("hold", "audit"):
        raise SystemExit(2)
    try:
        provider, layout = begin()
        try:
            c = provider.client
            t = Trial(c, layout)
            with locked(Path("exercise")) as (state, commit):
                if sys.argv[1] == "hold":
                    hold(c, t, state, commit)
                else:
                    audit(c, t, state)
        finally:
            provider.close()
    except Exception:
        # Silent failure: SDK errors could expose hosts or credentials.
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
