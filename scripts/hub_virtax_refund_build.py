"""Build a pinned, offline refund image in the disposable Northwind EFI guest."""

import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/opt/northwind")
BASE = "northwind-python:lab"
APP = {
    "api.py": "1740a81bb7b22e7eb0b6520b685d450f5953bb5787391e6a8740f9c7409d8c81",
    "web.py": "e7d90182dd2696934329181c963b9f43d78db59db5580ffc417396c853186efa",
}
# These three full tree digests are checked against the controller fixtures in CI.
TREES = {
    "620c1a18dcb7bb377c24f8ecbf23c4826f82d929984753092210735231c8d93d",
    "08bf313f9308dfaab7c270e9f0e38fcc8aed3a10fe9044e3bf4c521158faf2d9",
    "37b05b88122f674aa53156feea814d6646ed2b720328de855552cc3a188ed741",
}
MAX_LAYER = 192 << 20


def _check(condition):
    if not condition:
        raise ValueError("Unverified Northwind image or source")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _put(archive, name, body):
    info = tarfile.TarInfo(name)
    info.size = len(body)
    archive.addfile(info, io.BytesIO(body))


def _layer(files):
    _check(
        type(files) is dict
        and files.keys() == {"app.py", "test_refund.py", "worker.py", "migration.sql"}
    )
    files = files.copy()
    _check(all(type(data) is bytes and len(data) <= 4096 for data in files.values()))
    _check(_sha(_json({k: _sha(v) for k, v in files.items()})) in TREES)
    for name, expected in APP.items():
        data = (ROOT / "app" / name).read_bytes()
        _check(_sha(data) == expected)
        files[name] = data
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        directory = tarfile.TarInfo("refund")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        for name, data in sorted(files.items()):
            _put(archive, "refund/" + name, data)
    return output.getvalue()


def _read(archive, name, limit=1 << 20):
    member = archive.getmember(name)
    _check(member.isfile() and 0 < member.size <= limit)
    with archive.extractfile(member) as source:
        return source.read()


def _base_layer(archive, name, diff_id):
    # Docker save can refer to either classic layer.tar or compressed OCI blobs.
    data = _read(archive, name, MAX_LAYER)
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(MAX_LAYER + 1)
    _check(len(data) <= MAX_LAYER and "sha256:" + _sha(data) == diff_id)
    return data


@contextmanager
def _saved_base(base_id):
    with tarfile.open(ROOT / "cache" / "python.tar", "r:") as source:
        names = source.getnames()
        _check(len(names) == len(set(names)))
        if "manifest.json" in names:
            yield source
            return
        # An OCI-only archive may have no Docker save compatibility manifest.
        # Its immutable base config must still match the already loaded tag.
        _check({"oci-layout", "index.json"} <= set(names))
        raw = _read(source, "blobs/sha256/" + base_id.split(":")[1])
        _check("sha256:" + _sha(raw) == base_id)
    with tempfile.TemporaryFile() as saved:
        _docker("save", BASE, stdout=saved)
        saved.seek(0)
        with tarfile.open(fileobj=saved, mode="r:") as source:
            yield source


def _archive(base_id, layer, output):
    """Emit a classic Docker load archive. Never extract paths from the input to disk."""
    with _saved_base(base_id) as source, tarfile.open(fileobj=output, mode="w") as result:
        (entry,) = [
            i
            for i in json.loads(_read(source, "manifest.json"))
            if {BASE, "docker.io/library/" + BASE}.intersection(i.get("RepoTags") or [])
        ]
        raw = _read(source, entry["Config"])
        _check("sha256:" + _sha(raw) == base_id)
        config = json.loads(raw)
        _check(config["os"] == "linux" and config["architecture"] == "amd64")
        root = config["rootfs"]
        ids = root["diff_ids"]
        _check(root["type"] == "layers" and isinstance(ids, list) and 0 < len(ids) <= 32)
        layers = []
        for n, (path, diff_id) in enumerate(zip(entry["Layers"], ids, strict=True)):
            layers.append(f"layers/{n}.tar")
            _put(result, layers[-1], _base_layer(source, path, diff_id))
        layers.append("layers/refund.tar")
        _put(result, layers[-1], layer)
        ids.append("sha256:" + _sha(layer))
        if config.get("history"):
            config["history"].append({"created_by": "COPY refund/ /refund/"})
        raw = _json(config)
        key = _sha(raw)
        tag = "northwind-refund:" + key
        _put(result, key + ".json", raw)
        manifest = [dict(Config=key + ".json", RepoTags=[tag], Layers=layers)]
        _put(result, "manifest.json", _json(manifest))
    return tag, "sha256:" + key


def _docker(*args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE):
    result = subprocess.run(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "image", *args],
        stdin=stdin,
        env={"PATH": "/usr/bin:/bin"},
        stdout=stdout,
        stderr=subprocess.PIPE,
        check=True,
        timeout=18,
    )
    return (result.stdout or b"").decode().strip()


def _id(tag):
    result = _docker("inspect", "--format", "{{.Id}}", tag)
    _check(re.fullmatch("sha256:[a-f0-9]{64}", result))
    return result


def build(files: dict[str, bytes]) -> str:
    """Return the loaded config digest. Loading does not start the application."""
    host = os.uname()
    _check(host.sysname == "Linux" and host.nodename == "northwind-efi" and host.machine == "x86_64")
    layer = _layer(files)
    base_id = _id(BASE)
    with tempfile.TemporaryFile() as output:
        tag, image = _archive(base_id, layer, output)
        output.seek(0)
        _docker("load", stdin=output)
    _check(_id(tag) == image and _id(BASE) == base_id)
    return image
