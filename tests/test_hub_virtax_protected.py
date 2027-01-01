from types import SimpleNamespace

import pytest

from scripts import hub_virtax_protected as mod
from server.provider import ReviewRequired


def state(through="0/10", policy=True, sync=True):
    return {"through": through, "policy": policy, "sync": sync}


def setup(monkeypatch, replications, protected=None, advanced=None, lost_after=None):
    lab = SimpleNamespace(client=object(), source_id="source-1")
    events, clock, pending = [], [0.0], list(replications)

    def console(client, source_id, action, body):
        assert client is lab.client
        assert (source_id, body) == (lab.source_id, "")
        events.append(action)
        if len(events) > 200:
            raise RuntimeError("unbounded polling")
        if action == "replication":
            return pending.pop(0) if len(pending) > 1 else pending[0]
        if action == "protect":
            return state() if protected is None else protected
        assert action == "advance"
        return {"ok": True} if advanced is None else advanced

    def alive():
        if lost_after is not None and events.count("replication") >= lost_after:
            raise ReviewRequired("stream lost")
        events.append("alive")
        if len(events) > 200:
            raise RuntimeError("unbounded polling")
        return True

    def tick(seconds=1):
        clock[0] += max(seconds, 1)
        return clock[0]

    monkeypatch.setattr(mod, "console", console)
    monkeypatch.setattr(mod, "time", SimpleNamespace(sleep=tick, monotonic=tick))
    return lab, alive, events


def actions(events):
    return [event for event in events if event != "alive"]


def test_async_pre_protect_and_wal_boundary(monkeypatch):
    before, after = state("0/FFFFFFFE"), state("1/1")
    pre = [state("", False, False), state("0/F", False, False)]
    lab, alive, events = setup(monkeypatch, pre + [after], protected=before)
    assert mod.protect(lab, alive) == {"before": before, "after": after}
    assert actions(events) == ["replication", "replication", "protect", "advance", "replication"]
    for write in ("protect", "advance"):
        assert events[events.index(write) - 1] == "alive"
    first = events.index("replication")
    second = events.index("replication", first + 1)
    assert "alive" in events[first + 1 : second]


@pytest.mark.parametrize("value", ["", "bad", "1", "0/G", "0/1/2", "100000000/0", "0/100000000", False])
def test_bad_lsn(value):
    with pytest.raises(ReviewRequired):
        mod.lsn(value)


@pytest.mark.parametrize("stage", ["protect", "final"])
def test_bad_lsn_in_acknowledgement(monkeypatch, stage):
    protected = state("bad") if stage == "protect" else state()
    final = state("bad" if stage == "final" else "0/20")
    lab, alive, _ = setup(monkeypatch, [state("0/B", False, False), final], protected=protected)
    with pytest.raises(ReviewRequired):
        mod.protect(lab, alive)


@pytest.mark.parametrize("through", ["0/10", "0/F"])
def test_stale_acknowledgement(monkeypatch, through):
    lab, alive, events = setup(monkeypatch, [state("0/B", False, False), state(through)])
    with pytest.raises(ReviewRequired):
        mod.protect(lab, alive)
    assert events.count("protect") == events.count("advance") == 1


@pytest.mark.parametrize("stage", ["protect", "final"])
@pytest.mark.parametrize("field", ["policy", "sync"])
def test_bad_policy_or_sync(monkeypatch, stage, field):
    protected, final = state(), state("0/20")
    (protected if stage == "protect" else final)[field] = False
    lab, alive, _ = setup(monkeypatch, [state("0/B", False, False), final], protected=protected)
    with pytest.raises(ReviewRequired):
        mod.protect(lab, alive)


def test_advance_failure(monkeypatch):
    lab, alive, _ = setup(
        monkeypatch, [state("0/B", False, False), state("0/20")], advanced={"ok": False}
    )
    with pytest.raises(ReviewRequired):
        mod.protect(lab, alive)


def test_stream_lost_while_waiting(monkeypatch):
    lab, alive, events = setup(monkeypatch, [state("", False, False)], lost_after=1)
    with pytest.raises(ReviewRequired, match="stream lost"):
        mod.protect(lab, alive)
    assert actions(events) == ["replication"]


def test_preexisting_policy_is_never_overwritten(monkeypatch):
    lab, alive, events = setup(monkeypatch, [state()])
    with pytest.raises(ReviewRequired, match="Existing protection"):
        mod.protect(lab, alive)
    assert actions(events) == ["replication"]


def test_stream_unavailable(monkeypatch):
    lab, alive, events = setup(monkeypatch, [state("", False, False)])
    with pytest.raises(ReviewRequired, match="flush position"):
        mod.protect(lab, alive)
    assert set(actions(events)) == {"replication"}
