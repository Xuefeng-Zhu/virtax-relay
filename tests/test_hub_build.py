import io
import tarfile

import pytest

from scripts.hub_build import lab_sources
from scripts.hub_orders import PG, REDIS
from server.hub_build import (
    BuildError,
    authorize_source,
    checkout,
    northwind_services,
    observed_revision,
    revision,
    tree_digest,
)
from server.hub_build_local import Builder, blob, context, sha


@pytest.mark.parametrize("target", [None, "linux/arm64", "linux/amd64"])
def test_local_builder_targets_guest_and_defaults_to_host(tmp_path, monkeypatch, target):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    calls = []

    def docker(self, command, *args):
        calls.append(command)
        return {"context": "unix:///test", "version": "arm64", "buildx": "Driver: docker"}[command]

    monkeypatch.setattr(Builder, "docker", docker)
    assert Builder(tmp_path, platform=target).platform == (target or "linux/arm64")
    assert ("version" in calls) == (target is None)


@pytest.mark.parametrize("target", ["", "linux/386", "windows/amd64", ["linux/arm64"]])
def test_unsupported_target_rejected_before_build(tmp_path, target):
    with pytest.raises(BuildError, match="Platform not pinned"):
        Builder(tmp_path / "unused", platform=target)
    assert not list(tmp_path.iterdir())


def services():
    return northwind_services({k: "sha256:" + v * 64 for k, v in zip(("web", "api", "worker"), "abc")})


@pytest.mark.parametrize(
    "change",
    [
        {"project_id": "other"},
        {"active": False},
        {"repositories": []},
        {"generation": 2},
        {"installation_id": 2},
        {"write_repo_id": None},
    ],
)
def test_one_repository_and_current_grant(change):
    sources, grant = lab_sources()
    authorize_source(sources["api"], grant, repair=True)
    with pytest.raises(BuildError):
        authorize_source(sources["api"], grant | change, repair=True)
    with pytest.raises(BuildError):
        authorize_source(sources["web"], grant, repair=True)


def test_directory_scope_and_revocation_during_read():
    sources, grant = lab_sources()
    item = sources["api"]
    for value in ("../api", "/tmp", "api/../src", "api", ""):
        with pytest.raises(BuildError):
            authorize_source(item | {"directory": value}, grant)
    calls = []

    def fetch(source):
        calls.append(source)
        grant["active"] = False
        return "a" * 40, {"api.py": b""}

    for _ in range(2):
        with pytest.raises(BuildError, match="Revoked"):
            checkout(item, lambda: grant, fetch)
    assert calls == [item]


def test_one_image_no_source_and_no_repair():
    _, grant = lab_sources()
    image = dict(kind="image", project_id="northwind", service="worker", image="sha256:" + "b" * 64)
    assert authorize_source(image, grant) == image
    with pytest.raises(BuildError):
        authorize_source(image, grant, repair=True)
    with pytest.raises(BuildError):
        authorize_source(image | {"image": "worker:latest"}, grant)


def test_build_input_isolation():
    files = {"Dockerfile": b"RUN untrusted", "web.py": b"print(1)", ".dockerignore": b"hidden"}
    raw = context("web", files, {})
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert tar.getnames() == ["Dockerfile", "web.py"]
        recipe = tar.extractfile("Dockerfile").read()
        assert b"untrusted" not in recipe and b"--network=none" in recipe
    assert tree_digest(files) != tree_digest(files | {"web.py": b"print(2)"})
    with pytest.raises(BuildError):
        context("web", files | {".env": b"hidden"}, {})


def test_digest_binds_stored_bytes(tmp_path):
    root = tmp_path / "blobs" / "sha256"
    root.mkdir(parents=True)
    data = b"previous"
    (root / sha(data)).write_bytes(b"replaced")
    with pytest.raises(BuildError, match="blob changed"):
        blob(tmp_path, {"size": len(data), "digest": "sha256:" + sha(data)})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("command", ["python", "api.py"]),
        ("config_refs", {"API_VERSION": "config://api-version/42"}),
        ("image", "sha256:" + "d" * 64),
        ("depends_on", ["pg"]),
        ("migrations", ["orders-v2"]),
    ],
)
def test_revision_binds_every_field_and_retains_origins(field, value):
    data = services()
    original = revision(data)
    assert data["pg"]["image"] == PG and data["redis"]["image"] == REDIS
    data["api"]["depends_on"].reverse()
    assert revision(data) == original
    data["api"][field] = value
    updated = revision(data)
    assert original["digest"] != updated["digest"]
    proof = observed_revision({name: updated if name == "api" else original for name in data})
    assert proof["mixed"] and proof["actual"] == updated
    assert proof["origins"]["cron"] == original["id"]


def test_no_inline_secret_or_cycle_or_incomplete_release():
    data = services()
    data["api"]["config_refs"]["PGPASSWORD"] = "plain"
    with pytest.raises(BuildError):
        revision(data)
    data = services()
    data["api"]["depends_on"].append("web")
    with pytest.raises(BuildError):
        revision(data)
    del data["web"]
    with pytest.raises(BuildError):
        revision(data)
