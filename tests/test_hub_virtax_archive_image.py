"""Offline classic Docker import format. No daemon or registry is involved."""

import gzip
import hashlib
import io
import json
import tarfile

import pytest

from scripts import hub_virtax_archive_image as exporter


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def blob(root, media_type, raw):
    value = digest(raw)
    (root / "blobs" / "sha256" / value[7:]).write_bytes(raw)
    return dict(mediaType=media_type, digest=value, size=len(raw))


def layer(name):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        archive.addfile(tarfile.TarInfo(name))
    return output.getvalue()


def layout(root, *, docker=False, user="1000:1010"):
    (root / "blobs" / "sha256").mkdir(parents=True)
    (root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    raw = [layer("first"), layer("second")]
    layers = [
        blob(root, exporter.PLAIN[int(docker)], raw[0]),
        blob(root, exporter.GZIP[int(docker)], gzip.compress(raw[1])),
    ]
    config = dict(
        os="linux",
        architecture="amd64",
        config=dict(User=user),
        rootfs=dict(type="layers", diff_ids=[digest(data) for data in raw]),
    )
    manifest = dict(schemaVersion=2, mediaType=exporter.MANIFESTS[int(docker)], layers=layers)
    return config, manifest, raw


def store(root, config, manifest):
    media = exporter.CONFIGS[exporter.MANIFESTS.index(manifest["mediaType"])]
    raw = json.dumps(config, indent=2).encode()
    manifest["config"] = blob(root, media, raw)
    return blob(root, manifest["mediaType"], json.dumps(manifest).encode()), digest(raw)


@pytest.mark.parametrize("docker,user,service", [(True, "65534", "api"), (False, "", "worker")])
def test_classic_archive_preserves_pinned_config_and_order(tmp_path, docker, user, service):
    config, manifest, raw = layout(tmp_path, docker=docker, user=user)
    descriptor, config_id = store(tmp_path, config, manifest)
    descriptor["annotations"] = {"org.opencontainers.image.ref.name": "../../untrusted"}
    tag = f"relay-efi-{service}:fixture"
    output = io.BytesIO()
    result = exporter.export_image(output, tmp_path, descriptor, tag=tag, config_id=config_id)
    assert result == config_id
    output.seek(0)
    with tarfile.open(fileobj=output, mode="r:") as archive:
        cfg = config_id[7:] + ".json"
        names = ["layers/0.tar", "layers/1.tar"]
        assert archive.getnames() == [cfg, *names, "manifest.json"]
        assert all(member.isfile() for member in archive)
        assert json.load(archive.extractfile("manifest.json")) == [
            dict(Config=cfg, RepoTags=[tag], Layers=names)
        ]
        assert archive.extractfile(cfg).read() == json.dumps(config, indent=2).encode()
        assert [archive.extractfile(name).read() for name in names] == raw


class RejectWrites:
    def write(self, _):
        pytest.fail("Archive output started before validating all inputs")


def reject(root, descriptor, config_id, tag="relay-efi-observer:fixture"):
    with pytest.raises(ValueError):
        exporter.export_image(RejectWrites(), root, descriptor, tag=tag, config_id=config_id)


@pytest.mark.parametrize("member", ["manifest", "config", "last"])
@pytest.mark.parametrize("fault", ["corrupt", "symlink", "missing"])
def test_recheck_every_blob_before_any_output(tmp_path, member, fault):
    config, manifest, _ = layout(tmp_path)
    descriptor, config_id = store(tmp_path, config, manifest)
    part = {"manifest": descriptor, "config": manifest["config"], "last": manifest["layers"][-1]}[member]
    src = tmp_path / "blobs" / "sha256" / part["digest"][7:]
    old = src.rename(tmp_path / "old")
    if fault == "corrupt":
        data = old.read_bytes()
        src.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif fault == "symlink":
        src.symlink_to(old)
    reject(tmp_path, descriptor, config_id)


def test_reject_unpinned_destination_identity_and_layout(tmp_path):
    config, manifest, _ = layout(tmp_path)
    descriptor, config_id = store(tmp_path, config, manifest)
    reject(tmp_path, descriptor, digest(b"another image"))
    reject(tmp_path, descriptor | dict(platform=dict(os="linux", architecture="arm64")), config_id)
    for tag in ("relay-efi-api:latest", "someone/api:fixture", "relay-efi-unknown:fixture", ""):
        reject(tmp_path, descriptor, config_id, tag)
    for change in (dict(digest="../outside"), dict(size=True), dict(size=1), dict(mediaType="unknown")):
        reject(tmp_path, descriptor | change, config_id)
    (tmp_path / "oci-layout").write_text('{"imageLayoutVersion":"unsupported"}')
    reject(tmp_path, descriptor, config_id)


def test_compressed_bytes_cannot_masquerade_as_the_uncompressed_diff(tmp_path):
    config, manifest, _ = layout(tmp_path)
    last = manifest["layers"][-1]
    last["mediaType"] = exporter.PLAIN[0]
    config["rootfs"]["diff_ids"][-1] = last["digest"]
    reject(tmp_path, *store(tmp_path, config, manifest))


def test_reject_inconsistent_but_correctly_hashed_metadata(tmp_path):
    config, manifest, _ = layout(tmp_path)
    for change in (
        dict(os="windows"),
        dict(architecture="arm64"),
        dict(rootfs={"type": "other", "diff_ids": config["rootfs"]["diff_ids"]}),
        dict(rootfs={"type": "layers", "diff_ids": []}),
        dict(rootfs={"type": "layers", "diff_ids": config["rootfs"]["diff_ids"][::-1]}),
    ):
        reject(tmp_path, *store(tmp_path, config | change, manifest))
    last = manifest["layers"][-1]
    first = manifest["layers"][0]
    for part in (
        last | dict(size=last["size"] - 1),
        last | dict(mediaType="application/vnd.oci.image.layer.v1.tar+zstd"),
        blob(tmp_path, exporter.GZIP[0], b"not compressed"),
        blob(tmp_path, exporter.GZIP[0], gzip.compress(b"changed")),
        blob(tmp_path, exporter.GZIP[0], gzip.compress(b"truncated")[:-1]),
    ):
        reject(tmp_path, *store(tmp_path, config, manifest | dict(layers=[first, part])))
    reject(tmp_path, *store(tmp_path, config, manifest | dict(schemaVersion=1)))
    reject(tmp_path, *store(tmp_path, config, manifest | dict(layers=[])))


def test_total_expanded_bytes_are_bounded(tmp_path, monkeypatch):
    config, manifest, raw = layout(tmp_path)
    descriptor, config_id = store(tmp_path, config, manifest)
    total = sum(map(len, raw))
    assert sum(part["size"] for part in manifest["layers"]) < total - 1
    monkeypatch.setattr(exporter, "MAX_IMAGE", total - 1)
    reject(tmp_path, descriptor, config_id)
    monkeypatch.setattr(exporter, "MAX_IMAGE", total)
    exporter.export_image(
        io.BytesIO(), tmp_path, descriptor, tag="relay-efi-web:fixture", config_id=config_id
    )
