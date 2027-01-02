"""Offline checks for the operator's registry boundary and independent image cache."""

import io
import json
from email.message import Message
from types import SimpleNamespace

import pytest

from scripts import hub_host_oci
from scripts.hub_build import PINS, lab_sources
from scripts.hub_host_oci import _archive
from scripts.hub_orders import PROJECT
from server.hub_build import BuildError, build_key, tree_digest
from server.hub_build_local import sha, verify_image
from server.hub_host import HostingError
from server.hub_registry import Registry, RegistryBuilder, _upload_path

ORIGIN = "https://images.invalid:5443"
PREFIX = "/v2/relay/northwind/api/blobs/uploads/"
DIGEST = "sha256:" + "a" * 64
MEDIA = "application/vnd.oci.image.manifest.v1+json"


@pytest.mark.parametrize(
    "origin",
    [
        "http://host",
        "//host",
        "https://me@host",
        "https://host/path",
        "https://host:0",
        "https://host?user=1",
        "https://host#app",
    ],
)
def test_invalid_registry(origin):
    with pytest.raises(BuildError):
        Registry(origin, "northwind", lambda: None)


@pytest.mark.parametrize(
    "bad",
    [
        "https://other.invalid" + PREFIX + "one",
        "//images.invalid:5443" + PREFIX + "one",
        "http://images.invalid:5443" + PREFIX + "one",
        PREFIX.replace("api", "web") + "one",
        PREFIX + "one#ref",
        PREFIX + "one?d%69gest=something",
        PREFIX + "one?digest=",
        PREFIX + "../another",
        PREFIX + "one\n",
        None,
    ],
)
def test_upload_location_stays_on_one_repository(bad):
    with pytest.raises(BuildError):
        _upload_path(bad, ORIGIN, PREFIX, DIGEST)


@pytest.mark.parametrize("origin", [ORIGIN, ""])
def test_upload_keeps_opaque_server_query(origin):
    path = PREFIX + "job-31?_state=opaque%3D%2B"
    assert _upload_path(origin + path, ORIGIN, PREFIX, DIGEST) == path + "&digest=" + DIGEST


@pytest.fixture
def build(tmp_path, monkeypatch):
    sources, grant = lab_sources()
    source = sources["api"]
    root = tmp_path / "compiler"
    folder = root / "blobs" / "sha256"
    folder.mkdir(parents=True)
    (root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')

    def store(data):
        (folder / sha(data)).write_bytes(data)
        return {"size": len(data), "digest": "sha256:" + sha(data)}

    config = store(b'{"os":"linux","architecture":"arm64","config":{"User":"65534"}}')
    layer = store(b"layer")
    image = store(
        json.dumps(dict(mediaType=MEDIA, schemaVersion=2, config=config, layers=[layer])).encode()
    )
    image["mediaType"] = MEDIA
    files = {"api.py": b"pass"}
    inputs = dict(
        source=source,
        commit=PINS["api"],
        platform="linux/arm64",
        tree_sha256=tree_digest(files),
        recipe_sha256=sha(b"pinned"),
        dependencies={},
    )
    record = dict(key=build_key(**inputs), inputs=inputs, image=image, exit_code=0)
    original = SimpleNamespace(
        root=root,
        platform="linux/arm64",
        layout=root,
        build=lambda *_: record,
        inspect=lambda key: record,
    )
    registry = Registry(ORIGIN, "northwind", lambda: None)
    builder = RegistryBuilder(original, registry, tmp_path / "runtime")
    case = SimpleNamespace(
        builder=builder,
        files=files,
        source=source,
        record=record,
        grant=grant,
        sent=[],
        remote={},
        fault=None,
        layer=layer["digest"],
    )

    def request(method, path, *, data=None, media=None, limit=0):
        case.sent.append((method, path))
        headers = Message()
        if method == "POST":
            if case.fault == "revoke":
                grant["active"] = False
            headers["Location"] = ORIGIN + path + "job?_state=1"
            return 202, headers, b""
        name = path.split("digest=")[1] if "digest=" in path else path.split("/")[-1]
        if method == "PUT":
            assert name == "sha256:" + sha(data)
            if case.fault == "unknown":
                raise BuildError("Lost reply")
            case.remote[name] = data
            if case.fault == "lost" and name == case.layer:
                raise BuildError("Lost reply")
            headers["Docker-Content-Digest"] = name
            return 201, headers, b""
        if name not in case.remote:
            return 404, headers, b""
        contents = case.remote[name]
        headers["Content-Length"] = str(len(contents))
        headers["Docker-Content-Digest"] = name
        if media:
            headers["Content-Type"] = media
        if method == "HEAD":
            return 200, headers, b""
        assert method == "GET" and limit > 0
        if name == case.layer:
            if case.fault == "corrupt":
                contents = b"other"
            if case.fault == "redirect":
                return 307, headers, b""
        return 200, headers, contents

    monkeypatch.setattr(registry, "_request", request)
    case.run = lambda: builder.build(case.source, PINS["api"], case.files, lambda: grant)
    return case


@pytest.mark.parametrize("fault", ["cross_project", "tree", "image", "source", "platform", "config"])
def test_only_bound_builds_can_upload(build, fault):
    if fault == "cross_project":
        build.source = build.source | {"project_id": "other"}
    if fault == "tree":
        build.files["api.py"] = b"changed"
    if fault == "image":
        build.record["image"]["digest"] = "sha256:invalid"
    if fault == "source":
        build.grant["generation"] += 1
    if fault in ("platform", "config"):
        build.builder.platform = "linux/amd64"
    if fault == "config":
        # A consistent new cache key cannot turn the ARM config into an x86 image.
        build.record["inputs"]["platform"] = "linux/amd64"
        build.record["key"] = build_key(**build.record["inputs"])
    with pytest.raises(BuildError):
        build.run()
    assert not build.sent


def test_guest_archive_checks_target_before_writing_a_byte(build):
    stream = io.BytesIO()
    args = stream, build.builder.builder.layout, build.record["image"], "lab:fixture"
    with pytest.raises(BuildError, match="platform mismatch"):
        _archive(*args, platform="linux/amd64")
    assert not stream.getvalue()
    _archive(*args, platform="linux/arm64")
    assert stream.getvalue()


@pytest.mark.parametrize("prefix", ["hub-repair", "relay-refund"])
def test_repair_drills_reject_wrong_target_before_import(build, tmp_path, monkeypatch, prefix):
    monkeypatch.setattr(hub_host_oci, "local_endpoint", lambda: "unix:///fixture")
    monkeypatch.setattr(hub_host_oci, "command", lambda *args: "amd64")
    files = {p.name: p.read_bytes() for p in (PROJECT / "api").iterdir() if p.is_file()}
    inputs = build.record["inputs"] | {"tree_sha256": tree_digest(files)}
    key = build_key(**inputs)
    (tmp_path / "summary.json").write_text(json.dumps({"builds": {"api": key}}))
    (tmp_path / f"{key}.json").write_text(json.dumps(build.record | {"key": key, "inputs": inputs}))
    with pytest.raises(HostingError, match="native Northwind"):
        hub_host_oci.load_lab_api(tmp_path, f"localhost/{prefix}-abcdef:api", None)


def test_separate_pull_checks_guest_platform_before_indexing(build, tmp_path):
    assert build.run() == build.record
    consumer = RegistryBuilder(build.builder.builder, build.builder.registry, tmp_path / "fresh")
    consumer.platform = "linux/amd64"
    with pytest.raises(BuildError, match="platform"):
        consumer.inspect(build.record["key"])
    build.record["inputs"]["platform"] = "linux/amd64"
    build.record["key"] = build_key(**build.record["inputs"])
    with pytest.raises(BuildError, match="OCI platform mismatch"):
        consumer.inspect(build.record["key"])
    assert not (consumer.layout / "index.json").exists()


@pytest.mark.parametrize("fault", ["revoke", "unknown", "corrupt", "redirect"])
def test_reject_unconfirmed_publication_before_runtime_admission(build, fault):
    build.fault = fault
    with pytest.raises(BuildError):
        build.run()
    assert not (build.builder.layout / "index.json").exists()
    if fault in ("revoke", "unknown"):
        assert len([1 for method, _ in build.sent if method == "PUT"]) == int(fault == "unknown")
        assert not build.remote


def test_lost_blob_reply_and_missing_remote_layer(build):
    build.fault = "lost"
    assert build.run() == build.record
    assert len([1 for method, _ in build.sent if method == "PUT"]) == 3
    verify_image(build.builder.layout, build.record["image"])
    del build.remote[build.layer]
    build.sent.clear()
    with pytest.raises(BuildError, match="mismatch"):
        build.builder.inspect(build.record["key"])
    assert all(method == "GET" for method, _ in build.sent)


def test_never_export_provider_failure():
    def bad():
        raise ValueError("sensitive provider details")

    registry = Registry(ORIGIN, "northwind", bad)
    with pytest.raises(BuildError, match="authentication unavailable") as exc:
        registry._request("GET", "/v2/")
    assert "sensitive" not in str(exc.value)
