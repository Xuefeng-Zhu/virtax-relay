"""Inspect this host or its existing local Virtax control. Never register or link compute."""

import json
import os
import re
import stat
import sys
from ipaddress import IPv4Address
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.compatibility import GIB, SDK, host_checks  # noqa: E402

# The official 0.1.25 manifest identifies the cluster code by source build,
# independently of the Python package version. See docs/compute-check.md.
CLUSTER_BUILD = "14b855de77d891b0"
CLUSTER_RULES = range(5, 14)


def host():
    system = os.uname()
    if system.sysname != "Linux":
        return [dict(label="Operating system", ok=False, detail="Worker requires Linux")]
    page = os.sysconf("SC_PAGE_SIZE")
    arch = {"x86_64": "x86-64", "aarch64": "arm64"}.get(system.machine)
    try:
        kvm = stat.S_ISCHR(os.stat("/dev/kvm").st_mode)
    except FileNotFoundError:
        kvm = False
    return host_checks(
        system.release,
        arch,
        page,
        os.sysconf("SC_PHYS_PAGES") * page,
        kvm,
        Path("/sys/module/virtax_host").is_dir(),
    )


def cluster_checks(cluster, single):
    """Only public SDK reads. Return neither node identifiers nor provider messages."""
    return cluster_report(cluster, single)[0]


def cluster_report(cluster, single):
    """Reuse each read once for local placement checks. Never log the raw responses."""
    version, nodes, pool = cluster.version(), cluster.nodes(), cluster.pool()
    workers = [n for n in nodes.members if n.kind == "worker"]
    leader = len(nodes.controls) == 1 and nodes.leader and nodes.controls[0].name == nodes.leader
    unique = len({worker.name for worker in workers}) == len(workers)
    count = len(workers) == 1 if single else len(workers) >= 2
    checks = []

    def check(label, ok, detail):
        checks.append(dict(label=label, ok=ok, detail=detail))

    control = nodes.controls[0] if leader else None
    check("Control", bool(control and not control.held), "One elected local control, no hold")
    check("Topology", count and unique, "One worker" if single else "Two or more distinct workers")
    compatible = None
    if version.differing or (control and control.build and control.build != version.build):
        compatible = False
    elif control and control.build:
        if version.build in (CLUSTER_BUILD, SDK, f"v{SDK}"):
            compatible = version.rules in CLUSTER_RULES
        elif re.fullmatch(r"v?\d+\.\d+\.\d+", version.build):
            compatible = False
    check("Version", compatible, f"Uniform {SDK} cluster build and supported rules required")
    for index, worker in enumerate(workers, 1):
        prefix = f"Worker {index}"
        allowed = (
            worker.health == "alive"
            and worker.membership == "serving"
            and worker.placement == "included"
            and not worker.held
        )
        check(prefix, allowed, "Alive, serving, included and free of holds required")
        rules = worker.applies
        matches = None
        if rules and worker.build:
            matches = worker.build == version.build and rules.from_ <= version.rules <= rules.to
        check(f"{prefix} build", matches, "Same control build and applicable cluster rules")
        has = worker.has
        if has is None:
            supported = None
        else:
            supported = has.architecture == "x86-64" or (
                has.architecture == "arm64"
                and bool({"gic-v2", "gic-v3"}.intersection(has.interrupt_controllers))
            )
        check(f"{prefix} CPU", supported, "x86-64 or arm64 with a supported interrupt controller")
        counts = worker.cpus, worker.memory_total, worker.memory_in_use
        room = None
        if all(type(n) is int and n >= 0 for n in counts):
            room = worker.cpus >= 1 and worker.memory_total - worker.memory_in_use >= GIB
        check(f"{prefix} resources", room, "One CPU and 1 GiB reported headroom required")
    valid = pool.reserve >= 0 and all(0 <= v.used <= v.size for v in pool.volumes)
    free = sum(v.size - v.used for v in pool.volumes) - pool.reserve
    check("Storage", free > 0 if valid else None, "Positive pool space above reserve required")
    return checks, version, nodes, pool


def configured():
    # Reject remote modes before constructing the existing provider. It enforces
    # a private IP assigned here, a loopback route, no proxy and a pinned dial.
    address = os.getenv("VIRTAX_API", "")
    if sys.platform != "linux" or str(IPv4Address(address)) != address:
        raise ValueError
    if bool(os.getenv("RELAY_ONE_SERVER_ID")) == bool(os.getenv("RELAY_CLUSTER_ID")):
        raise ValueError
    import virtax

    from scripts.resident_native import deadline
    from server.native import NativeProvider

    if virtax.__version__ != SDK:
        return [dict(label="Python SDK", ok=False, detail=f"Requires {SDK}")]
    with deadline(15):
        provider = NativeProvider()
        try:
            if not provider.endpoint.startswith(("one-server:", "cluster:")):
                raise ValueError
            provider._verify_topology("inspect", {})
            return cluster_checks(provider.client.cluster, provider.endpoint.startswith("one-server:"))
        finally:
            provider.close()


def main(argv):
    if argv not in (["--host"], ["--configured"]):
        print("Usage: compute_check.py --host | --configured", file=sys.stderr)
        return 2
    local = argv == ["--host"]
    try:
        checks = host() if local else configured()
    except Exception:
        # Even a library failure may contain an endpoint, account or provider text.
        checks = [dict(label="Observation", ok=None, detail="Local configuration or read unavailable")]
    flags = [c["ok"] for c in checks]
    code = 2 if None in flags else 1 if False in flags else 0
    print(
        json.dumps(
            dict(
                source="local_host" if local else "local_control",
                assessment=("checks_passed", "blocked", "inconclusive")[code],
                checks=checks,
                unverified=[
                    "KVM execution",
                    "Point durability",
                    "VM placement",
                    "move",
                    "host-loss recovery",
                ],
            ),
            indent=2,
        )
    )
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
