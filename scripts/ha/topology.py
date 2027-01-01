"""Generate a three-voter, three-worker cluster with one local path to a shared RBD."""

import ipaddress
import re
from uuid import UUID


def cluster(public, controls, workers, devices, ids):
    if not (len(public) == len(controls) == len(workers) == len(devices) == 3 and len(ids) == 4):
        raise ValueError("Expected three placements, a namespace UUID and three host UUIDs")
    addresses = (*public, *controls, *workers)
    if any(type(x) is not str for x in (*addresses, *devices, *ids)):
        raise ValueError("Expected text addresses and identities")
    ips = [ipaddress.IPv4Address(x) for x in addresses]
    private = [ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    if len(set(ips)) != 9 or not all(any(x in net for net in private) for x in ips[3:]):
        raise ValueError("Invalid control and worker addresses")
    if len(set(ids)) != 4 or not all(str(UUID(x)) == x and UUID(x).int for x in ids):
        raise ValueError("Invalid storage identities")
    if not all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", x) for x in devices):
        raise ValueError("Invalid network interface")
    nguid = ids[0]
    config = f"""[release]
url = "https://storage.googleapis.com/virtax-releases"
version = "0.1.25"
[cluster]
name_servers = ["1.1.1.1", "8.8.8.8"]
[cluster.worker.storage.pools.relay]
nguid = "{nguid}"
"""
    for i in range(3):
        config += f"""
[[control]]
name = "ctl-{i}"
ssh = "ubuntu@{public[i]}"
at = "{controls[i]}"
"""
    for i in range(3):
        config += f"""
[[worker]]
name = "worker-{i}"
ssh = "ubuntu@{public[i]}"
at = "{workers[i]}"
outside = "{devices[i]}"
stretches = ["relay:{("0", "12GiB", "24GiB")[i]}..{(12, 24, 40)[i]}GiB"]
[worker.storage.target]
paths = ["{controls[i]}:4420"]
subsystem = "nqn.2026-12.dev.virtax:relay-ha-{nguid}"
host_nqn = "nqn.2026-12.dev.virtax:relay-worker-{ids[i + 1]}"
host_id = "{ids[i + 1]}"
"""
    return config
