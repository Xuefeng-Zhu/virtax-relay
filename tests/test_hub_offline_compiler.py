"""Verify Northwind build admission from an existing, read-only cache."""

import json
from types import SimpleNamespace

import pytest

from scripts.hub_build import PINS, lab_sources
from server import hub_build_local as local
from server.hub_build import BASE, BuildError, build_key, tree_digest
from server.hub_build_local import BINARY, FILES, WHEELS, Builder, OfflineCompiler, recipe, sha


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Unexpected subprocess, network request or cache write")

    monkeypatch.setattr(local, "subprocess", None)
    for name in ("wheels", "urlopen", "atomic"):
        monkeypatch.setattr(local, name, fail)


def cache(root, name="api", platform="linux/amd64", **changes):
    """Create a tiny compiler result independently of the cache lookup code."""
    sources, grant = lab_sources()
    files = {path: path.encode() for path in FILES[name]}
    layout = root / "oci"
    blobs = layout / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def store(data):
        (blobs / sha(data)).write_bytes(data)
        return {"digest": "sha256:" + sha(data), "size": len(data)}

    metadata = dict(os="linux", architecture=platform.split("/")[1], config={"User": "65534"})
    config = store(json.dumps(metadata).encode())
    manifest = dict(schemaVersion=2, config=config, layers=[store(b"layer")])
    image = store(json.dumps(manifest).encode())
    inputs = dict(
        source=sources[name],
        commit=PINS[name],
        platform=platform,
        tree_sha256=tree_digest(files),
        recipe_sha256=sha(recipe(name)),
        dependencies=WHEELS | {"psycopg-binary/3.3.3": BINARY[platform]} if name == "api" else {},
    )
    inputs.update(changes)
    key = build_key(**inputs)
    record = dict(key=key, inputs=inputs, base=BASE, exit_code=0, image=image)
    (root / (key + ".json")).write_text(json.dumps(record))
    entry = image | {"annotations": {"org.opencontainers.image.ref.name": name + "-" + key}}
    (layout / "index.json").write_text(json.dumps(dict(schemaVersion=2, manifests=[entry])))
    return record, files, grant


@pytest.mark.parametrize("platform", BINARY)
@pytest.mark.parametrize("name", ["api", "web"])
def test_existing_cache_without_docker_or_writes(tmp_path, monkeypatch, name, platform):
    record, files, grant = cache(tmp_path, name, platform)
    monkeypatch.setenv("DOCKER_HOST", "unusable")

    def snapshot():
        return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in tmp_path.rglob("*")}

    before = snapshot()
    compiler = OfflineCompiler(tmp_path, platform=platform)
    assert compiler.inspect(record["key"]) == record
    source = record["inputs"]["source"]
    assert compiler.build(source, PINS[name], files, lambda: grant) == record
    assert snapshot() == before


def test_no_creation_on_miss(tmp_path):
    sources, grant = lab_sources()
    compiler = OfflineCompiler(tmp_path / "missing", platform="linux/amd64")
    with pytest.raises(BuildError, match="No matching offline build"):
        compiler.build(sources["web"], PINS["web"], dict.fromkeys(FILES["web"], b""), lambda: grant)
    with pytest.raises(BuildError):
        compiler.inspect("a" * 64)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("target", [None, "", "linux/386", ["linux/amd64"]])
def test_offline_compiler_requires_explicit_supported_platform(tmp_path, target):
    with pytest.raises(BuildError, match="Platform not pinned"):
        OfflineCompiler(tmp_path, platform=target)


@pytest.mark.parametrize("fault", ["extra", "tree", "commit", "grant", "revoked", "platform", "project"])
def test_live_scope_and_exact_inputs(tmp_path, fault):
    record, files, grant = cache(tmp_path)
    source, commit = record["inputs"]["source"], PINS["api"]
    scope = iter([grant, grant | {"active": fault != "revoked"}])
    if fault == "extra":
        files["settings"] = b"extra"
    elif fault == "tree":
        files["api.py"] = b"changed"
    elif fault == "commit":
        commit = "a" * 40
    elif fault == "grant":
        grant["active"] = False
    elif fault == "project":
        source["project_id"] = grant["project_id"] = "different"
    compiler = OfflineCompiler(
        tmp_path, platform="linux/arm64" if fault == "platform" else "linux/amd64"
    )
    with pytest.raises(BuildError):
        compiler.build(source, commit, files, lambda: next(scope))


@pytest.mark.parametrize("change", [dict(dependencies={}), dict(recipe_sha256="a" * 64)])
def test_rehashed_record_cannot_override_pins(tmp_path, change):
    record, _, _ = cache(tmp_path, **change)
    compiler = OfflineCompiler(tmp_path, platform="linux/amd64")
    with pytest.raises(BuildError, match="Cache input mismatch"):
        compiler.inspect(record["key"])


@pytest.mark.parametrize("fault", ["manifest", "missing", "index", "record", "layer"])
def test_partial_or_corrupt_cache_is_never_rebuilt(tmp_path, fault):
    record, files, grant = cache(tmp_path)
    compiler = OfflineCompiler(tmp_path, platform="linux/amd64")
    blobs = compiler.layout / "blobs" / "sha256"
    if fault == "index":
        (compiler.layout / "index.json").write_text('{"manifests":[]}')
    elif fault == "record":
        (tmp_path / (record["key"] + ".json")).write_text("{")
    elif fault == "manifest":
        (blobs / record["image"]["digest"][7:]).write_bytes(b"replaced")
    elif fault == "missing":
        (blobs / sha(b"layer")).unlink()
    else:
        (blobs / sha(b"layer")).write_bytes(b"other")
    with pytest.raises(BuildError):
        compiler.build(record["inputs"]["source"], PINS["api"], files, lambda: grant)


def test_writable_builder_still_dispatches_misses(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    writes = {}
    monkeypatch.setattr(local, "atomic", lambda path, record: writes.update({path.name: record}))
    replies = iter(["unix:///fixture", "Driver: docker"])
    monkeypatch.setattr(Builder, "docker", lambda *args: next(replies))
    compiler = Builder(tmp_path, platform="linux/amd64")
    sources, grant = lab_sources()

    def fail_build(command, **kwargs):
        assert command[:3] == ["docker", "buildx", "build"]
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(local, "subprocess", SimpleNamespace(run=fail_build))
    with pytest.raises(BuildError, match="Isolated build failed"):
        compiler.build(sources["web"], PINS["web"], dict.fromkeys(FILES["web"], b""), lambda: grant)
    writes.pop("oci-layout")
    ((path, record),) = writes.items()
    assert path == build_key(**record["inputs"]) + ".failed.json"
    assert record["exit_code"] == 1
