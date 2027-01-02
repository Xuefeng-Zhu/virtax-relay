"""Export a pinned local Northwind image for the EFI guest's classic Docker store."""

import gzip
import hashlib
import io
import json
import os
import re
import stat
import tarfile
import tempfile
import zlib
from pathlib import Path

TAGS = {
    f"relay-efi-{name}:fixture"
    for name in ("api", "web", "worker", "observer", "data", "pg", "postgres", "redis")
}
MANIFESTS = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
CONFIGS = ("application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json")
PLAIN = ("application/vnd.oci.image.layer.v1.tar", "application/vnd.docker.image.rootfs.diff.tar")
GZIP = (
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
)
MAX_JSON = 1 << 20
MAX_LAYER = 512 << 20
MAX_IMAGE = 768 << 20
CHUNK = 128 << 10


def _check(ok):
    if not ok:
        raise ValueError("Invalid Northwind image for EFI")


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _object(raw):
    def invalid(constant):
        raise ValueError("Invalid JSON number")

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=invalid)
    _check(isinstance(value, dict))
    return value


def _open(path):
    # The layout directory belongs to the local builder. Never follow a link in its contents.
    return open(
        path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    )


def _copy(source, target, limit):
    digest = hashlib.sha256()
    size = 0
    while data := source.read(min(CHUNK, limit - size + 1)):
        size += len(data)
        _check(size <= limit)
        digest.update(data)
        target.write(data)
    return size, "sha256:" + digest.hexdigest()


def _blob(folder, descriptor, types, target, limit):
    _check(isinstance(descriptor, dict) and descriptor.get("mediaType") in types)
    value, size = descriptor.get("digest"), descriptor.get("size")
    _check(isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value))
    _check(type(size) is int and 0 < size <= limit)
    with _open(folder / value[7:]) as source:
        info = os.fstat(source.fileno())
        _check(stat.S_ISREG(info.st_mode) and info.st_size == size)
        if descriptor["mediaType"] in PLAIN:
            # Docker auto-detects compression. Diff IDs must cover the unpacked bytes.
            _check(not source.peek(4).startswith((b"\x1f\x8b", b"\x28\xb5\x2f\xfd")))
        _check(_copy(source, target, size) == (size, value))


def _metadata(folder, descriptor, types):
    data = io.BytesIO()
    _blob(folder, descriptor, types, data, MAX_JSON)
    raw = data.getvalue()
    return _object(raw), raw


def _layer(folder, part, diff_id, staged, remaining):
    limit = min(remaining, MAX_LAYER)
    if part.get("mediaType") in PLAIN:
        _blob(folder, part, PLAIN, staged, limit)
        _check(part["digest"] == diff_id)
        return part["size"]
    with tempfile.TemporaryFile() as packed:
        _blob(folder, part, GZIP, packed, MAX_LAYER)
        packed.seek(0)
        with gzip.GzipFile(fileobj=packed, mode="rb") as layer:
            size, digest = _copy(layer, staged, limit)
        _check(size > 0 and digest == diff_id)
        return size


def _put(archive, name, source, size):
    info = tarfile.TarInfo(name)
    info.size = size
    archive.addfile(info, source)


def export_image(stream, layout, descriptor, *, tag, config_id):
    """Write only after verifying the exact bytes to export. Layer contents stay opaque."""
    _check(isinstance(tag, str) and tag in TAGS)
    root = Path(layout)
    folder = root / "blobs" / "sha256"
    _check(not any(p.is_symlink() for p in (root, folder.parent, folder)))
    with tempfile.TemporaryFile() as staged:
        try:
            with _open(root / "oci-layout") as src:
                _check(stat.S_ISREG(os.fstat(src.fileno()).st_mode))
                raw = src.read(MAX_JSON + 1)
                _check(len(raw) <= MAX_JSON and _object(raw) == {"imageLayoutVersion": "1.0.0"})
            image, _ = _metadata(folder, descriptor, MANIFESTS)
            if "platform" in descriptor:
                platform = descriptor["platform"]
                _check(isinstance(platform, dict))
                _check(platform.get("os") == "linux" and platform.get("architecture") == "amd64")
            _check(type(image.get("schemaVersion")) is int and image["schemaVersion"] == 2)
            _check(image.get("mediaType") == descriptor["mediaType"])
            config, raw = _metadata(folder, image.get("config"), CONFIGS)
            _check(isinstance(config_id, str) and image["config"]["digest"] == config_id)
            _check(config.get("os") == "linux" and config.get("architecture") == "amd64")
            rootfs = config.get("rootfs")
            _check(isinstance(rootfs, dict) and rootfs.get("type") == "layers")
            ids, layers = rootfs.get("diff_ids"), image.get("layers")
            _check(isinstance(layers, list) and 0 < len(layers) <= 32)
            _check(isinstance(ids, list) and len(ids) == len(layers))
            sizes = []
            packed = 0
            for part, diff_id in zip(layers, ids, strict=True):
                _check(isinstance(part, dict) and type(part.get("size")) is int)
                packed += part["size"]
                _check(packed <= MAX_IMAGE)
                sizes.append(_layer(folder, part, diff_id, staged, MAX_IMAGE - staged.tell()))
        except (OSError, EOFError, zlib.error, RecursionError) as exc:
            raise ValueError("Unreadable Northwind image for EFI") from exc

        staged.seek(0)
        names = [f"layers/{i}.tar" for i in range(len(sizes))]
        filename = config_id[7:] + ".json"
        manifest = json.dumps([dict(Config=filename, RepoTags=[tag], Layers=names)]).encode()
        with tarfile.open(fileobj=stream, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
            _put(archive, filename, io.BytesIO(raw), len(raw))
            for name, size in zip(names, sizes, strict=True):
                _put(archive, name, staged, size)
            _put(archive, "manifest.json", io.BytesIO(manifest), len(manifest))
    return config_id
