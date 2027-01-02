"""Opt-in check of a clean v42 release on a standalone local Docker engine."""

import json
import os
import secrets
from contextlib import ExitStack
from pathlib import Path

import pytest

from scripts import hub_virtax_guest as probe
from scripts.hub_virtax_base_guest import BaseHost, images, release_spec
from server.hub_build import digest, northwind_services, revision
from server.hub_host import HostingError


def test_clean_launch_to_incident(tmp_path, monkeypatch):
    root = Path(os.environ["RELAY_HUB_VERIFIED_PAYLOAD"]).resolve(strict=True)
    source = json.loads((root / "base.json").read_bytes())
    assert digest(source) == os.environ["RELAY_HUB_PAYLOAD_BINDING"]
    paths = {name: tmp_path / name for name in probe.ROOTS}
    for name, folder in paths.items():
        folder.mkdir(mode=0o700)
        if name != "boot":
            (folder / "data").mkdir()
    monkeypatch.setattr(probe, "ROOTS", paths)
    refs = {n: source["release"]["services"][n]["image"] for n in ("api", "web", "worker")}
    approved = revision(northwind_services(refs, 42))
    spec = release_spec(source, (source["scope"][0], "release-lab", 1), "order-launch", approved["id"])
    with ExitStack() as cleanup:
        records = images(root, spec, install=True, cleanup=cleanup)
        host = BaseHost(paths["boot"], spec, records)
        cleanup.callback(host.close)
        host.ensure(approved)
        assert host.observe()["tls"]
        markers = {n: secrets.token_hex(32) for n in paths}
        probe.prepare_base(markers, query=host._sql, cache=host.cache)
        memory = secrets.token_bytes(32)

        def call(action):
            receipt = host.handle(memory, action, digest(spec))
            assert receipt["binding"] == digest(spec)
            return receipt["result"]

        assert call("lab-probe")["postgres"] is None
        fault = call("lab-order")
        assert fault["order_id"] == 1105 and fault["mismatch"] and fault["ready"]
        assert fault["postgres"] == "incompatible" and fault["redis"] == "pending" and fault["dead"] == 1
        assert fault["api_image"] == refs["api"] and fault["revision_id"] == approved["id"]
        with pytest.raises(HostingError):
            call("lab-order")
        assert call("lab-probe") == fault
        assert host.handle(memory, "attest", secrets.token_hex(32))["markers"] == markers
        assert call("lab-diagnose")["orders"] == [1105]
        batch = call("lab-expand")
        assert batch["orders"] == batch["pending"] == [1105, 1106, 1107]
        assert batch["ttl_ms"] == {"status": -1, "dead": -1}
        with pytest.raises(HostingError):
            call("lab-expand")
        again = call("lab-diagnose")
        assert again == dict(batch, clock_ms=again["clock_ms"])
        print(json.dumps(batch))
