"""Build a separate Northwind Docker EFI disk using only regular files and offline ext4 tools."""

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from scripts import hub_virtax_refund_image as image
from server.hub_build import digest as binding_digest

ROOT = Path(__file__).resolve().parents[1]
BASE = image.APP + "/base"
UNIT = "/etc/systemd/system/northwind-containers.service.d"
ROLES = ("api", "web", "worker", "observer", "pg", "redis")
MODULES = (
    "scripts/hub_host_docker.py",
    "scripts/hub_host_gateway.py",
    "scripts/hub_virtax_guest.py",
    "scripts/hub_virtax_base_guest.py",
    "server/hub_build.py",
    "server/hub_host.py",
)
LAUNCHER = b"""import os
os.chdir('/opt/northwind/base')
os.execv('/usr/bin/python3', ['python3', '-B', '-m', 'scripts.hub_virtax_base_guest', 'serve'])
"""


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _source(path):
    info = path.lstat()
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Expected private regular file")
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if not os.path.samestat(info, os.fstat(stream.fileno())):
        stream.close()
        raise ValueError("Source changed")
    return stream


def _small(path):
    with _source(path) as src:
        data = src.read((1 << 20) + 1)
    _check(0 < len(data) <= 1 << 20, "Unexpected Base payload size")
    return data


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), "Ambiguous Base receipt")
    return result


def _inputs(payload, scratch, *, binding, launch=None):
    from scripts.hub_virtax_base_guest import release_lab

    _check(payload.is_dir() and not payload.is_symlink(), "Expected Base directory")
    receipt = _small(payload / "base.json")
    spec = json.loads(receipt.decode(), object_pairs_hook=_unique)
    _check(
        isinstance(binding, str) and binding_digest(spec) == binding,
        "Base receipt does not match the authorized build",
    )
    archives = spec.get("archives") if isinstance(spec, dict) else None
    _check(isinstance(archives, dict) and set(archives) == set(ROLES), "Invalid Base archives")
    is_release = release_lab(spec)
    if launch is not None:
        _check(
            not is_release and release_lab(launch) and launch["base_binding"] == binding,
            "Wrong Base for this release",
        )
        # Only the private staged copy receives the new launch identity. Keep
        # the archive hashes and the original build receipt unchanged.
        receipt = json.dumps(launch, sort_keys=True, allow_nan=False).encode()
    files = {
        UNIT + "/timeout.conf": (b"[Service]\nTimeoutStartSec=600\n", 0o644),
        BASE + "/base.json": (receipt, 0o400),
        BASE + "/server/__init__.py": (b"", 0o644),
        image.APP + "/containers": (_small(ROOT / "scripts/hub_virtax_base_start.sh"), 0o700),
        image.APP + "/" + image.GUEST: (LAUNCHER, 0o644),
    }
    for name in MODULES:
        data = _small(ROOT / name)
        compile(data, name, "exec")
        files[BASE + "/" + name] = (data, 0o644)
    staged = {}
    for i, (guest, (data, mode)) in enumerate(files.items()):
        path = scratch / f"file{i}"
        with path.open("xb") as out:
            out.write(data)
        staged[guest] = (path, mode, hashlib.sha256(data).hexdigest())
    # Copy into private, fixed local names before invoking debugfs. Its command
    # parser never sees any path or field supplied by the payload.
    total = 0
    for role in ROLES:
        name = role + ".tar"
        path = scratch / name
        digest = hashlib.sha256()
        with _source(payload / name) as src, path.open("xb") as out:
            while chunk := src.read(1 << 20):
                total += len(chunk)
                _check(total <= 2 << 30, "Oversized Base payload")
                digest.update(chunk)
                out.write(chunk)
            _check(out.tell() and digest.hexdigest() == archives[role], "Base archive changed")
        staged[BASE + "/" + name] = (path, 0o400, digest.hexdigest())
    return staged


def _metadata(work, name, mode, *, directory=False):
    info = image._debug(work, "stat " + name)
    kind = b"directory" if directory else b"regular"
    _check(
        re.search(rb"Type: +" + kind + rb" +Mode: +" + f"{mode:04o}".encode() + rb"\b", info)
        and re.search(rb"User: +0 +Group: +0\b", info)
        and (directory or re.search(rb"Links: +1\b", info)),
        "Unexpected guest metadata at " + name,
    )


def _install(work, staged):
    def write(command):
        image._debug(work, command, write=True)

    def attributes(name, mode, *, directory=False):
        bits = (stat.S_IFDIR if directory else stat.S_IFREG) | mode
        for field, value in (("uid", "0"), ("gid", "0"), ("mode", f"0{bits:o}")):
            write(f"set_inode_field {name} {field} {value}")
        _metadata(work, name, mode, directory=directory)

    for name in ("/opt", image.APP):
        _metadata(work, name, 0o755, directory=True)
    original = image._directory(work)
    _check({"containers", image.GUEST} <= original and "base" not in original, "Unexpected EFI tree")
    _metadata(work, image.APP + "/containers", 0o700)
    _metadata(work, image.APP + "/" + image.GUEST, 0o644)
    for name in (BASE, BASE + "/scripts", BASE + "/server", UNIT):
        write("mkdir " + name)
        attributes(name, 0o700, directory=True)
    for name in ("containers", image.GUEST):
        write(f"rm {image.APP}/{name}")
    for guest, (source, mode, digest) in staged.items():
        write(f"write {source.relative_to(work)} {guest}")
        attributes(guest, mode)
        dump = source.with_suffix(".check")
        image._debug(work, f"dump {guest} {dump.relative_to(work)}")
        with _source(dump) as readback:
            _check(
                hashlib.file_digest(readback, "sha256").hexdigest() == digest, "Guest readback failed"
            )
        dump.unlink()
    _check(image._directory(work) == original | {"base"}, "Guest directory changed")


def _offline(partition, before):
    current = partition.lstat()
    _check(
        os.path.samestat(before, current)
        and current.st_nlink == 1
        and current.st_size == before.st_size,
        "Partition changed",
    )
    # A loop-backed filesystem can still present as a regular file. Never
    # operate on an attached image, even when the mount is in another namespace.
    name = os.fsencode(partition.resolve())
    for backing in Path("/sys/block").glob("loop*/loop/backing_file"):
        _check(backing.read_bytes().rstrip(b"\n") != name, "Partition has a loop attachment")


def stage_partition(work, payload, *, binding, launch=None):
    """Patch only a fresh, unmounted root.ext4 copy in the caller's private scratch directory."""
    work = Path(work).absolute()
    info = work.lstat()
    _check(
        os.geteuid() != 0
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not (info.st_mode & 0o077),
        "Expected a non-root private staging directory",
    )
    partition = work / image.PARTITION
    with _source(partition) as disk:
        before = os.fstat(disk.fileno())
        _check(
            before.st_uid == os.geteuid() and before.st_dev == info.st_dev and before.st_size > 0,
            "Invalid temporary partition",
        )
        with tempfile.TemporaryDirectory(prefix="inputs-", dir=work) as scratch:
            staged = _inputs(Path(payload), Path(scratch), binding=binding, launch=launch)
            _offline(partition, before)
            _install(work, staged)
        subprocess.run(
            ["/usr/sbin/e2fsck", "-fn", image.PARTITION],
            cwd=work,
            env={"LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=150,
        )
        _offline(partition, before)


def _assemble(raw, partition, output):
    """Recheck the entire template, retaining the original GPT, EFI partition and trailing sectors."""
    raw.seek(0)
    original, result = hashlib.sha256(), hashlib.sha256()
    with _source(partition) as src, output.open("xb") as out:
        output.chmod(0o600)
        for start, end in ((0, image.START), (image.START, image.END), (image.END, image.SIZE)):
            for offset in range(start, end, 1 << 20):
                length = min(1 << 20, end - offset)
                chunk = raw.read(length)
                original.update(chunk)
                _check(len(chunk) == length, "Truncated EFI template")
                if start == image.START:
                    chunk = src.read(length)
                    _check(len(chunk) == length, "Truncated partition")
                result.update(chunk)
                if chunk != bytes(length):
                    out.seek(offset)
                    out.write(chunk)
        _check(
            not src.read(1) and not raw.read(1) and original.hexdigest() == image.IMAGE_SHA,
            "EFI template or partition changed",
        )
        _check(result.digest() != original.digest(), "No Base staged")
        out.truncate(image.SIZE)
        out.flush()
        os.fsync(out.fileno())
    return result.hexdigest()


def stage_image(template, output_path, payload, *, binding, launch=None):
    """Publish one new raw file without replacing any path. Return its full SHA-256 hex digest."""
    source, target = Path(template), Path(output_path)
    _check(not target.parent.is_symlink() and not os.path.lexists(target), "Expected new output path")
    _check(
        not target.resolve().is_relative_to(Path(payload).resolve()), "Keep the Base payload read-only"
    )
    with _source(source) as raw, tempfile.TemporaryDirectory(prefix=".base-", dir=target.parent) as tmp:
        work = Path(tmp)
        original = os.fstat(raw.fileno())
        _check(original.st_size == image.SIZE, "Expected pinned EFI template size")
        partition = work / image.PARTITION
        image._copy(raw, partition)
        stage_partition(work, payload, binding=binding, launch=launch)
        candidate = work / "boot.raw"
        digest = _assemble(raw, partition, candidate)
        _check(os.path.samestat(original, source.lstat()), "Template was replaced")
        os.link(candidate, target)
        return digest
