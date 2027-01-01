# Assumptions: the boot device is named "boot", and each *.id file holds one bare ID.
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import virtax

from scripts.hub_virtax import guest, locked
from scripts.hub_virtax_boot import begin
from scripts.hub_virtax_retention import WEEK, audit
from scripts.hub_virtax_trial import Trial

DISKS = ("boot", "postgres", "redis")
ROLES = ("northwind-source", "peer", "helper")


def require(ok):
    if not ok:
        raise RuntimeError("guard")


def mutate(t, state, commit, name, action, record, guard=lambda: None):
    t.verify()
    commit(t.intent(name), "before", state)
    guard()  # Last check before the mutation.
    result = action()
    record(result)
    t.verify()
    commit(t.intent(name), "after", state)
    return result


def restore(c, t, state, commit):
    audit(c, t, state)
    require(set(state["retained"]) == {"a", "b"})
    protected = {i for r in state["retained"].values() for i in r["frozen"].values()}

    for key in ("a", "b"):
        saved = state["retained"][key]
        batch = uuid.uuid4().hex
        entry = state.setdefault("restores", {})[batch] = {
            "retained": key,
            "disks": {},
            "removed": [],
            "success": False,
        }

        def live():
            require(time.time() < saved["deadline"])

        def labels(part):
            return {"relay-hub": t.trial, "audit": batch, "part": part}

        def step(name, action, record, guard=lambda: None):
            def check():
                guard()
                live()

            live()
            return mutate(t, state, commit, name, action, record, check)

        copies = {}
        for name in DISKS:
            disk = step(
                "copy",
                lambda: c.disk.copy(saved["frozen"][name], labels=labels(name), wait=True),
                lambda d: entry["disks"].update({name: d.id}),
            )
            require(disk.ready and not disk.failed and not disk.frozen)
            require(disk.labels == labels(name) and disk.id not in protected)
            copies[name] = disk.id

        net = step(
            "network",
            lambda: c.network.create(labels=labels("net")),
            lambda n: entry.update(network=n.id),
        )

        def isolated():
            current = c.network.get(net.id)
            require(current.labels == labels("net") and current.extern is None)
            require(not c.machine.list(network=net.id))

        require(net.labels == labels("net") and net.extern is None)
        isolated()
        live()
        devices = [virtax.BlockDevice(name=n, disk=copies[n]) for n in DISKS[1:]]
        devices.append(virtax.NetDevice(name="lan", network=net.id, egress=False))
        vm = step(
            "create",
            lambda: c.machine.create(
                virtax.FromPoint(point=saved["point_id"], disk=copies["boot"]),
                on="worker-1",
                devices=devices,
                labels=labels("vm"),
            ),
            lambda v: entry.update(machine=v.id),
            isolated,
        )

        end = time.monotonic() + 90
        while True:
            live()
            current = c.machine.get(vm.id)
            require(time.monotonic() < end)
            if current.phase == "running":
                break
            time.sleep(1)

        def verified():
            m = c.machine.get(vm.id)
            require(m.labels == labels("vm") and m.on == "worker-1")
            require(not c.port.list(machine=vm.id))
            by_name = {d.name: d for d in m.shape.devices}
            require(len(m.shape.devices) == 4 and set(by_name) == {*DISKS, "lan"})
            require(all(by_name[n].disk == copies[n] for n in DISKS))
            require(by_name["lan"].network == net.id and by_name["lan"].egress is False)

        verified()
        require(guest(c, vm.id, "read", saved["challenge"]) == saved["evidence"])
        live()
        entry["success"] = True
        step(
            "stop-restore",
            lambda: c.machine.stop(vm.id, force=True, wait=True),
            lambda _: None,
            verified,
        )

        def remove(api, ident, part):
            def owned():
                require(ident not in protected)
                require(api.get(ident).labels == labels(part))

            step("remove", lambda: api.remove(ident), lambda _: entry["removed"].append(ident), owned)

        remove(c.machine, vm.id, "vm")
        for name in DISKS:
            remove(c.disk, copies[name], name)
        remove(c.network, net.id, "net")
        for api in (c.machine, c.disk, c.network):
            require(not api.list(labels={"audit": batch}))
        audit(c, t, state)
    print("restored=2")


def stopped(m):
    return m.phase == "stopped" and not m.on


def identify(t, layout, m):
    hub, role = m.labels.get("relay-hub"), m.labels.get("hub-role")
    require(hub in {t.trial, "trial-" + layout["ids"][0]} and role in ROLES)
    base = Path(".") if hub == t.trial else Path("..")
    require((base / (role + ".id")).read_text().strip() == m.id)
    return role


def stop(c, t, layout, state, commit):
    found = [(identify(t, layout, m), m.id) for m in c.machine.list()]
    count = 0
    for role, ident in sorted(found, key=lambda x: ROLES.index(x[0])):
        current = c.machine.get(ident)
        require(identify(t, layout, current) == role)
        if stopped(current):
            continue
        mutate(
            t,
            state,
            commit,
            "stop",
            lambda: c.machine.stop(ident, force=False, grace=timedelta(seconds=60), wait=True),
            lambda _: state.setdefault("stops", {}).update({ident: role}),
            lambda: require(identify(t, layout, c.machine.get(ident)) == role),
        )
        count += 1
    print(f"stopped={count}")


def check(c, t, state):
    t.verify()
    machines = c.machine.list()
    require(all(stopped(m) for m in machines))
    require(not c.port.list())
    audit(c, t, state)
    print(f"machines={len(machines)} retained={len(state['retained'])}")


def incident_points(c, t, source, rolling):
    """Read-only pre/post shutdown guard for two incident cuts. Never creates a guest."""
    t.verify()
    (original,) = [p for p in source["points"].values() if p["status"] == "ready"]
    (later,) = [p for p in rolling["points"].values() if p["status"] == "ready"]
    require(original["disks"] == later["disks"] and not c.port.list())
    require({p.id for p in c.point.list()} == {original["point_id"], later["point_id"]})
    cuts = []
    seen = set(original["disks"].values())
    require(len(seen) == 3 and set(original["disks"]) == set(DISKS))
    for label, row in (("original", original), ("incident", later)):
        point = c.point.get(row["point_id"])
        require(point.id == row["point_id"] and point.made.utcoffset() is not None)
        require(point.ready and not point.failed and not point.doubtful)
        require(point.of == row["machine_id"] == t.source_id)
        require(point.labels == row["resources"]["point"]["labels"])
        require(point.labels["relay-hub"] == t.trial)
        require(len(point.disks) == 3 and {d.name for d in point.disks} == set(DISKS))
        for entry in point.disks:
            disk = c.disk.get(entry.disk)
            require(disk.id == entry.disk and disk.id not in seen)
            seen.add(disk.id)
            require(disk.id == row["frozen"][entry.name] and disk.frozen and disk.ready)
            require(not disk.failed and not disk.doubtful and not disk.lost)
            require(disk.size == c.disk.get(row["disks"][entry.name]).size)
        cuts.append((label, point.made.astimezone(timezone.utc)))

    # Compare both cuts at one instant after inventory verification, even when one expired.
    observed = datetime.fromtimestamp(time.time(), timezone.utc)
    require(cuts[0][1] < cuts[1][1] <= observed)
    expired = False
    for label, made in cuts:
        end = made + timedelta(seconds=WEEK)
        status = "expired" if observed >= end else "retained"
        print(
            label,
            "created",
            made.isoformat(),
            "expires",
            end.isoformat(),
            "observed",
            observed.isoformat(),
            "disks=3",
            status,
        )
        expired |= observed >= end
    require(not expired)


def main():
    require(
        len(sys.argv) == 2
        and sys.argv[1] in {"restore", "stop", "check", "incident-stop", "incident-check"}
    )
    command = sys.argv[1]
    provider, layout = begin()
    try:
        c = provider.client
        t = Trial(c, layout)
        t.verify()
        with locked(Path("exercise")) as (state, commit):
            if command.startswith("incident-"):
                with locked(Path("incident-measurement/journal")) as (rolling, _):
                    incident_points(c, t, state, rolling)
                    if command == "incident-stop":
                        stop(c, t, layout, state, commit)
                        incident_points(c, t, state, rolling)
                    require(all(stopped(m) for m in c.machine.list()))
                    print("incident-only, all guests stopped, no public ports")
            elif command == "restore":
                restore(c, t, state, commit)
            else:
                if command == "stop":
                    stop(c, t, layout, state, commit)
                check(c, t, state)
    finally:
        provider.close()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        print("failed", file=sys.stderr)
        sys.exit(1)
