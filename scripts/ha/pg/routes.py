"""Opt-in source selection for three dedicated hosts with a same-NIC worker alias."""

import argparse
import ipaddress
import json
import os
import stat
import subprocess
from pathlib import Path

CONF = Path("/etc/relay-ha")
PRIVATE = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
UNSUPPORTED = {"via", "nexthops", "nhid", "encap"}
INDIRECT = UNSUPPORTED | {"gateway"}


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def config(name):
    path = CONF / name
    meta = path.lstat()
    require(
        stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022, "Unsafe config"
    )
    return path.read_text().strip()


def ip(*args):
    out = subprocess.check_output(
        ["ip", "-j", "-4", *args], env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, timeout=5
    )
    return json.loads(out) if out else []


def selected(dest):
    (route,) = ip("route", "get", dest)
    return route


def placement(layout, worker):
    nodes, index = layout["nodes"], layout["local"]
    require(
        isinstance(nodes, list) and len(nodes) == 3 and type(index) is int and 0 <= index < 3,
        "Invalid layout",
    )
    for addr in [*nodes, worker]:
        require(
            isinstance(addr, str) and any(ipaddress.IPv4Address(addr) in n for n in PRIVATE),
            "Expected private addresses",
        )
    require(len(set(nodes + [worker])) == 4, "Duplicate addresses")
    primary = nodes[index]
    addresses = [(nic["ifname"], addr) for nic in ip("address", "show") for addr in nic["addr_info"]]
    local = [(dev, a) for dev, a in addresses if a["local"] in nodes]
    require(len(local) == 1 and local[0][1]["local"] == primary, "Unexpected local control address")
    dev, own = local[0]
    # DHCP and a static /32 can both register the same alias on one NIC.
    require({d for d, a in addresses if a["local"] == worker} == {dev}, "Missing or ambiguous alias")
    subnet = ipaddress.IPv4Network((primary, own["prefixlen"]), strict=False)
    return nodes, primary, dev, subnet


def simple_path(route, dev):
    return (
        route.get("dev") == dev
        and route.get("table", "main") == "main"
        and route.get("type", "unicast") == "unicast"
        and not UNSUPPORTED.intersection(route)
    )


def peer_path(dest, route, dev, subnet, primary, worker):
    """Preserve either the directly connected path or the single DHCP default."""
    require(simple_path(route, dev), "Unexpected peer path")
    (link,) = ip("route", "get", "fibmatch", dest)
    gateway = route.get("gateway")
    if ipaddress.IPv4Address(dest) in subnet:
        require(gateway is None, "Unexpected gateway for a local peer")
    else:
        excluded = (primary, worker, str(subnet.network_address), str(subnet.broadcast_address))
        require(
            isinstance(gateway, str)
            and ipaddress.IPv4Address(gateway) in subnet
            and gateway not in excluded,
            "Missing or off-link gateway",
        )
        defaults = ip("route", "show", "table", "all", "exact", "0.0.0.0/0")
        require(len(defaults) == 1, "Expected one default route")
        for row in (defaults[0], link):
            require(
                simple_path(row, dev)
                and row.get("dst") in ("default", "0.0.0.0/0")
                and row.get("protocol") == "dhcp"
                and row.get("gateway") == gateway
                and row.get("prefsrc", worker) == worker,
                "Peer path differs from the DHCP default",
            )
        (link,) = ip("route", "get", "fibmatch", gateway)

    # networkd can install an explicit DHCP link route to the gateway itself.
    connected = link.get("dst") == str(subnet) and link.get("protocol") == "kernel"
    gateway_link = (
        gateway is not None
        and link.get("dst") in (gateway, gateway + "/32")
        and link.get("protocol") == "dhcp"
    )
    require(
        simple_path(link, dev)
        and link.get("scope") == "link"
        and "gateway" not in link
        and (connected or gateway_link),
        "Expected an on-link next hop",
    )
    return ("via", gateway, "dev", dev) if gateway else ("dev", dev, "scope", "link")


def correct(layout, worker):
    nodes, primary, dev, subnet = placement(layout, worker)
    changes = []
    for dest in nodes:
        route = selected(dest)
        if route.get("prefsrc") == primary:
            continue
        require(
            route.get("prefsrc") == worker and ipaddress.IPv4Address(worker) in subnet,
            "Unexpected source",
        )
        prefix = dest + "/32"
        exact = ip("route", "show", "table", "all", "exact", prefix)
        if dest == primary:
            # The resolved path uses lo. The underlying kernel route belongs to the NIC.
            require(
                route.get("dev") == "lo" and not INDIRECT.intersection(route) and len(exact) == 1,
                "Ambiguous local route",
            )
            expected = dict(
                type="local", table="local", protocol="kernel", scope="host", dev=dev, prefsrc=worker
            )
            require(
                expected.items() <= exact[0].items()
                and not INDIRECT.intersection(exact[0])
                and not exact[0].get("metric"),
                "Unexpected local route",
            )
            target = ("replace", "local", prefix, "table", "local", "dev", dev)
            changes.append((*target, "proto", "kernel", "scope", "host", "src", primary))
        else:
            require(not exact, "Unexpected host route")
            path = peer_path(dest, route, dev, subnet, primary, worker)
            changes.append(("add", prefix, *path, "src", primary))

    # Validate all three paths before touching any of them. Never overwrite a peer route.
    for args in changes:
        ip("route", *args)
    for dest in nodes:
        require(selected(dest).get("prefsrc") == primary, "Wrong preferred source after correction")


if __name__ == "__main__":
    require(os.geteuid() == 0, "Run as root on a dedicated host")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-worker", help="Verify the proposed local address without writing routes"
    )
    args = parser.parse_args()
    layout = json.loads(config("layout.json"))
    if args.check_worker is not None:
        placement(layout, args.check_worker)
    else:
        correct(layout, config("worker-ip"))
