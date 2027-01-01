"""Guest image builder with tiny local save archives and a disconnected Docker CLI."""

import gzip
import hashlib
import io
import json
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from scripts import hub_virtax_refund_build as builder
from scripts.hub_orders import PROJECT
from scripts.hub_refund_lab import fixture, tree_digest
from scripts.hub_virtax_development import INPUTS

VARIANTS = ("original", "candidate1", "candidate2")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pack(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as out:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            out.addfile(info, io.BytesIO(body))
    return data.getvalue()


def unpack(data):
    with tarfile.open(fileobj=io.BytesIO(data)) as source:
        return {item.name: source.extractfile(item).read() for item in source if item.isfile()}


def base(root, *, compressed=False, damage=None):
    layers = [pack({"bin/python": b"test only"}), pack({"etc/os-release": b"linux"})]
    config = dict(
        architecture="amd64",
        os="linux",
        config=dict(Env=["PATH=/bin"], Cmd=["python3"], Labels={"test": "preserved"}),
        history=[dict(created_by="base"), dict(empty_layer=True), dict(created_by="runtime")],
        rootfs=dict(type="layers", diff_ids=["sha256:" + sha(item) for item in layers]),
    )
    if damage == "architecture":
        config["architecture"] = "arm64"
    raw = json.dumps(config, indent=1).encode()
    key = sha(raw)
    archive = {}
    config_name = "blobs/sha256/" + key if compressed else key + ".json"
    archive[config_name] = raw
    paths = []
    for layer in layers:
        data = gzip.compress(layer) if compressed else layer
        name = "blobs/sha256/" + sha(data) if compressed else sha(data) + "/layer.tar"
        paths.append(name)
        archive[name] = data
    if damage == "layer":
        archive[paths[-1]] = b"changed"
    if damage == "missing":
        paths.pop()
    tags = ["other:tag"] if damage == "tag" else [builder.BASE]
    manifest = dict(Config=config_name, RepoTags=tags, Layers=paths)
    archive["manifest.json"] = json.dumps([manifest] * (2 if damage == "ambiguous" else 1)).encode()
    (root / "cache" / "python.tar").write_bytes(pack(archive))
    return "sha256:" + key, config, layers


@pytest.fixture
def guest(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    (tmp_path / "cache").mkdir()
    for name in ("api", "web"):
        path = name + ".py"
        (app / path).write_bytes((PROJECT / name / path).read_bytes())
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    host = SimpleNamespace(sysname="Linux", nodename="northwind-efi", machine="x86_64")
    monkeypatch.setattr(builder, "os", SimpleNamespace(uname=lambda: host))
    calls = []
    images = {}
    loaded = []

    def run(command, *, stdin, env, stdout, stderr, check, timeout):
        assert command[:4] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "image"]
        assert env == dict(PATH="/usr/bin:/bin") and check and stderr == subprocess.PIPE and timeout < 30
        calls.append(command[4])
        if command[4:] == ["save", builder.BASE]:
            stdout.write((tmp_path / "saved.tar").read_bytes())
            return SimpleNamespace(stdout=None)
        assert stdout == subprocess.PIPE
        if command[4:] == ["load"]:
            loaded.append(stdin.read())
            files = unpack(loaded[-1])
            (entry,) = json.loads(files["manifest.json"])
            (tag,) = entry["RepoTags"]
            assert tag.startswith("northwind-refund:")
            images[tag] = "sha256:" + sha(files[entry["Config"]])
            return SimpleNamespace(stdout=b"Loaded")
        assert command[4:-1] == ["inspect", "--format", "{{.Id}}"] and stdin == subprocess.DEVNULL
        return SimpleNamespace(stdout=images[command[-1]].encode())

    monkeypatch.setattr(builder, "subprocess", SimpleNamespace(run=run, PIPE=subprocess.PIPE))
    return SimpleNamespace(root=tmp_path, images=images, loaded=loaded, calls=calls, host=host)


def test_pins_follow_controller_fixtures():
    assert builder.TREES == {tree_digest(fixture(name)) for name in VARIANTS}
    assert builder.APP == {name + ".py": INPUTS[name] for name in ("api", "web")}


@pytest.mark.parametrize("compressed", [False, True])
def test_offline_idempotent_load_and_layer_contents(guest, compressed):
    image, config, layers = base(guest.root, compressed=compressed)
    guest.images[builder.BASE] = image
    results = set()
    for variant in VARIANTS:
        files = fixture(variant)
        ident = builder.build(files)
        assert ident == builder.build(dict(reversed(files.items())))
        assert guest.loaded[-2] == guest.loaded[-1]
        saved = unpack(guest.loaded[-1])
        (entry,) = json.loads(saved["manifest.json"])
        assert ident == "sha256:" + sha(saved[entry["Config"]])
        actual = json.loads(saved[entry["Config"]])
        assert actual["config"] == config["config"]
        assert actual["history"][:-1] == config["history"]
        raw = [saved[name] for name in entry["Layers"]]
        assert raw[:-1] == layers
        assert actual["rootfs"]["diff_ids"] == ["sha256:" + sha(data) for data in raw]
        expected = files | {name: (guest.root / "app" / name).read_bytes() for name in builder.APP}
        assert unpack(raw[-1]) == {"refund/" + k: v for k, v in expected.items()}
        with tarfile.open(fileobj=io.BytesIO(raw[-1])) as archive:
            assert archive.getmember("refund").mode == 0o755
            assert all(
                t.uid == t.gid == t.mtime == 0 and (t.isdir() or t.mode == 0o644) for t in archive
            )
        assert files == fixture(variant)
        results.add(ident)
    assert len(results) == 3
    assert guest.calls == ["inspect", "load", "inspect", "inspect"] * 6


@pytest.mark.parametrize("change", ["api.py", "web.py", "extra", "source", "missing", "host"])
def test_refuse_unpinned_sources_before_docker(guest, change):
    files = fixture("original")
    if change in builder.APP:
        (guest.root / "app" / change).write_bytes(b"modified")
    elif change == "host":
        guest.host.nodename = "another"
    elif change == "extra":
        files["../other"] = b"x"
    elif change == "source":
        files["test_refund.py"] += b" "
    else:
        del files["worker.py"]
    with pytest.raises(ValueError):
        builder.build(files)
    assert not guest.calls


@pytest.mark.parametrize("damage", ["tag", "layer", "missing", "ambiguous", "architecture", "id"])
def test_refuse_unknown_or_damaged_base_before_load(guest, damage):
    image, _, _ = base(guest.root, damage=damage)
    guest.images[builder.BASE] = image if damage != "id" else "sha256:" + "0" * 64
    with pytest.raises(ValueError):
        builder.build(fixture("original"))
    assert guest.calls == ["inspect"]


@pytest.mark.parametrize("damage", ["base", "loaded"])
def test_verify_base_and_loaded_image_after_import(guest, monkeypatch, damage):
    image, _, _ = base(guest.root)
    guest.images[builder.BASE] = image
    read = builder._id

    def inspect(name):
        if guest.loaded and (name == builder.BASE) == (damage == "base"):
            return "sha256:" + "0" * 64
        return read(name)

    monkeypatch.setattr(builder, "_id", inspect)
    with pytest.raises(ValueError):
        builder.build(fixture("candidate1"))
    assert len(guest.loaded) == 1


@pytest.mark.parametrize("changed", [False, True])
def test_oci_only_cache_exports_the_same_loaded_base(guest, changed):
    image, _, _ = base(guest.root, compressed=True)
    guest.images[builder.BASE] = image
    path = guest.root / "cache" / "python.tar"
    (guest.root / "saved.tar").write_bytes(path.read_bytes())
    expected = builder.build(fixture("original"))
    guest.calls.clear()
    archive = unpack(path.read_bytes())
    (entry,) = json.loads(archive.pop("manifest.json"))
    archive.update({"oci-layout": b'{"imageLayoutVersion":"1.0.0"}', "index.json": b"{}"})
    if changed:
        archive[entry["Config"]] = b"invalid"
    path.write_bytes(pack(archive))
    if changed:
        with pytest.raises(ValueError):
            builder.build(fixture("original"))
        assert guest.calls == ["inspect"]
    else:
        assert builder.build(fixture("original")) == expected
        assert guest.calls == ["inspect", "save", "load", "inspect", "inspect"]
