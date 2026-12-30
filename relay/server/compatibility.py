"""Offline workspace fixtures. Looking up a candidate never contacts a host."""

import re

SDK = "0.1.25"
GIB = 1 << 30


def host_checks(kernel, arch, page_size, memory, kvm, module):
    """Screen an existing installation. No device open, build or module load."""
    match = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)*(?:[-+_][\w.+-]*)?", kernel)
    supported = bool(match and tuple(map(int, match.groups())) >= (6, 17))
    return [
        dict(
            label="Linux kernel",
            ok=supported,
            detail=f"Linux {match[1]}.{match[2]}" if supported else "Requires Linux 6.17 or newer",
        ),
        dict(
            label="Processor",
            ok=arch == "x86-64" or (arch == "arm64" and page_size == 4096),
            detail="x86-64 or arm64 with 4 KiB pages",
        ),
        dict(label="Host memory", ok=memory >= 6 * GIB, detail="Relay trial floor of 6 GiB"),
        dict(label="KVM device", ok=kvm, detail="/dev/kvm present" if kvm else "Device unconfirmed"),
        dict(
            label="Host module",
            ok=module,
            detail="virtax_host loaded" if module else "virtax_host not detected",
        ),
    ]


def catalog(tenant: str) -> list[dict]:
    """Return fresh JSON data. Only the two demo workspaces have an inventory."""
    if tenant not in ("atlas", "cedar"):
        raise ValueError("Unknown demo workspace")
    name = tenant.capitalize()

    def node(pool, index):
        return dict(
            id=f"{tenant}-{pool}-{index}",
            name=f"{name} {pool} {index}",
            arch="x86-64",
            cpu=4,
            memory_mib=8192,
        )

    def host(compatible):
        kernel = "6.17" if compatible else "6.8"
        checks = host_checks(kernel, "x86-64", 4096, 8 * GIB, True, compatible)
        return dict(
            id="linux" if compatible else "incompatible",
            kind="host",
            name=f"{name} Linux" if compatible else "Legacy host",
            version=f"Linux {kernel}",
            compatible=all(item["ok"] for item in checks),
            checks=checks,
            capabilities=["Single worker", "Pause and resume"] if compatible else [],
            nodes=[node("linux", 1)] if compatible else [],
        )

    cluster = dict(
        id="cluster",
        kind="cluster",
        name=f"{name} cluster",
        version=f"Virtax {SDK}",
        compatible=True,
        checks=[
            dict(label="Version", ok=True, detail=f"Control and workers on {SDK}"),
            dict(label="Control", ok=True, detail="One elected leader"),
            dict(label="Placement", ok=True, detail="Two workers accepting jobs"),
            dict(label="Storage", ok=True, detail="Space available above the pool reserve"),
        ],
        capabilities=["Worker selection", "Parallel jobs", "Pause and resume"],
        nodes=[node("cluster", 1), node("cluster", 2)],
    )
    return [cluster, host(True), host(False)]
