"""Opt-in x86-64 Northwind build, registry round trip and offline execution."""

import json
from contextlib import ExitStack

import pytest
from hub_registry_oci import private_registry

from scripts.hub_build import exercise
from scripts.hub_host_docker import command, local_endpoint
from scripts.hub_host_oci import load
from server.hub_build import BuildError
from server.hub_build_local import BINARY, Builder
from server.hub_registry import RegistryBuilder

TARGET = "linux/amd64"
PROBE = """
import os, platform
assert platform.machine() == "x86_64" and os.getuid() == 65534
print(platform.machine(), os.getuid())
"""
API = """
import psycopg, redis
from psycopg import pq
assert pq.__impl__ == "binary"
print(psycopg.__version__, pq.__impl__, redis.__version__)
"""


def test_guest_images(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_BUILD_BROKER_CANARY", "")
    endpoint = local_endpoint()
    root = tmp_path / "build"
    summary = exercise(root, False, platform=TARGET)
    assert set(summary["builds"]) == {"web", "api", "api_patch"}
    assert summary["platform"] == TARGET and summary["failed_build_kept_active"]
    compiler = Builder(root, platform=TARGET)
    other = Builder(root, platform="linux/arm64")
    with private_registry("northwind") as registry:
        runtime = RegistryBuilder(compiler, registry, tmp_path / "runtime")
        for service, key in summary["builds"].items():
            with pytest.raises(BuildError, match="Cache input mismatch"):
                other.inspect(key)
            record = compiler.inspect(key)
            inputs = record["inputs"]
            image = record["image"]
            if service.startswith("api"):
                assert inputs["dependencies"]["psycopg-binary/3.3.3"] == BINARY[TARGET]
            registry.publish(inputs["source"], compiler.layout, image, lambda: None, platform=TARGET)
            assert runtime.inspect(key) == record
            with ExitStack() as cleanup:
                with pytest.raises(BuildError, match="OCI platform mismatch"):
                    load(runtime.layout, image, cleanup, endpoint=endpoint, platform="linux/arm64")
                identity = load(runtime.layout, image, cleanup, endpoint=endpoint, platform=TARGET)
                result = command(
                    "docker",
                    "--host",
                    endpoint,
                    "run",
                    "--platform",
                    TARGET,
                    "--network=none",
                    "--pull=never",
                    "--rm",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--entrypoint",
                    "python",
                    identity,
                    "-B",
                    "-c",
                    PROBE + (API if service.startswith("api") else ""),
                )
                print(json.dumps(dict(service=service, digest=image["digest"], probe=result)))
