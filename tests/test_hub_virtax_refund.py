"""Real controller, private Git tree and PostgreSQL, disconnected VM and guest replies."""

import base64
import hashlib
import json

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_live_workspace import archive_fixture
from test_hub_refund_lab import good

from scripts import hub_virtax_refund as refund
from scripts import hub_virtax_refund_loader as loader
from scripts.hub_virtax_workspace import run
from server.provider import ReviewRequired


@pytest.mark.parametrize("damage", [None, "dirty", "build", "log", "late"])
def test_three_clean_forks(hub, tmp_path, monkeypatch, damage):
    lab = archive_fixture(monkeypatch, factory=refund.Refund)
    lab.state["refund_trial"] = True
    monkeypatch.setattr(refund, "prepare", lambda: b"fixture")
    lab.setup(tmp_path)
    canned = good()
    counts, images = {}, {}

    def console(client, mid, action, arg):
        role = lab._archive_scope(mid, "test")[0]
        if action == "refund-seed":
            return refund.CLEAN
        if action == "refund-state":
            if (damage == "dirty" and role == "qa" and len(lab.state["refund_results"]) == 1) or (
                damage == "late" and role == "task" and counts
            ):
                return dict(refund.CLEAN, effects=1)
            return refund.CLEAN
        if action == "refund-build":
            name = "reproduction" if arg == "original" else arg
            images[mid] = name
            item = canned["digests"][name]
            image = "sha256:" + "7" * 64 if role == "qa" and damage == "build" else item["build_image"]
            return dict(image=image, tree=item["tree"])
        assert role == "qa" and mid in images
        if action == "refund-install":
            return dict(console(client, mid, "refund-build", arg), migration=True)
        assert action == "refund-exercise" and mid not in counts
        name = images[mid]
        counts[mid] = name
        result = canned[name]
        if name == "candidate2" and damage == "log":
            result = dict(result, worker_log=["processed 1105 unrelated"])
        return result

    monkeypatch.setattr(refund, "console", console)

    def stop(mid, force, wait):
        assert wait and force
        lab.t.stop(mid, force)

    lab.client.machine.stop = stop
    if damage:
        with pytest.raises(ReviewRequired, match="Unconfirmed archive step"):
            run(hub, lab, refund=True)
        assert not hub.get("")["reviews"]
        assert len(counts) == dict(dirty=1, build=0, log=3, late=1)[damage]
        return
    summary = run(hub, lab, refund=True)
    assert list(counts.values()) == ["reproduction", "candidate1", "candidate2"]
    assert len(lab.t.cuts) == 2
    assert summary["refund"]["points"]["qa"] == [summary["before_point"]] * 2
    assert summary["refund"]["statuses"] == ["passed", "failed"]
    assert summary["refund"]["failed_checks"] == ["postgres", "redis", "worker", "tests"]
    assert all(lab.client.machine.get(mid).phase == "stopped" for mid in counts)
    assert not hub.get("")["reviews"] and not hub.get(hub.path + "/deployments")["items"]


@pytest.mark.parametrize(
    "damage", [None, "prior", "offset", "duplicate", "length", "digest", "unchanged"]
)
def test_verify_whole_overlay_before_first_write(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(loader, "START", 0)
    old = bytes(4096)
    new = b"r" * 4096
    sha = hashlib.sha256(old).hexdigest()
    rows = [[i, sha, base64.b64encode(new).decode()] for i in (0, 4096)]
    if damage == "prior":
        rows[-1][1] = "0" * 64
    if damage == "offset":
        rows[-1][0] += 1
    if damage == "duplicate":
        rows[-1][0] = 0
    if damage == "length":
        rows[-1][2] = ""
    if damage == "unchanged":
        rows[-1][2] = base64.b64encode(old).decode()
    raw = json.dumps(rows).encode()
    expected = hashlib.sha256(raw).hexdigest()
    with (tmp_path / "disk").open("x+b") as target:
        target.write(old * 2)
        if damage:
            with pytest.raises(ValueError):
                loader.apply(target, raw, expected if damage != "digest" else "0" * 64)
        else:
            assert loader.apply(target, raw, expected) == expected
        target.seek(0)
        assert target.read() == (old if damage else new) * 2
