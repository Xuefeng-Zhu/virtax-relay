"""Opt-in journal -> AMD64 images -> private Docker -> seed -> offline Point drill."""

import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path

import virtax
from test_hub_base_inputs import init
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_managed_base import bind_offline
from test_hub_project_build import configure, lose_reply
from test_hub_workspace_points import Inventory

from scripts import hub_virtax_guest as probe
from scripts import hub_virtax_managed as managed
from scripts.hub_build import PINS
from scripts.hub_orders import PROJECT, source_repo
from scripts.hub_virtax_base_guest import BaseHost, images
from server.hub import sources
from server.hub.git_source import LocalSource
from server.hub.worker import Worker
from server.hub_build import REPOSITORIES, digest
from server.hub_build_local import Builder, OfflineCompiler


def test_private_efi_stack(hub, tmp_path, monkeypatch):
    assets = Path(os.environ["RELAY_HUB_EFI_ASSETS"]).resolve(strict=True)
    compiler = Builder(tmp_path / "compiler", platform="linux/amd64")
    worker = json.loads((PROJECT / "worker/v17.json").read_text())["amd64"]["manifest"]
    web, cron = configure(hub, "northwind/worker@" + worker, PINS["api"], PINS["web"])
    roots = {}
    for name, (rid, repo) in REPOSITORIES.items():
        assert source_repo(name, tmp_path) == PINS[name]
        roots[hub.pid, rid, repo] = tmp_path / name
        (tmp_path / name).chmod(0o700)
    registry = sources.Registry(hub.database)

    def read(op, sid):
        source = registry(op, service_id=sid)["source"]
        sha = op["intent"]["base_inputs"][sid]["sha"]
        return LocalSource(roots, lambda *_: sha)(op, source)

    def tip(op, sid):
        return PINS["web" if sid == web else "api"]

    lab = Inventory()
    lab.source.shape.devices[:] = [
        dev for dev in lab.source.shape.devices if isinstance(dev, virtax.BlockDevice)
    ] + [virtax.NetDevice(name="lan", network="offline", egress=False)]
    lab.placement = replace(lab.placement, nics=frozenset({"lan"}))
    original = lab.placement_for

    def placement(op, machine, action):
        if action == "allocate":
            return replace(lab.placement, source_id="")
        return original(op, machine, action)

    monkeypatch.setattr(lab, "placement_for", placement)
    paths = {name: tmp_path / name for name in probe.ROOTS}
    for name, folder in paths.items():
        folder.mkdir(mode=0o700)
        if name != "boot":
            (folder / "data").mkdir()
    monkeypatch.setattr(probe, "ROOTS", paths)
    calls, running, failures = [], [], []
    memory = secrets.token_bytes(32)

    class Serial:
        def __init__(self, machine):
            assert machine == lab.source.id
            self.closed = False

        def send(self, chunk):
            request = json.loads(chunk.bytes.strip()[len(probe.PREFIX) :])
            action = request["action"]
            calls.append(action)
            result = running[0].handle(memory, action, request["arg"])
            if action == "base-seed":
                raise TimeoutError("lost after confirmed shipment")
            self.reply = (
                probe.PREFIX + json.dumps(dict(nonce=request["nonce"], data=result)).encode() + b"\n"
            )
            assert len(self.reply) < 8192

        def close(self):
            self.closed = True

        def __iter__(self):
            assert not self.closed
            yield virtax.Chunk(bytes=self.reply[:37])
            yield virtax.Chunk(bytes=self.reply[37:])

    monkeypatch.setattr(lab.client.machine, "console", lambda mid: closing(Serial(mid)), raising=False)
    with ExitStack() as cleanup:

        def provision(self, op, reserved, payload, guard, *, binding):
            assert not running and reserved.source_id == ""
            guard()
            spec = json.loads((payload / "base.json").read_text())
            assert digest(spec) == binding
            records = images(payload, spec, install=True, cleanup=cleanup)
            live = BaseHost(paths["boot"], spec, records)
            cleanup.callback(live.close)
            live.ensure(live.release)
            running.append(live)
            return bind_offline(lab, op)

        monkeypatch.setattr(managed.Provider, "_provision", provision)

        def fresh(compiler):
            drivers = managed.workspace_drivers(
                hub.database,
                lab.client,
                placement,
                compiler,
                read,
                tip,
                None,
                assets=assets,
                template=tmp_path / "no-physical-vm-in-this-test",
                scratch=tmp_path,
            )
            return Worker(hub.database, "build", drivers), drivers["base_init"]

        controller, publisher = fresh(compiler)
        oid = init(hub, PINS["api"])
        lose_reply(publisher)
        original_apply = publisher.apply

        def observe(*args):
            try:
                return original_apply(*args)
            except Exception as exc:
                failures.append(exc)
                raise

        publisher.apply = observe
        pool = cleanup.enter_context(ThreadPoolExecutor(max_workers=1))
        result = pool.submit(controller.tick, oid).result()
        if failures and not (isinstance(failures[0], TimeoutError) and len(lab.cuts) == 1):
            raise failures[0]
        assert result["status"] == "held" and len(lab.cuts) == 1
        replacement, _ = fresh(OfflineCompiler(compiler.root, platform="linux/amd64"))
        receipt = pool.submit(replacement.reconcile, hub.pid, oid).result()
        assert receipt["source_commits"] == {hub.sid: PINS["api"], web: PINS["web"], cron: PINS["api"]}
        assert receipt["point_id"] in lab.cuts and len(lab.cuts) == 1
        assert calls.count("prepare-base") == calls.count("base-seed") == len(running) == 1
        live = running[0]
        assert live.tls()["orders"] == [[1121, "shipped"]]
        assert live.cache("HGET", "status", "1121") == "shipped"
        assert live.cache("LLEN", "dead") == "0"
        print(
            json.dumps(
                dict(
                    transport="local Docker",
                    inventory="offline",
                    calls=calls,
                    orders=live.tls()["orders"],
                    points=len(lab.cuts),
                )
            )
        )
