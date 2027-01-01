"""Two SDK-encoded in-memory restores. No actual VM is started."""

import copy
import secrets
import time
from types import SimpleNamespace as Obj

import pytest
from test_hub_virtax import Lab, intent

from scripts.hub_virtax import locked
from scripts.hub_virtax_pair import PAIR, OriginalCut, authorized, compare_copies, pair_journal
from server.provider import ReviewRequired


def pair():
    lab = Lab()
    lab.prepare()
    state = copy.deepcopy(lab.api.state)
    state["pair_challenge"] = secrets.token_hex(32)
    lab.guests["src"]["memory"] = "restarted"

    def guest(machine, action, value):
        if machine == "src":
            assert action == "replication"
            return {"sync": True}
        return lab.guest(machine, action, value)

    api = OriginalCut(lab.client, state=state, guard=lab.guard, journal=lab.journal, guest=guest)
    rows = [api.fork(intent(k), "point", lab.expires) for k in ("a", "b")]
    return lab, api, rows


def test_original_cut_is_independent_of_live_memory():
    lab, api, rows = pair()
    result = compare_copies(api, rows, api.state["pair_challenge"])
    assert (
        result["matches"] == 2 and result["cache"] == "pending" and result["restored_orders"] == [1105]
    )
    for k in ("a", "b"):
        api.release(intent(k))
    assert set(lab.client.machine.items) == {"src"} and set(lab.client.point.items) == {"point"}
    assert not lab.api.state["environments"] and lab.guests["src"]["sync"]


@pytest.mark.parametrize("change", ["stale", "duplicate", "memory", "constant", "remaining-sync"])
def test_pair_rejects_mismatch(change):
    lab, api, rows = pair()
    if change == "stale":
        rows[1]["evidence"]["cache"] = "missing"
    if change == "duplicate":
        rows[1]["networks"] = rows[0]["networks"]
    if change == "memory":
        lab.guests[rows[1]["machine_id"]]["memory"] = "rebooted"
    if change == "remaining-sync":
        lab.guests[rows[0]["machine_id"]]["sync"] = True
    if change == "constant":
        api.guest = lambda *_: dict(rows[0]["evidence"], sync=False)
    with pytest.raises(ReviewRequired):
        compare_copies(api, rows, api.state["pair_challenge"])


def test_four_live_guests_block_a_fifth_even_with_matching_labels(monkeypatch):
    lab = Lab()
    monkeypatch.setattr("scripts.hub_virtax_pair.read", lambda role: "peer")
    lab.client.machine.list = lambda: [
        Obj(id=x, labels={"role": x}, phase="running") for x in ("a", "b")
    ]
    lab.client.port.list = lambda: []

    class Guard:
        client = lab.client
        source_id = "src"

        def __call__(self, *args):
            return lab.placement

    g = Guard()
    state = dict(
        environments={
            k: dict(resources=dict(machine=dict(labels={"role": k}, id=k))) for k in ("a", "b")
        }
    )
    assert authorized(g, state, intent(), "release").slots == 2
    with pytest.raises(ReviewRequired, match="Guest limit"):
        authorized(g, state, intent(), "create-machine")
    del state["environments"]["b"]
    with pytest.raises(ReviewRequired, match="Unrelated"):
        authorized(g, state, intent(), "fork")


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab, api, rows = pair()
    verified = compare_copies(api, rows, api.state["pair_challenge"])
    for role in ("b", "a"):
        api.release(intent(role))
    t = Obj(
        generation=1,
        layout=dict(deadline=lab.expires + 900, subjects=["ctl", "host-one", "host-two"]),
        inventory=lambda: {"machine": ["src"]},
    )
    state = api.state
    state.update(
        origin="point", verified=verified, inventory=t.inventory(), target=["worker-1", "host-two"]
    )
    with locked(PAIR) as (_, commit):
        commit(intent(), "released", state)
    monkeypatch.setattr(time, "time", lambda: lab.expires + 1)
    return t, lab.api.state, state


def test_find_only_interrupted_pair_and_preserve_original_receipt(history, monkeypatch):
    t, source, prior = history
    original = (PAIR / "ledger.json").read_bytes()
    directory = pair_journal(t, source, False)
    assert directory == PAIR / str(t.layout["deadline"])
    state = copy.deepcopy(prior)
    state["deadline"] = t.layout["deadline"]
    for row in state["environments"].values():
        row.update(expires_at=state["deadline"], status="active")
    with locked(directory) as (_, commit):
        commit(intent(), "fork-verified", state)
    t.inventory = lambda: {"machine": ["src", "a", "b"]}
    assert pair_journal(t, source, True) == directory
    with pytest.raises((RuntimeError, ReviewRequired)):
        pair_journal(t, source, False)
    monkeypatch.setattr(time, "time", lambda: state["deadline"] + 1)
    t.layout["deadline"] += 900
    assert pair_journal(t, source, True) == directory
    t.inventory = lambda: prior["inventory"]
    with pytest.raises(RuntimeError):
        pair_journal(t, source, False)
    with locked(directory) as (state, commit):
        for row in state["environments"].values():
            row["status"] = "released"
        commit(intent(), "inventory-restored", state)
    with pytest.raises(RuntimeError):
        pair_journal(t, source, True)
    assert pair_journal(t, source, False) == PAIR / str(t.layout["deadline"])
    assert original == (PAIR / "ledger.json").read_bytes()


@pytest.mark.parametrize("change", ["origin", "binding", "host", "deadline", "duplicate"])
def test_cleanup_refuses_unbound_or_ambiguous_pair(history, change):
    t, source, prior = history
    if change == "origin":
        prior["origin"] = "other"
    if change == "binding":
        prior["binding"] = ["other"]
    if change == "host":
        prior["target"][1] = "other"
    if change == "deadline":
        prior["environments"]["b"]["expires_at"] += 1
    if change == "duplicate":
        with locked(PAIR / str(prior["environments"]["b"]["expires_at"])) as (_, commit):
            commit(intent(), "releasing", prior)
    with locked(PAIR) as (_, commit):
        commit(intent(), "releasing", prior)
    with pytest.raises((RuntimeError, ReviewRequired)):
        pair_journal(t, source, True)
