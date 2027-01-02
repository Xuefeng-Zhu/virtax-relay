"""Live Docker services and Hub ledger. The SDK inventory and copy are offline."""

import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import invoke as invoke
from test_hub_release_lab import setup, start, tools

from scripts import hub_virtax_guest as probe
from scripts import hub_virtax_managed
from scripts.hub_host_docker import wait
from scripts.hub_virtax_base_guest import BaseHost, images
from server.hub.monitor import _seconds
from server.hub.orchestrator import Controller
from server.hub_build import digest
from server.hub_host import HostingError


def test_clean_launch_to_incident(tmp_path, monkeypatch, hub, invoke):
    root = Path(os.environ["RELAY_HUB_VERIFIED_PAYLOAD"]).resolve(strict=True)
    source = json.loads((root / "base.json").read_bytes())
    assert digest(source) == os.environ["RELAY_HUB_PAYLOAD_BINDING"]
    paths = {name: tmp_path / name for name in probe.ROOTS}
    for name, folder in paths.items():
        folder.mkdir(mode=0o700)
        if name != "boot":
            (folder / "data").mkdir()
    monkeypatch.setattr(probe, "ROOTS", paths)
    lab, release, oid = setup(hub, invoke, source)
    spec = release.source.spec
    approved = spec["release"]
    with ExitStack() as cleanup:
        records = images(root, spec, install=True, cleanup=cleanup)
        host = BaseHost(paths["boot"], spec, records)
        cleanup.callback(host.close)
        host.ensure(approved)
        assert host.observe()["tls"]
        markers = {n: secrets.token_hex(32) for n in paths}
        probe.prepare_base(markers, query=host._sql, cache=host.cache)
        memory = secrets.token_bytes(32)
        port = Lock()

        def console(client, mid, action, binding):
            assert client is lab.client and binding == digest(spec)
            if mid == lab.source.id:
                with port:
                    reply = host.handle(memory, action, binding)
                if action == "lab-diagnose":
                    lab.guests[mid]["observation"] = reply
                return reply
            assert action == "lab-diagnose" and mid in lab.workers
            return lab.guests[mid]["observation"]

        monkeypatch.setattr(hub_virtax_managed, "console", console)
        start(hub, release, oid)

        def call(action):
            with port:
                receipt = host.handle(memory, action, digest(spec))
            assert receipt["binding"] == digest(spec)
            return receipt["result"]

        assert call("lab-probe")["postgres"] is None
        assert release.observe() is None
        pool = cleanup.enter_context(ThreadPoolExecutor(max_workers=1))
        stop = Event()
        cleanup.callback(stop.set)
        watcher = pool.submit(release.watch, stop, timeout=90)
        fault = call("lab-order")
        assert fault["order_id"] == 1105 and fault["mismatch"] and fault["ready"]
        assert fault["postgres"] == "incompatible" and fault["redis"] == "pending" and fault["dead"] == 1
        assert (
            fault["api_image"] == approved["services"]["api"]["image"]
            and fault["revision_id"] == approved["id"]
        )
        with pytest.raises(HostingError):
            call("lab-order")
        assert call("lab-probe") == fault
        assert host.handle(memory, "attest", secrets.token_hex(32))["markers"] == markers

        def first():
            with hub.database.connect() as db:
                return db.execute(
                    "SELECT id FROM hub_incident WHERE project_id=%s", (hub.pid,)
                ).fetchone()

        iid = wait(first)["id"]
        path = hub.path + "/incidents/" + iid
        assert hub.get(path)["severity"] == "P2"
        batch = call("lab-expand")
        assert batch["orders"] == batch["pending"] == [1105, 1106, 1107]
        assert batch["ttl_ms"] == {"status": -1, "dead": -1}
        with pytest.raises(HostingError):
            call("lab-expand")
        again = call("lab-diagnose")
        assert again == dict(batch, clock_ms=again["clock_ms"])
        assert watcher.result(timeout=30) == iid and hub.get(path)["severity"] == "P1"
        result = automatic(hub, lab, release, iid)
        assert hub.get(path)["status"] == "investigating"
        assert len(lab.cuts) == len(lab.requests) == 1
        tools(hub, iid, result)
        print(
            json.dumps(
                dict(
                    orders=batch,
                    launch=oid,
                    incident=iid,
                    point=result["receipt"]["point_id"],
                    digest=result["receipt"]["diagnostics"]["evidence_digest"],
                    inventory="offline",
                )
            )
        )


def automatic(h, lab, release, iid):
    """Only placement, pressure and VM responses are controlled by this test."""
    p = lab.placement
    node = dict(
        id=p.target_worker,
        host=p.target_host,
        healthy=True,
        pool="development",
        isolated=True,
        production=False,
        free=1,
        valid_until=p.valid_until,
        tasks=[],
    )

    def health(pid):
        assert pid == h.pid
        with h.database.connect() as db:
            return dict(
                environment_id=h.eid,
                generation=1,
                observed_at=_seconds(db),
                segment_available=True,
                available_bytes=12 << 30,
                reserve_bytes=1 << 30,
                capture_bound_bytes=4 << 30,
            )

    telemetry = SimpleNamespace(signals=lambda _: [], nodes=lambda _: [node], overloaded=lambda _: False)
    controller = Controller(
        h.database,
        h.owner,
        h.pid,
        release.drivers(),
        worker_id="orders",
        telemetry=telemetry,
        health_reader=health,
    )
    try:
        for _ in range(6):
            controller.tick()
            assert controller.wait_idle(timeout=75) and not controller.errors, list(controller.errors)
            with h.database.connect() as db:
                job = db.execute(
                    """SELECT status,receipt FROM hub_operation WHERE project_id=%s
                                   AND kind='investigate' AND intent->>'incident_id'=%s""",
                    (h.pid, iid),
                ).fetchone()
                if job:
                    assert job["status"] == "completed", job["status"]
                    return job
        pytest.fail("Controller did not finish the isolated investigation")
    finally:
        controller.close()
