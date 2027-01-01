"""Opt-in Distribution integration on a disposable localhost TLS listener."""

import base64
import json
import secrets
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from scripts.hub_build import PINS, lab_sources
from scripts.hub_host_docker import certificate, command, local_endpoint, wait
from scripts.hub_orders import source_repo
from server.hub_build import BuildError
from server.hub_build_local import Builder, verify_image
from server.hub_registry import Registry, RegistryBuilder

IMAGE = "registry@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"


@contextmanager
def private_registry(project):
    docker = ("docker", "--host", local_endpoint())
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        certificate(root, "localhost")
        shared = root / "server"
        shared.mkdir(mode=0o700)
        for name in ("server.crt", "server.key"):
            (root / name).rename(shared / name)
        password = secrets.token_hex(28)
        entry = command("htpasswd", "-niB", "builder", data=(password + "\n").encode())
        (shared / "users").write_text(entry + "\n")
        auth = "Basic " + base64.b64encode(f"builder:{password}".encode()).decode()
        cid = command(
            *docker,
            "run",
            "-d",
            "--pull=never",
            "--rm",
            "--name",
            "relay-oci-" + secrets.token_hex(8),
            "-p",
            "127.0.0.1::5000",
            "-v",
            f"{shared}:/run/tls:ro",
            "-e",
            "REGISTRY_HTTP_TLS_CERTIFICATE=/run/tls/server.crt",
            "-e",
            "REGISTRY_HTTP_TLS_KEY=/run/tls/server.key",
            "-e",
            "REGISTRY_AUTH=htpasswd",
            "-e",
            "REGISTRY_AUTH_HTPASSWD_REALM=test",
            "-e",
            "REGISTRY_AUTH_HTPASSWD_PATH=/run/tls/users",
            "-e",
            "REGISTRY_HTTP_RELATIVEURLS=true",
            "-e",
            "OTEL_TRACES_EXPORTER=none",
            IMAGE,
        )
        try:
            host, port = command(*docker, "port", cid, "5000/tcp").split(":")
            assert host == "127.0.0.1" and port.isdigit()
            origin = f"https://localhost:{port}"
            registry = Registry(origin, project, lambda: auth, ca_file=root / "ca.crt")

            def ready():
                try:
                    return registry._request("GET", "/v2/", limit=8)[0] == 200
                except BuildError:
                    return False

            wait(ready)
            denied = Registry(origin, project, lambda: "Basic eDph", ca_file=root / "ca.crt")
            assert denied._request("GET", "/v2/")[0] == 401
            yield registry
        finally:
            command(*docker, "rm", "-f", cid)


def test_private_distribution(tmp_path, monkeypatch):
    sources, grant = lab_sources()
    source = sources["api"]
    assert source_repo("api", tmp_path) == PINS["api"]
    files = {p.name: p.read_bytes() for p in (tmp_path / "api").iterdir() if p.is_file()}
    original = Builder(tmp_path / "compiler")
    with private_registry("northwind") as registry:
        compiler = RegistryBuilder(original, registry, tmp_path / "consumer")
        actual = registry._request
        writes = []

        def lose_reply(method, path, **kwargs):
            result = actual(method, path, **kwargs)
            if method in ("POST", "PUT"):
                writes.append((method, path.split("?")[0]))
            if method == "PUT" and "/manifests/" in path:
                assert result[0] == 201
                raise BuildError("Lost registry reply")
            return result

        monkeypatch.setattr(registry, "_request", lose_reply)
        record = compiler.build(source, PINS["api"], files, lambda: grant)
        descriptor = record["image"]
        verify_image(compiler.layout, descriptor)
        assert sum("/manifests/" in path for _, path in writes) == 1
        count = len(writes)
        assert compiler.build(source, PINS["api"], files, lambda: grant) == record
        assert len(writes) == count
        (compiler.layout / "blobs" / "sha256" / descriptor["digest"][7:]).unlink()
        assert compiler.inspect(record["key"]) == record
        verify_image(compiler.layout, descriptor)
        assert len(writes) == count
        with pytest.raises(BuildError, match="content mismatch"):
            registry.pull(sources["web"], descriptor, compiler.layout)
        with pytest.raises(BuildError, match="Revoked"):
            compiler.build(source, PINS["api"], files, lambda: grant | {"active": False})
        assert len(writes) == count
        print(
            json.dumps(
                dict(
                    backend=IMAGE,
                    digest=descriptor["digest"],
                    key=record["key"],
                    writes=count,
                    replay_writes=0,
                    lost_manifest_reply=True,
                    tls="localhost",
                    wrong_password=401,
                )
            )
        )
