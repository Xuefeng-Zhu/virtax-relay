import fcntl
import hashlib
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

from scripts.hub_virtax_lab import CFG, SIZE, check, names, require, target


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()


def sync_dir():
    fd = os.open(Path.cwd(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def regular(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == SIZE)
    return info


def unlinked(path):
    require(not run("losetup", "--associated", str(path)))


def facts(layout, path):
    before = regular(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        os.fsync(fd)
        require(os.fstat(fd).st_ino == before.st_ino)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    subname, hosts = names(layout)
    return dict(sha256=digest, inode=before.st_ino, size=before.st_size,
                hosts=list(hosts), subname=subname,
                nguid=str(uuid.UUID(layout["ids"][0])))


def quiesce(layout, path, receipt):
    check(layout)
    target(layout, False)
    require(not os.path.lexists(receipt))
    regular(path)
    subname, hosts = names(layout)
    sub, port = CFG / "subsystems" / subname, CFG / "ports" / "1"
    ns = sub / "namespaces" / "1"
    device = (ns / "device_path").read_text().strip()
    require(re.fullmatch(r"/dev/loop\d+", device) is not None)
    require(stat.S_ISBLK(os.stat(device).st_mode))
    backing = Path("/sys/block") / Path(device).name / "loop/backing_file"
    require(backing.read_text().rstrip("\n") == str(path))
    nguid = (ns / "device_nguid").read_text().strip()
    require(uuid.UUID(nguid) == uuid.UUID(layout["ids"][0]))

    (port / "subsystems" / subname).unlink()
    (ns / "enable").write_text("0")
    ns.rmdir()
    for host in hosts:
        (sub / "allowed_hosts" / host).unlink()
    for host in hosts:
        (CFG / "hosts" / host).rmdir()
    port.rmdir()
    sub.rmdir()
    run("losetup", "--detach", device)
    unlinked(path)

    data = facts(layout, path)
    with receipt.open("x") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    sync_dir()


def empty_target():
    for kind in ("hosts", "ports", "subsystems"):
        directory = CFG / kind
        require(not directory.exists() or not any(directory.iterdir()))
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if table.exists():
            for line in table.read_text().splitlines()[1:]:
                fields = line.split()
                require(not (fields[3] == "0A" and fields[1].endswith(":1144")))


def resume(layout, path, receipt):
    check(layout)
    info = receipt.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    data = json.loads(receipt.read_text())
    require(data == facts(layout, path))
    address = layout["addresses"][0]
    require(ipaddress.IPv4Address(address).is_private)
    links = json.loads(run("ip", "-j", "-4", "address", "show"))
    require(any(a.get("local") == address for x in links for a in x.get("addr_info", [])))
    unlinked(path)
    empty_target()
    run("modprobe", "nvmet-tcp")
    run("modprobe", "loop")
    require(all((CFG / k).is_dir() for k in ("hosts", "ports", "subsystems")))
    empty_target()

    device = run("losetup", "--find", "--show", "--direct-io=on",
                 "--sector-size", "4096", str(path))
    require(re.fullmatch(r"/dev/loop\d+", device) is not None)
    subname, hosts = data["subname"], data["hosts"]
    for host in hosts:
        (CFG / "hosts" / host).mkdir()
    sub = CFG / "subsystems" / subname
    sub.mkdir()
    (sub / "attr_allow_any_host").write_text("0")
    for host in hosts:
        (sub / "allowed_hosts" / host).symlink_to(CFG / "hosts" / host)
    ns = sub / "namespaces" / "1"
    ns.mkdir()
    (ns / "device_path").write_text(device)
    (ns / "device_nguid").write_text(data["nguid"])
    (ns / "enable").write_text("1")
    port = CFG / "ports" / "1"
    port.mkdir()
    for key, value in (("adrfam", "ipv4"), ("trtype", "tcp"),
                       ("traddr", address), ("trsvcid", "4420")):
        (port / f"addr_{key}").write_text(value)
    (port / "subsystems" / subname).symlink_to(sub)

    target(layout, False)
    receipt.rename(receipt.with_name(
        f"quiesce-receipt.used-{time.time_ns()}-{uuid.uuid4().hex}.json"))
    sync_dir()


def main():
    require(len(sys.argv) == 2 and sys.argv[1] in ("quiesce", "resume"))
    require(os.geteuid() == 0)
    os.umask(0o077)
    fd = os.open("private-storage.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        layout = json.loads(Path("relay-layout.json").read_text())
        action = quiesce if sys.argv[1] == "quiesce" else resume
        action(layout, Path.cwd() / "private-storage.raw",
               Path.cwd() / "quiesce-receipt.json")
    print(f"{sys.argv[1]} ok")


if __name__ == "__main__":
    main()
