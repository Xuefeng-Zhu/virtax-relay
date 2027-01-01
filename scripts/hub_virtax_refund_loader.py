"""Installed only in a disposable NIC-less loader with a new detached EFI copy."""

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

START = 1190133760
LIMIT = (16777182 + 1) * 512
BLOCK = 4096


def check(ok):
    if not ok:
        raise ValueError("Invalid EFI copy or refund overlay")


def apply(target, raw, expected):
    check(hashlib.sha256(raw).hexdigest() == expected)
    rows = json.loads(raw)
    check(isinstance(rows, list) and 0 < len(rows) <= 256)
    changes = []
    last = START - BLOCK
    for offset, prior, encoded in rows:
        check(type(offset) is int and offset > last and offset % BLOCK == 0 and offset + BLOCK <= LIMIT)
        data = base64.b64decode(encoded, validate=True)
        check(len(data) == BLOCK)
        target.seek(offset)
        old = target.read(BLOCK)
        check(len(old) == BLOCK and hashlib.sha256(old).hexdigest() == prior and old != data)
        changes.append((offset, data))
        last = offset
    # Confirm *every* old block before making any changes.
    for offset, data in changes:
        target.seek(offset)
        check(target.write(data) == BLOCK)
    target.flush()
    os.fsync(target.fileno())
    for offset, data in changes:
        target.seek(offset)
        check(target.read(BLOCK) == data)
    return expected


def main():
    check(Path("/sys/block/vda/serial").read_text().strip() == "boot")
    check(Path("/sys/block/vdb/serial").read_text().strip() == "refund-system")
    check(Path("/sys/block/vdb/size").read_text().strip() == "16777216")
    check("/dev/vdb" not in Path("/proc/mounts").read_text())
    raw = sys.stdin.buffer.read((2 << 20) + 1)
    check(len(raw) <= 2 << 20)
    with open("/dev/vdb", "r+b", buffering=0) as disk:
        print(apply(disk, raw, sys.argv[1]))


if __name__ == "__main__":
    main()
