"""Offline repeated incident samples with the real adapter, journal and retention guard."""

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import hub_virtax_rolling as rolling
from server.provider import ReviewRequired
from tests.test_hub_virtax import Lab, intent


class Trial(Lab):
    trial, source_id, docker = "lab", "src", True
    layout = {"subjects": ["observer", "host-one", "other"]}
    intent = staticmethod(intent)
    __call__ = Lab.guard

    def verify(self):
        pass

    def inventory(self):
        return {
            k: sorted(getattr(self.client, k).items) for k in ("point", "disk", "machine", "network")
        }

    def capture(self, source, labels):
        # Lab has a fixed allocation ID. Give each new Point and disk its own identity.
        assert len(self.client.point.items) <= 2
        key = labels["hub-op"]
        point = super().capture(source, labels)
        point.id = key
        point.made = datetime.now(timezone.utc) - timedelta(minutes=4 - len(self.client.point.items))
        self.client.point.items[key] = self.client.point.items.pop("point")
        for d in point.disks:
            disk = self.client.disk.items.pop(d.disk)
            disk.id = d.disk = key + d.name
            self.client.disk.items[d.disk] = disk
        self.created.append(key)
        return point

    def remove_point(self, key):
        assert key not in self.created[:2]
        self.removed.append(key)
        return super().remove_point(key)


@pytest.fixture
def lab(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    t = Trial()
    t.created, t.removed = [], []
    t.client.port.list = lambda: []
    listing = t.client.point.list
    t.client.point.list = lambda labels=None: listing(labels or {})
    t.host = {"used": 1, "limit": 20 << 30}
    monkeypatch.setattr(rolling, "pool", lambda _: {"used": 1, "hosts": {"worker-0": t.host}})
    monkeypatch.setattr(rolling, "web", lambda _: {"orders": rolling.INCIDENT})
    clock = SimpleNamespace(ns=0, time=time.time, time_ns=time.time_ns, monotonic_ns=lambda: clock.ns)
    monkeypatch.setattr(rolling, "time", clock)
    monkeypatch.setattr(
        rolling, "wait_until", lambda start, ms: setattr(clock, "ns", start + ms * 10**6)
    )

    def observe(t, start, rows, path, count, rate, expected):
        assert (count, rate, expected) == (300, 5, rolling.INCIDENT)
        rows.extend(
            dict(id=f"r{i}", attempt=1, route=rolling.ROUTE, sent_ms=200 * i, reply_ms=200 * i + 1)
            for i in range(count)
        )

    monkeypatch.setattr(rolling, "observe", observe)
    saved = {}
    for path in (Path("exercise"), Path("incident-measurement/journal")):
        with rolling.locked(path) as (state, commit):
            a = rolling.HubVirtax(t.client, state=state, journal=commit, guard=t, guest=None)
            rolling.sample_point(t, a, 0, {"slot": 0})
        ledger = path / "ledger.json"
        saved[ledger] = ledger.read_bytes()
    yield t
    assert all(path.read_bytes() == original for path, original in saved.items())


def test_two_runs_retire_each_point_and_preserve_original_inventory(lab, monkeypatch):
    before = lab.inventory()
    monkeypatch.setattr(rolling.os, "umask", lambda mask: None)
    monkeypatch.setattr(rolling, "Trial", lambda *args: lab)
    provider = SimpleNamespace(client=lab.client, close=lambda: None)
    monkeypatch.setattr(rolling, "begin", lambda: (provider, {"deadline": time.time() + 600}))
    monkeypatch.setattr(sys, "argv", ["rolling", "--retained-incident"])
    for _ in range(2):
        rolling.main()
        assert lab.inventory() == before
    assert len(lab.removed) == 12 and lab.removed == lab.created[2:]
    roots = list(Path.cwd().glob("retained-incident-*"))
    assert len(roots) == 2
    for root in roots:
        assert (root / "verified.json").exists()
        result = json.loads((root / "rolling.json").read_text())
        assert result["metrics"]["valid"] == 6 and result["Q02"] == "unverified"
        assert all(s["retired_ms"] == s["ready_ms"] for s in result["snapshots"])
        ledger = json.loads((root / "journal/ledger.json").read_text())
        assert all(p["status"] == "released" for p in ledger["state"]["points"].values())


@pytest.mark.parametrize("failure", ["expiry", "short", "disk", "orders", "reservation", "locked"])
def test_no_capture_without_both_originals_and_live_source(lab, failure, monkeypatch):
    first = lab.client.point.get(lab.created[0])
    if failure == "expiry":
        first.made -= timedelta(days=7)
    elif failure == "short":
        first.made = datetime.now(timezone.utc) - timedelta(days=7) + timedelta(seconds=300)
    elif failure == "disk":
        lab.client.disk.get(first.disks[0].disk).lost = True
    elif failure == "orders":
        monkeypatch.setattr(rolling, "web", lambda _: {"orders": rolling.HEALTHY})
    elif failure == "reservation":
        lab.placement = None
    else:
        with rolling.locked(Path("exercise")), pytest.raises(BlockingIOError):
            rolling.retained_incident(lab)
        return
    with pytest.raises((ReviewRequired, RuntimeError)):
        rolling.retained_incident(lab)
    assert not lab.removed and len(lab.created) == 2


def test_postcheck_revalidates_original_disks_even_with_identical_ids(lab):
    def retire(key):
        result = lab.remove_point(key)
        if len(lab.removed) == 6:
            cut = lab.client.point.get(lab.created[1])
            lab.client.disk.get(cut.disks[-1].disk).doubtful = True
        return result

    before = lab.inventory()
    lab.client.point.remove = retire
    with pytest.raises(RuntimeError, match="guard"):
        rolling.retained_incident(lab)
    assert before == lab.inventory() and len(lab.removed) == 6
    assert not list(Path.cwd().glob("retained-incident-*/verified.json"))


@pytest.mark.parametrize("failure", ["capture", "retire", "alias", "drift"])
def test_ambiguous_mutations_abort_without_retry_or_blind_cleanup(lab, failure):
    def capture(*args, **kwargs):
        p = lab.capture(*args, **kwargs)
        if failure == "capture":
            raise TimeoutError
        if failure == "alias":
            p.disks[0].disk = lab.client.point.get(lab.created[0]).disks[0].disk
        return p

    def retire(key):
        result = lab.remove_point(key)
        if failure == "retire":
            raise TimeoutError
        lab.client.network.add(id="other")
        return result

    lab.client.machine.capture = capture
    lab.client.point.remove = retire
    with pytest.raises((RuntimeError, TimeoutError, ReviewRequired)):
        rolling.retained_incident(lab)
    assert len(lab.created) == 3
    assert lab.removed == ([] if failure in ("alias", "capture") else lab.created[2:])
    (root,) = Path.cwd().glob("retained-incident-*")
    assert not (root / "verified.json").exists()
    slots = json.loads((root / "rolling-slots.json").read_text())
    assert all(s["reason"] == "aborted" for s in slots[1:])
    assert (root / "journal/ledger.json").exists()


@pytest.mark.parametrize("peer_ok", [True, False])
def test_peer_diagnostic_respects_capacity_and_rejects_mismatches(lab, monkeypatch, peer_ok):
    lab.host["used"] = rolling.MAX_USED + 1
    cmd = SimpleNamespace(send=lambda chunk: None)
    monkeypatch.setattr(rolling, "_peer", lambda *a: (cmd, None, {"offset_ns": 0}))
    monkeypatch.setattr(
        rolling,
        "_record_peer",
        lambda cmd, stream, meta, *a: meta.update(complete=True, mismatches=int(not peer_ok)),
    )
    if peer_ok:
        runs = rolling.retained_incident(lab, peer_http=True)
        assert runs["rolling"]["Q02"] == "excluded"
        assert [s["reason"] for s in runs["rolling"]["snapshots"]] == ["capacity"] * 6
    else:
        with pytest.raises(ReviewRequired, match="peer evidence"):
            rolling.retained_incident(lab, peer_http=True)
    assert len(lab.created) == 2 and not lab.removed
