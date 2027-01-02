"""Approved first launch through the Hub ledger and Virtax's offline request encoders."""

import json
from dataclasses import replace

import pytest
import virtax
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import invoke as invoke
from test_hub_release_lab import fixture_console, setup
from test_hub_virtax_allocate import base as base
from test_hub_virtax_base_release import base as build
from test_hub_virtax_base_upload import DATA, EVENTS, TARGET, sha
from test_hub_virtax_base_upload import stage as stage

from scripts import hub_virtax_launch as launch
from scripts import hub_virtax_managed
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import operation
from server.hub.lifecycle import enable
from server.hub.managed_base import ownership
from server.hub.virtax import Virtax
from server.hub.worker import Worker

VM = "new-vm"
WRITES = EVENTS + ["postgres", "redis", "lan", "source"]


@pytest.fixture
def trial(hub, invoke, stage, tmp_path, monkeypatch):
    h, client = hub, stage.client
    original = dict(build(), scope=[h.pid, "dev", 1])
    _, approved, oid = setup(h, invoke, original)
    spec = approved.source.spec
    with h.database.connect() as db:
        stage.op = operation(db, h.pid, oid)
    assert stage.op["kind"] == "deploy" and stage.op["status"] == "queued"
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "base.json").write_text(json.dumps(original))
    stage.images, stage.calls = [], []
    stage.lost = False

    def image(template, raw, inputs, *, binding, launch):
        assert template == stage.raw and inputs == payload
        assert binding == digest(original) and launch == spec
        stage.images.append(binding)
        raw.write_bytes(DATA)
        return sha(DATA)

    monkeypatch.setattr(launch, "stage_image", image)
    monkeypatch.setattr(launch, "BOOT_BYTES", len(DATA))

    def after(event):
        if event == "free":
            client.machine.create = stage.efi
        if event == "source":
            stage.guests[VM] = dict(orders=[], value="fresh", memory="release-" + oid, sync=False)

    stage.hook = after
    stage.used = 1 << 30

    def pool():
        share = virtax.PoolHandedTo(node=stage.placement.source_worker, handed=20 << 30, used=stage.used)
        volume = virtax.PoolVolumeSeen(
            volume="lab", size=40 << 30, handed=share.handed, used=share.used, by=(share,)
        )
        return virtax.PoolAnswer(volumes=(volume,), reserve=10 << 30)

    client.cluster.pool = pool
    release = spec["release"]
    empty = dict(revision_id=release["id"], api_image=release["services"]["api"]["image"], orders=[])
    reply = fixture_console(approved, lambda _: empty)

    def console(c, mid, action, binding):
        assert c is client and mid == VM
        stage.calls.append(action)
        # The final route read follows the durable Hosting result.
        if stage.lost and action == "base-route" and stage.calls.count(action) == 2:
            raise TimeoutError
        return reply(c, mid, action, binding)

    monkeypatch.setattr(hub_virtax_managed, "console", console)

    def placement(op, mid, action):
        assert op["id"] == oid and op["kind"] == "deploy"
        assert (mid, action) in {("", "allocate"), (VM, "inspect"), (VM, "hosting")}
        return replace(stage.placement, source_id=mid)

    def restart():
        platform = Virtax(h.database, client, placement, stage.guest)
        return launch.ReleaseLauncher(
            platform,
            h.pid,
            h.owner,
            h.sid,
            oid,
            binding=digest(original),
            payload=payload,
            template=stage.raw,
            scratch=tmp_path,
        )

    stage.restart = restart
    stage.launcher = restart()
    stage.worker = Worker(h.database, "first", {"deploy": stage.launcher})
    yield stage
    # Each test gets a new SDK inventory using the same fixed wire IDs.
    with h.database.connect() as db:
        db.execute("DELETE FROM hub_resource WHERE project_id=%s AND environment_id=%s", (h.pid, h.eid))


def assert_held(h, trial, expected):
    with h.database.connect() as db:
        op = operation(db, h.pid, trial.op["id"])
        assert op["status"] == "held" and not op["receipt"]
        assert not db.execute("SELECT 1 FROM hub_resource WHERE project_id=%s", (h.pid,)).fetchone()
    assert trial.history == expected
    assert trial.worker.tick(op["id"]) is None
    assert trial.history == expected


@pytest.mark.parametrize("lost", [False, True])
def test_approved_launch_registers_one_guest_even_after_restart(hub, trial, lost):
    h, c, oid = hub, trial.client, trial.op["id"]
    trial.lost = lost
    result = trial.worker.tick(oid)
    assert trial.history == WRITES and trial.contents == DATA
    assert trial.images == [trial.launcher.binding] and len(trial.requests) == 7
    assert trial.requests[-1].start.efi.disk == TARGET
    assert c.machine.get(VM).labels == ownership(trial.op) | {
        "relay-hub": trial.placement.trial_id,
        "hub-role": "source",
    }
    replacement = trial.restart()
    worker = Worker(h.database, "replacement", {"deploy": replacement})
    if lost:
        assert result["status"] == "held" and trial.calls.count("base-route") == 2
        assert_held(h, trial, WRITES)
        # Simulate a read against a replacement process before the correct guest is observed.
        original = trial.guests[VM]["memory"]
        trial.guests[VM]["memory"] = "different"
        with pytest.raises(Problem, match="Launch guest"):
            worker.reconcile(h.pid, oid)
        assert_held(h, trial, WRITES)
        trial.guests[VM]["memory"] = original
        receipt = worker.reconcile(h.pid, oid)
    else:
        assert result["status"] == "completed"
        receipt = result["receipt"]
    allocation = receipt["allocation"]
    assert allocation["vm"] == VM and allocation["launch_id"] == receipt["operation_id"] == oid
    assert allocation["disks"] == dict(boot=TARGET, postgres="new-postgres", redis="new-redis")
    assert worker.tick(oid) is None and worker.reconcile(h.pid, oid) == receipt
    with h.database.connect() as db, db.transaction():
        op = operation(db, h.pid, oid)
        assert op["status"] == "completed" and op["receipt"] == receipt
        assert op["digest"] == trial.op["digest"] and op["intent"] == trial.op["intent"]
        assert (
            db.execute("SELECT count(*) n FROM hub_resource WHERE project_id=%s", (h.pid,)).fetchone()[
                "n"
            ]
            == 4
        )
        enable(db, grant(db, h.owner, h.pid, "owner"), "investigation", True, "private launch")
    collector = replacement.open()
    assert collector.source.machine_id == VM and collector.observe() is None
    trial.guests[VM]["memory"] = "cold"
    with pytest.raises(Problem, match="Launch guest"):
        replacement.open()
    assert set(trial.calls) == {"base-ready", "base-route", "base-inspect", "lab-diagnose"}
    assert trial.history == WRITES and len(trial.requests) == 7 and len(trial.images) == 1


@pytest.mark.parametrize("fault", ["binding", "capacity", "lost-block", "after-upload", "revoked"])
def test_incomplete_launch_never_adopts_or_replays(hub, trial, fault):
    h, oid = hub, trial.op["id"]
    after = trial.hook

    def interrupt(event):
        after(event)
        if event == "write-4" and fault == "lost-block":
            raise TimeoutError
        if event == "free" and fault == "after-upload":
            trial.used = (15 << 30) + 1  # One byte short for data, memory and margin.
        if event == "write-0" and fault == "revoked":
            with h.database.connect() as db, db.transaction():
                enable(db, grant(db, h.owner, h.pid, "owner"), "release", False, "revoked")

    trial.hook = interrupt
    if fault == "capacity":
        trial.used = (7 << 30) + 1
    if fault == "binding":
        trial.launcher.binding = digest("foreign")
    assert trial.worker.tick(oid)["status"] == "held"
    expected = {
        "binding": [],
        "capacity": [],
        "lost-block": EVENTS[: EVENTS.index("write-4") + 1],
        "after-upload": EVENTS,
        "revoked": EVENTS[: EVENTS.index("write-0") + 1],
    }[fault]
    assert_held(h, trial, expected)
    assert len(trial.images) == int(bool(expected)) and not trial.calls
    worker = Worker(h.database, "replacement", {"deploy": trial.restart()})
    if fault == "revoked":
        with pytest.raises(Problem):
            worker.reconcile(h.pid, oid)
    else:
        assert worker.reconcile(h.pid, oid) is None
    assert_held(h, trial, expected)
    assert VM not in trial.client.machine.items
    assert (TARGET in trial.client.disk.items) == bool(expected)
