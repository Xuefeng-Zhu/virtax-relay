"""Prepare an offline refund overlay for one copied, unopened Northwind EFI disk.

The controller reads the pinned raw image twice. Only a private temporary copy of
partition 1 goes to debugfs and e2fsck. No mount, root access or VM is needed.
"""

import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

# Same Docker EFI image as Development.template. Partition 1 is the ext4 root.
IMAGE_SHA = "8d1b6286d7dad1f82be7e4e0acd75e18d63daeaf7a279b89566bae6ed8f76966"
SIZE = 8 << 30
BLOCK = 4096
START = 1190133760
END = (16777182 + 1) * 512 // BLOCK * BLOCK  # exclude the partial final block
MAX_BLOCKS = 256
GUEST = "hub_virtax_guest.py"
SOURCES = (GUEST, "hub_virtax_refund_guest.py", "hub_virtax_refund_build.py")
CASE_SOURCES = (GUEST, "hub_virtax_case_guest.py", "hub_virtax_refund_build.py")
INPUTS = "refund-inputs.json"
APP = "/opt/northwind"
PARTITION = "root.ext4"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _sources(names):
    root = Path(__file__).resolve().parent
    result = {}
    for name in names:
        path = root / name
        _require(path.is_file() and not path.is_symlink(), "Missing guest source")
        result[name] = path.read_bytes()
        compile(result[name], name, "exec")
    return result


def _files():
    from scripts import hub_virtax_refund_guest

    _require(
        Path(hub_virtax_refund_guest.__file__).resolve() == Path(__file__).resolve().parent / SOURCES[1],
        "Wrong refund input generator",
    )
    result = _sources(SOURCES)
    result[INPUTS] = hub_virtax_refund_guest.inputs()
    _require(isinstance(result[INPUTS], bytes) and json.loads(result[INPUTS]), "Invalid refund inputs")
    return result


def _scan(raw):
    """Yield aligned partition ranges and check the entire image including GPT and boot."""
    raw.seek(0)
    digest = hashlib.sha256()
    for start, end in ((0, START), (START, END), (END, SIZE)):
        for offset in range(start, end, 1 << 20):
            length = min(1 << 20, end - offset)
            data = raw.read(length)
            _require(len(data) == length, "Truncated template")
            digest.update(data)
            if start == START:
                yield offset, data
    _require(not raw.read(1) and digest.hexdigest() == IMAGE_SHA, "Wrong or changed EFI template")


def _copy(raw, path):
    with path.open("xb") as partition:
        empty = bytes(128 << 10)
        for offset, data in _scan(raw):
            for pos in range(0, len(data), len(empty)):
                part = data[pos : pos + len(empty)]
                if part != empty[: len(part)]:
                    partition.seek(offset - START + pos)
                    partition.write(part)
        partition.truncate(END - START)


def _debug(root, command, *, write=False):
    run = subprocess.run(
        ["/usr/sbin/debugfs", *(["-w"] if write else []), "-R", command, PARTITION],
        cwd=root,
        env={"LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=True,
    )
    # debugfs can report failed commands on stderr with a zero process exit.
    _require(
        all(line.startswith(b"debugfs ") for line in run.stderr.splitlines()),
        "Filesystem command failed",
    )
    return run.stdout


def _directory(root):
    info = _debug(root, "stats")
    _require(
        re.search(rb"(?m)^Filesystem state: +clean *$", info)
        and re.search(rb"(?m)^Block size: +4096 *$", info),
        "Expected clean 4 KiB ext4",
    )
    return {
        row.split("/")[5]
        for row in _debug(root, "ls -p " + APP).decode().splitlines()
        if row.startswith("/") and len(row.split("/")) >= 7
    }


def _regular(root, name):
    info = _debug(root, f"stat {APP}/{name}")
    _require(
        re.search(rb"Type: +regular +Mode: +0644\b", info)
        and re.search(rb"Links: +1\b", info)
        and re.search(rb"User: +0 +Group: +0\b", info),
        "Unexpected guest file metadata",
    )


def _stage(root, files):
    _require(
        set(files) in ({*SOURCES, INPUTS}, {GUEST}, set(CASE_SOURCES))
        and all(isinstance(value, bytes) and 0 < len(value) <= 256 << 10 for value in files.values()),
        "Unexpected refund payload",
    )
    original = _directory(root)
    _require(original.intersection(files) == {GUEST}, "Guest missing or refund files already present")
    _regular(root, GUEST)
    _debug(root, f"rm {APP}/{GUEST}", write=True)
    for name, data in files.items():
        source = root / name
        with source.open("xb") as handle:
            handle.write(data)
        source.chmod(0o644)
        _debug(root, f"write {name} {APP}/{name}", write=True)
        for field in ("uid", "gid"):
            _debug(root, f"set_inode_field {APP}/{name} {field} 0", write=True)
        _regular(root, name)
        _require(_debug(root, f"cat {APP}/{name}") == data, "Guest file readback failed")
    _require(_directory(root) == original.union(files), "Unexpected guest directory change")
    subprocess.run(
        ["/usr/sbin/e2fsck", "-fn", PARTITION],
        cwd=root,
        env={"LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=150,
    )


def _changes(raw, path):
    changes = []
    with path.open("rb") as partition:
        _require(os.fstat(partition.fileno()).st_size == END - START, "Partition size changed")
        for offset, original in _scan(raw):
            data = partition.read(len(original))
            _require(len(data) == len(original), "Truncated partition")
            if data == original:
                continue
            for pos in range(0, len(data), BLOCK):
                old = original[pos : pos + BLOCK]
                new = data[pos : pos + BLOCK]
                if old != new:
                    _require(len(changes) < MAX_BLOCKS, "Excessive changes to guest image")
                    changes.append(
                        [
                            offset + pos,
                            hashlib.sha256(old).hexdigest(),
                            base64.b64encode(new).decode("ascii"),
                        ]
                    )
    _require(changes, "Empty refund overlay")
    return json.dumps(changes, separators=(",", ":")).encode("ascii")


def prepare(*, probe_only=False, repair=False):
    """Return [disk offset, previous SHA-256, replacement base64] per changed 4 KiB block."""
    source = Path("ubuntu.raw")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as raw:
        info = os.fstat(raw.fileno())
        _require(
            stat.S_ISREG(info.st_mode) and info.st_size == SIZE and info.st_nlink == 1,
            "Expected a single-link 8 GiB EFI template",
        )
        _require(not (repair and probe_only), "Ambiguous guest payload")
        if probe_only:
            files = _sources((GUEST,))
        else:
            files = _sources(CASE_SOURCES) if repair else _files()
        with tempfile.TemporaryDirectory(prefix=".refund-image-", dir=".") as work:
            root = Path(work).resolve()
            path = root / PARTITION
            _copy(raw, path)
            _stage(root, files)
            result = _changes(raw, path)
            _require(os.path.samestat(info, source.lstat()), "Template was replaced")
            return result
