"""Recovery and release boundaries with a restartable synthetic destination controller."""

import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts.hub_host import op
from scripts.hub_recovery import FORMATS, LabDestinations, writer
from server.hub_protection import ProtectionError
from server.hub_recovery import (
    CHANNELS,
    RecoveryCoordinator,
    RecoveryError,
    plan_response,
    respond,
    verify_takeover,
)

SCOPE = ("lab", "test")
RELEASE = dict(approval_id="review-v8", source="v7", target="v8", formats=FORMATS)


def issue(generation=1):
    return op((*SCOPE, generation))


def fixture():
    def sync(timeline, receiver):
        return dict(
            fsync="on",
            receiver_fsync="on",
            synchronous_commit="on",
            receiver=receiver,
            standby_names="FIRST 1 (" + receiver + ")",
            state="streaming",
            sync_state="sync",
            system_id="system-1",
            receiver_system_id="system-1",
            receiver_in_recovery=True,
            timeline=timeline,
            received_tli=timeline,
            flush_lsn="0/A",
            received_lsn="0/A",
            replay_lsn="0/A",
        )

    rows = [dict(id=i, state="ready", format=1, xid=str(i)) for i in (1, 2, 4)]
    return dict(
        before=sync(1, "original"),
        after=sync(2, "new"),
        system_id="system-1",
        timeline=1,
        confirmed=[1, 2],
        first_write=4,
        unknown=[3],
        receipts=[row | {"lsn": "0/" + str(row["id"])} for row in rows],
        recovered=rows[:-1],
        replica=rows,
        receiver="original",
        replacement="new",
        redis={"mode": "cache", "expected": ["ready"], "observed": ["ready"]},
    )


@pytest.fixture
def coordinator(tmp_path):
    backend = LabDestinations(tmp_path, SCOPE, "v7")
    state = {}
    writer(state, "v7")

    def journal(intent, event, state):
        assert intent.lease not in json.dumps(state)

    return RecoveryCoordinator(backend, state=state, guard=lambda *args: True, journal=journal)


@pytest.mark.parametrize("channel", CHANNELS)
def test_missing_fence_holds_every_destination_and_notifies(coordinator, channel):
    backend = coordinator.backend
    backend.unreachable.add(channel)
    assert coordinator.fence(issue(), "b")["status"] == "manual-review"
    assert backend.writer() is None and backend.read()["alerts"]
    assert coordinator.state["generation"] == 1
    assert not any(backend.write(1, "a", c) for c in CHANNELS)
    with pytest.raises(RecoveryError):
        coordinator.takeover(issue(), "b", "v7", fixture())


def test_complete_fence_and_replacement_sync_exclude_old_controller_after_restart(coordinator, tmp_path):
    stale = copy.deepcopy(coordinator.state)
    assert coordinator.fence(issue(), "b")["status"] == "fenced"
    coordinator.backend = LabDestinations(tmp_path, SCOPE, "v7")
    assert coordinator.takeover(issue(), "b", "v7", fixture())["generation"] == 2
    backend = coordinator.backend
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(backend.write, g, host, c) for c in CHANNELS for g, host in [(1, "a"), (2, "b")]
        ]
        assert [f.result() for f in futures] == [False, True] * len(CHANNELS)
    coordinator.state = stale
    with pytest.raises(RecoveryError, match="Stale"):
        coordinator.fence(issue(), "b")
    assert backend.writer() == (2, "b")


@pytest.mark.parametrize("kind", ["missing", "content", "sync", "timeline", "receiver", "cache"])
def test_unverified_recovery_cannot_advance(coordinator, kind):
    ev = copy.deepcopy(fixture())
    if kind == "missing":
        ev["recovered"].pop()
    if kind == "content":
        ev["recovered"][0] = ev["recovered"][0] | {"xid": "other"}
    if kind == "sync":
        ev["after"]["sync_state"] = "async"
    if kind == "timeline":
        ev["after"]["timeline"] = 1
    if kind == "receiver":
        ev["after"]["replay_lsn"] = "0/3"
    if kind == "cache":
        ev["redis"]["observed"] = []
    with pytest.raises((ProtectionError, RecoveryError)):
        verify_takeover(ev)
    coordinator.fence(issue(), "b")
    result = coordinator.takeover(issue(), "b", "v7", ev)
    assert result["status"] == "manual-review" and coordinator.backend.writer() is None


@pytest.mark.parametrize("change", [{"data": None}, {"migration": ["v1", "v2"]}, {"queue": ["", ""]}])
def test_incompatible_rollback_is_not_dispatched(coordinator, change):
    result = coordinator.recover(issue(), "rollback", "v6", FORMATS | change)
    assert result["status"] == "manual-review"
    assert not coordinator.backend.read()["operations"] and coordinator.backend.route() == "v7"


def test_release_and_recovery_share_the_write_gate(coordinator):
    backend = coordinator.backend
    coordinator.fence(issue(), "b")
    with pytest.raises(RecoveryError):
        coordinator.release(issue(), **RELEASE)
    assert backend.read()["switches"] == []


def test_approval_is_required_and_reused_response_does_not_switch_again(coordinator):
    coordinator.guard = lambda _, action, target, approval: approval == "review-v8"
    with pytest.raises(RecoveryError):
        coordinator.release(issue(), **(RELEASE | {"approval_id": "other"}))
    backend = coordinator.backend
    backend.lose_reply = True
    request = issue()
    receipt = coordinator.release(request, **RELEASE)
    assert receipt["route"] == "v8" and receipt == coordinator.release(request, **RELEASE)
    with pytest.raises(RecoveryError, match="Approval already"):
        coordinator.release(issue(), **RELEASE)
    assert backend.read()["switches"] == [["v7", "v8"]]


def test_process_death_after_switch_reconciles_existing_route(coordinator):
    backend = coordinator.backend
    real = backend.switch

    def interrupt(*args):
        real(*args)
        raise InterruptedError

    backend.switch = interrupt
    request = issue()
    with pytest.raises(InterruptedError):
        coordinator.release(request, **RELEASE)
    with pytest.raises(RecoveryError, match="reconciliation"):
        coordinator.recover(issue(), "restart", "v7", FORMATS)
    coordinator.state = json.loads(json.dumps(coordinator.state))
    assert coordinator.release(request, **RELEASE)["route"] == "v8"
    assert backend.read()["switches"] == [["v7", "v8"]]


def test_failed_release_returns_to_healthy_fallback_only(coordinator):
    backend = coordinator.backend
    backend.failed.add("v8")
    assert coordinator.release(issue(), **RELEASE)["status"] == "retained"
    assert backend.route() == "v7"
    backend.unhealthy.add("v7")
    assert (
        coordinator.release(issue(), **(RELEASE | {"approval_id": "second"}))["status"]
        == "manual-review"
    )
    assert backend.writer() is None


def test_p0_dispatch_does_not_wait_for_capture_or_investigation():
    started, finish = threading.Event(), threading.Event()

    def capture():
        started.set()
        finish.wait(2)

    def recover():
        assert started.wait(1) and not finish.is_set()
        return "dispatched"

    def busy():
        raise TimeoutError

    try:
        result = respond("P0", capture=capture, recover=recover, enqueue=busy)
        assert result == {
            "capture": "pending",
            "recovery": "dispatched",
            "investigation": "manual-review",
        }
    finally:
        finish.set()


def test_p1_recovery_first_and_local_events_capture_only():
    calls = []

    def actions(severity):
        return respond(
            severity,
            capture=lambda: calls.append("capture"),
            recover=lambda: calls.append("recover"),
            enqueue=lambda: calls.append("investigate"),
        )

    actions("P1")
    assert calls == ["recover", "capture", "investigate"]
    calls.clear()
    assert actions("P2")["recovery"] == "manual-review"
    assert calls == ["capture"] and plan_response("other") == [["manual-review"]]
