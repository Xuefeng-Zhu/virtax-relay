"""Prepare a fresh disposable Linux controller and two pre-authorized Virtax workers.

Run from the controller's private trial directory. Never adopts existing storage.
No cloud API is invoked. Only the controller's explicitly named private address
can be used for NVMe/TCP. The SSH identity and known hosts must be pre-provisioned.
"""

import argparse
import fcntl
import ipaddress
import json
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path

SIZE = 40 << 30
CFG = Path("/sys/kernel/config/nvmet")
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12")))
FILES = {
    "virtax-install": "6f7b296535f7be5532ef36ec6c1cd4a7548fe6c234a964a369e7cb3bdd01fba4",
    "manifest.json": "ccbfb2895892a320bbf43e5cc1ff511e77583ad4c43e63d2b342d9c96cec0565",
    "virtax-0.1.25-py3-none-any.whl": "89c8ea72b0e692b3efe268842357ff7b7f2bacf8f831ce911410307e587b4bd5",
    "ubuntu.img": "3deac6366b7ab3a2f0c60e96292362ec707ea245c8a5d3cbdff02f5afaa6f1c0",
}


def require(ok):
    if not ok:
        raise ValueError("Lab setup invariant failed")


def check(layout):
    for field in ("devices", "subjects", "addresses", "ids"):
        require(len(layout[field]) == 3)
    for field in ("subjects", "addresses", "ids"):
        require(len(set(layout[field])) == 3)
    for host in layout["subjects"]:
        require(re.fullmatch("[0-9a-f]{64}", host))
    for addr in layout["addresses"]:
        ip = ipaddress.IPv4Address(addr)
        require(any(ip in n for n in PRIVATE) and ip not in ipaddress.ip_network("10.64.0.0/10"))
    for dev in layout["devices"]:
        require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", dev))
    for identity in layout["ids"]:
        require(str(uuid.UUID(identity)) == identity and uuid.UUID(identity).int)
    require(type(layout["deadline"]) is int and time.time() < layout["deadline"])


def names(layout):
    nguid, worker1, worker2 = layout["ids"]
    return "nqn.2026-12.dev.virtax:relay-lab-" + nguid, [
        "nqn.2026-12.dev.virtax:relay-worker-" + identity for identity in (worker1, worker2)
    ]


def toml(layout):
    check(layout)
    sub, hosts = names(layout)
    addresses = layout["addresses"]
    spec = f'''[release]
url = "https://storage.googleapis.com/virtax-releases"
version = "0.1.25"
[cluster]
name_servers = ["1.1.1.1", "8.8.8.8"]
[cluster.worker.storage.pools.relay]
nguid = "{layout["ids"][0]}"

[[control]]
name = "ctl-0"
ssh = "relay0"
at = "{addresses[0]}"
'''
    for i, stretch in enumerate(("0..20GiB", "20GiB..40GiB"), start=1):
        spec += f'''
[[worker]]
name = "worker-{i - 1}"
ssh = "relay{i}"
at = "{addresses[i]}"
outside = "{layout["devices"][i]}"
stretches = ["relay:{stretch}"]
[worker.storage.target]
paths = ["{addresses[0]}:4420"]
subsystem = "{sub}"
host_nqn = "{hosts[i - 1]}"
host_id = "{layout["ids"][i]}"
'''
    return spec


def out(*argv):
    return subprocess.check_output(argv, text=True).strip()


def config(layout):
    import hashlib

    for file, sha in FILES.items():
        with Path(file).open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == sha)
    d = Path.cwd()
    require((d / "operator").stat().st_mode & 0o077 == 0)
    (d / "bin").mkdir(exist_ok=True)
    cfg = d / "ssh.conf"
    config = ""
    for i, address in enumerate(layout["addresses"]):
        config += f"""Host relay{i}
    HostName {address}
    HostKeyAlias relay{i}
    User relaylab
    IdentitiesOnly yes
    IdentityFile "{d}/operator"
    UserKnownHostsFile "{d}/relay-identity.known"
    StrictHostKeyChecking yes
    BatchMode yes
    ConnectTimeout 10
"""
    cfg.write_text(config)
    for exe in ("ssh", "scp"):
        wrapper = d / "bin" / exe
        wrapper.write_text(f'#!/bin/sh\nexec /usr/bin/{exe} -F {shlex.quote(str(cfg))} "$@"\n')
        wrapper.chmod(0o700)
    for i, expected in enumerate(layout["subjects"]):
        ident = out(d / "bin" / "ssh", f"relay{i}", "sudo -n cat /sys/class/dmi/id/product_uuid")
        require(hashlib.sha256(ident.encode()).hexdigest() == expected)
    (d / "cluster.toml").write_text(toml(layout))
    print("Artifacts verified, three private hosts matched")


def target(layout, create):
    require(os.geteuid() == 0)
    addr = layout["addresses"][0]
    info = json.loads(out("ip", "-j", "-4", "addr", "show", "scope", "global"))
    require(any(a["local"] == addr for link in info for a in link["addr_info"]))
    subname, hosts = names(layout)
    sub = CFG / "subsystems" / subname
    ns = sub / "namespaces" / "1"
    port = CFG / "ports" / "1"
    backing = Path.cwd() / "private-storage.raw"
    link = port / "subsystems" / subname

    def read(path):
        return path.read_text().strip()

    def listing(path):
        return {p.name for p in path.iterdir()}

    def listen():
        return out("ss", "-H", "-ltn", "sport = :4420")

    def verify(device):
        require(re.fullmatch("/dev/loop[0-9]+", device))
        loop = Path("/sys/block") / Path(device).name / "loop"
        require(read(loop / "dio") == "1" and read(loop / "backing_file") == str(backing))
        require(backing.is_file() and not backing.is_symlink() and backing.stat().st_nlink == 1)
        require(
            out("blockdev", "--getss", device) == "4096"
            and out("blockdev", "--getsize64", device) == str(SIZE)
        )
        require(not out("lsblk", "-no", "MOUNTPOINTS", device))

    if create and not link.is_symlink():
        out("modprobe", "nvmet-tcp")
        out("modprobe", "loop")
        require(out("findmnt", "-rn", "-t", "configfs", "-M", "/sys/kernel/config"))
        require(not listen() and all(not listing(CFG / k) for k in ("hosts", "ports", "subsystems")))
        with backing.open("xb") as f:
            os.posix_fallocate(f.fileno(), 0, SIZE)
        device = out("losetup", "--find", "--show", "--direct-io=on", "--sector-size", "4096", backing)
        verify(device)
        sub.mkdir()
        (sub / "attr_allow_any_host").write_text("0\n")
        for host in hosts:
            p = CFG / "hosts" / host
            p.mkdir()
            (sub / "allowed_hosts" / host).symlink_to(p)
        ns.mkdir()
        (ns / "device_path").write_text(device + "\n")
        (ns / "device_nguid").write_text(layout["ids"][0] + "\n")
        (ns / "enable").write_text("1\n")
        port.mkdir()
        for k, v in dict(adrfam="ipv4", trtype="tcp", traddr=addr, trsvcid="4420").items():
            (port / ("addr_" + k)).write_text(v + "\n")
        check(layout)
        link.symlink_to(sub)
    require(listing(CFG / "ports") == {"1"} and listing(CFG / "subsystems") == {subname})
    require(listing(port / "subsystems") == {subname} and link.samefile(sub))
    require(listing(sub / "namespaces") == {"1"} and read(ns / "enable") == "1")
    require(read(ns / "device_nguid") == layout["ids"][0] and read(sub / "attr_allow_any_host") == "0")
    require(listing(sub / "allowed_hosts") == listing(CFG / "hosts") == set(hosts))
    require(all((sub / "allowed_hosts" / h).samefile(CFG / "hosts" / h) for h in hosts))
    require(read(port / "addr_traddr") == addr and read(port / "addr_trtype") == "tcp")
    require([row.split()[3] for row in listen().splitlines()] == [addr + ":4420"])
    verify(read(ns / "device_path"))
    print("40 GiB, 4096-byte sectors, direct IO, two allowed initiators, private endpoint only")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["configure", "create-private-target", "verify"])
    action = parser.parse_args().action
    os.umask(0o077)
    layout = json.loads(Path("relay-layout.json").read_text())
    check(layout)
    if action == "configure":
        config(layout)
        return
    with Path("/run/relay-virtax-lab.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target(layout, action == "create-private-target")


if __name__ == "__main__":
    main()
