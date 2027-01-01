"""Pin a live Virtax target once. On boot, attach only that existing image."""

import argparse
import json
import os
import re
import subprocess
import time
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

STATE = Path("/var/lib/relay-ha-ceph")
HOME = STATE / "rejoin"
SYSTEM = Path("/etc/systemd/system")
DEVICE = Path("/dev/rbd/relay/pool")
BUS = Path("/sys/bus/rbd/devices")
SERVICE = "relay-storage-rejoin.service"
CONSUMERS = ("virtax-storage.service", "virtax-worker.service")
UNIT = """[Unit]
Description=Restore the pinned Relay RBD and local NVMe/TCP target
Wants=network-online.target {daemons}
After=network-online.target {daemons}
Before=virtax-storage.service virtax-worker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I -S -B /var/lib/relay-ha-ceph/rejoin/rejoin.py boot
RemainAfterExit=yes
TimeoutStartSec=infinity
UMask=0077

[Install]
WantedBy=multi-user.target
"""
DEPENDENCY = f"[Unit]\nRequires={SERVICE}\nAfter={SERVICE}\n"


def run(*args, timeout=30):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def identity(addr, nguid, host, image):
    node, *ips = (STATE / "hosts").read_text().split()
    osd = (STATE / "osd.id").read_text().strip()
    fsid = (STATE / "fsid").read_text().strip()
    require(node in ("0", "1", "2") and osd in ("0", "1", "2"), "Unknown local Ceph member")
    require(len(ips) == 3 and ips[int(node)] == addr and IPv4Address(addr).is_private, "Wrong host")
    require(all((STATE / f"{x}.ready").is_file() for x in ("mon", "osd")), "Bootstrap incomplete")
    require(all(str(UUID(x)) == x and UUID(x).int for x in (nguid, host, fsid)), "Invalid identity")
    require(nguid != host and re.fullmatch("[0-9a-f]+", image), "Invalid target")
    return dict(addr=addr, nguid=nguid, host=host, image=image, fsid=fsid, node=node, osd=osd)


def attach(pin, script, *, verify=False):
    require(run("ceph", "fsid") == pin["fsid"], "Wrong Ceph cluster")
    info = json.loads(run("rbd", "info", "--id", "relay", "--format", "json", "relay/pool"))
    require(
        info["id"] == pin["image"] and info["size"] == 40 << 30 and info["features"] == ["layering"],
        "Unexpected RBD image or features",
    )
    if not verify and not DEVICE.is_block_device():
        # A timed-out map may have succeeded before udev published the symlink.
        run("modprobe", "rbd")
        if not any((entry / "image_id").read_text().strip() == pin["image"] for entry in BUS.iterdir()):
            run("rbd", "device", "map", "--id", "relay", "-o", "ms_mode=secure", "relay/pool")
        run("udevadm", "settle", "--timeout=15")
    if not DEVICE.is_block_device():
        raise FileNotFoundError("Awaiting the RBD device")
    match = re.fullmatch(r"/dev/rbd([0-9]+)", str(DEVICE.resolve(strict=True)))
    require(match, "Unexpected RBD device")
    sys = BUS / match[1]
    expected = dict(pool="relay", name="pool", cluster_fsid=pin["fsid"], image_id=pin["image"])
    for field, value in expected.items():
        require((sys / field).read_text().strip() == value, f"Mapped RBD {field} mismatch")
    args = ["--verify"] if verify else []
    run("bash", str(script), *args, pin["addr"], pin["nguid"], pin["host"], timeout=None)


def install(pin):
    source = Path(__file__).resolve()
    target = source.with_name("target.sh")
    for unit in CONSUMERS:
        run("systemctl", "is-active", "--quiet", unit)
    attach(pin, target, verify=True)
    daemons = (
        "ceph-mon@relay{node}.service ceph-mgr@relay{node}.service ceph-osd@{osd}.service"
    ).format(**pin)
    files = {
        HOME / "identity.json": json.dumps(pin, sort_keys=True).encode(),
        HOME / "rejoin.py": source.read_bytes(),
        HOME / "target.sh": target.read_bytes(),
        SYSTEM / SERVICE: UNIT.format(daemons=daemons).encode(),
    }
    for unit in CONSUMERS:
        files[SYSTEM / (unit + ".d") / "relay-storage.conf"] = DEPENDENCY.encode()
    for path, data in files.items():
        require(not path.is_symlink() and not path.parent.is_symlink(), "Unexpected symlink")
        require(not path.exists() or path.read_bytes() == data, f"Refusing to replace {path}")
    for path, data in files.items():
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            with NamedTemporaryFile(dir=path.parent) as temp:
                temp.write(data)
                temp.flush()
                if SYSTEM in path.parents:
                    os.fchmod(temp.fileno(), 0o644)
                os.fsync(temp.fileno())
                path.hardlink_to(temp.name)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", SERVICE)


def boot():
    pin = json.loads((HOME / "identity.json").read_bytes())
    current = identity(pin["addr"], pin["nguid"], pin["host"], pin["image"])
    require(current == pin, "Local Ceph membership changed")
    # Keep the original systemd start job pending during elections. Returning
    # failure and restarting just this unit could strand dependent services.
    while True:
        try:
            attach(pin, HOME / "target.sh")
            return
        except (subprocess.SubprocessError, OSError) as error:
            print(f"Waiting for storage ({type(error).__name__})", flush=True)
            time.sleep(4)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    setup = commands.add_parser("install")
    for field in ("addr", "nguid", "host", "image"):
        setup.add_argument(field)
    commands.add_parser("boot")
    options = parser.parse_args()
    require(os.geteuid() == 0, "Root required")
    require(
        not STATE.is_symlink() and STATE.stat().st_uid == 0 and STATE.stat().st_mode & 0o777 == 0o700,
        "Unexpected storage state directory",
    )
    if options.operation == "install":
        install(identity(options.addr, options.nguid, options.host, options.image))
    else:
        boot()
