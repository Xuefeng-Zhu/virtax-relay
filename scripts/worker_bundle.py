"""Package one reviewed worker release. No discovery, dependency install or transfer."""

import gzip
import io
import os
import stat
import sys
import tarfile
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).absolute().parents[1]
OUTPUT = ROOT / "relay-worker.tar.gz"
# The first 30 paths retain the archived BYOC trial order. The current worker
# also needs the shared execution contract. Review the full sha256sum manifest
# including the launcher and both npm files before changing this release pin.
FILES = """
server/web_pool.py scripts/byoc_service.py scripts/byoc_native.py scripts/compute_check.py
scripts/resident_native.py scripts/preflight.sh requirements.txt server/__init__.py
server/access.py server/actions.py server/compatibility.py server/compute.py server/controller.py
server/db.py server/fleet.py server/fleet.sql server/intermission.py server/intermission_policy.py
server/invoice.py server/jobs.py server/local.py server/native.py server/native_pool.py server/po.py
server/provider.py server/publish.py server/receiver.py server/recovery.py server/schema.sql
server/workload.py server/execution.py owner-link web/package.json web/package-lock.json
""".split()
PIN = "1695ac9a5e02f05b15f92f9ab3636e83ca52d9ddbb729052f8195bfa4307bc65"


def read_source(name):
    # Every allowed path is at the root or one directory below it. Open the
    # parent and file without following links. Never block reading a pipe.
    path = ROOT / name
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1 << 20:
            raise ValueError
        return file.read((1 << 20) + 1)


def build():
    files = {name: read_source(name) for name in FILES}
    sums = "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in files.items()).encode()
    if sha256(sums).hexdigest() != PIN:
        raise ValueError
    files["SHA256SUMS"] = sums
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in files.items():
            item = tarfile.TarInfo("relay-worker/" + name)
            item.size = len(data)
            item.mode = 0o700 if name in ("owner-link", "scripts/preflight.sh") else 0o600
            tar.addfile(item, io.BytesIO(data))
    return gzip.compress(archive.getvalue(), mtime=0)


def main():
    if len(sys.argv) != 1:
        sys.exit("Usage: ./owner-link bundle")
    os.umask(0o077)
    try:
        data = build()
        with OUTPUT.open("xb") as file:
            file.write(data)
    except FileExistsError:
        sys.exit("relay-worker.tar.gz already exists. Move it aside before bundling again.")
    except (OSError, ValueError):
        sys.exit("Cannot package this worker. Check permissions and use an intact Relay release.")
    print(f"{sha256(data).hexdigest()}  {OUTPUT.name}")
    print("Copy this file manually to your empty worker. Match the SHA-256 before extraction.")


if __name__ == "__main__":
    main()
