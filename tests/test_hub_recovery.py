"""Recovery and release boundaries with a restartable synthetic destination controller."""

import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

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


@pytest.mark.parametrize("outage", ["halt", "capacity", "writer"])
def test_unavailable_fence_stays_held_even_when_alert_transport_also_fails(coordinator, outage):
    backend, saved = coordinator.backend, []
    coordinator.journal = lambda _, event, state: saved.append(copy.deepcopy(state))
    setattr(backend, outage, Mock(side_effect=TimeoutError))
    backend.notify = Mock(side_effect=ConnectionError)
    request = issue()
    receipt = coordinator.fence(request, "b")
    assert receipt["status"] == "manual-review"
    backend.notify.assert_called_once_with(receipt["reason"])
    restarted = saved[-1]
    assert restarted["phase"] == "held" and restarted["alert"] == receipt["reason"]
    assert restarted["operations"][request.operation_id]["alert_pending"]
    coordinator.state = restarted
    assert coordinator.fence(request, "b") == receipt
    with pytest.raises(RecoveryError):
        coordinator.takeover(issue(), "b", "v7", fixture())
    assert backend.notify.call_count == 1 and backend.read()["generation"] == 1


def test_receipts_cannot_hide_a_writer_still_serving_after_halt(coordinator):
    backend = coordinator.backend
    backend.halt = Mock()
    backend.block = Mock()
    backend.witness = lambda c: dict(channel=c, old_host="a", target="b", generation=1, blocked=True)
    request = issue()
    assert coordinator.fence(request, "b")["status"] == "manual-review"
    assert backend.writer() == (1, "a") and backend.read()["alerts"]
    assert coordinator.state["phase"] == "held"
    assert coordinator.state["operations"][request.operation_id]["halt_unconfirmed"]


def test_lease_lost_during_halt_cannot_dispatch_an_alert_or_repeat_halt(coordinator):
    backend = coordinator.backend

    def expire(_):
        coordinator.guard = lambda *_: False
        raise TimeoutError

    backend.halt, backend.notify = Mock(side_effect=expire), Mock()
    with pytest.raises(RecoveryError, match="authorization"):
        coordinator.fence(issue(), "b")
    backend.halt.assert_called_once()
    backend.notify.assert_not_called()


@pytest.mark.parametrize("fault", ["capacity", "witness", "prior", "unexpected", "invalid"])
def test_takeover_rechecks_isolation_after_business_checks(coordinator, fault):
    backend = coordinator.backend
    coordinator.fence(issue(), "b")
    backend.activate = Mock()
    original = backend.witness

    def check(_):
        if fault == "capacity":
            backend.capacity = lambda _: False
        elif fault == "witness":
            backend.unreachable.add("queue")
        elif fault == "invalid":
            backend.witness = lambda c: original(c) | {"blocked": 1, "generation": True}
        else:
            backend.writer = lambda: (1, "a") if fault == "prior" else (2, "b")
        return True

    backend.healthy = check
    receipt = coordinator.takeover(issue(), "b", "v7", fixture())
    assert receipt["status"] == "manual-review" and coordinator.state["generation"] == 1
    assert backend.read()["alerts"]
    backend.activate.assert_not_called()


@pytest.mark.parametrize(
    "fault", ["lost_reply", "read_unavailable", "wrong", "still_stopped", "refused"]
)
def test_activation_reconciles_only_a_confirmed_successor(coordinator, fault):
    backend = coordinator.backend
    coordinator.fence(issue(), "b")
    activate = backend.activate
    backend.halt = Mock(side_effect=AssertionError("ambiguous activation must not halt a new writer"))

    def lose_reply(*args):
        if fault == "refused":
            raise RecoveryError("Reservation changed at destination")
        if fault == "lost_reply":
            activate(*args)
        if fault == "read_unavailable":
            backend.writer = Mock(side_effect=TimeoutError)
        if fault == "wrong":
            backend.writer = lambda: (2, "other")
        raise TimeoutError

    backend.activate = Mock(side_effect=lose_reply)
    receipt = coordinator.takeover(issue(), "b", "v7", fixture())
    backend.activate.assert_called_once()
    if fault == "lost_reply":
        assert receipt["status"] == "active" and coordinator.state["generation"] == 2
    else:
        assert receipt["status"] == "manual-review" and coordinator.state["generation"] == 1
        assert backend.read()["alerts"] and coordinator.state["phase"] == "held"


@pytest.mark.parametrize("applied", [True, False])
def test_crash_during_activation_reconciles_without_second_dispatch(coordinator, applied):
    backend, saved = coordinator.backend, []
    coordinator.journal = lambda _, event, state: saved.append(copy.deepcopy(state))
    coordinator.fence(issue(), "b")
    request, activate = issue(), backend.activate

    def crash(*args):
        if applied:
            activate(*args)
        raise SystemExit

    backend.activate = Mock(side_effect=crash)
    with pytest.raises(SystemExit):
        coordinator.takeover(request, "b", "v7", fixture())
    coordinator.state = saved[-1]
    receipt = coordinator.takeover(request, "b", "v7", fixture())
    assert receipt["status"] == ("active" if applied else "manual-review")
    backend.activate.assert_called_once()


@pytest.mark.parametrize("fault", ["lease", "queue"])
def test_guard_is_rechecked_after_recording_activation(coordinator, fault):
    backend = coordinator.backend
    coordinator.fence(issue(), "b")

    def journal(_, event, state):
        if event == "before:activate":
            if fault == "lease":
                coordinator.guard = lambda *_: False
            else:
                backend.unreachable.add("queue")

    coordinator.journal = journal
    backend.activate = Mock()
    if fault == "lease":
        with pytest.raises(RecoveryError, match="authorization"):
            coordinator.takeover(issue(), "b", "v7", fixture())
    else:
        assert coordinator.takeover(issue(), "b", "v7", fixture())["status"] == "manual-review"
    backend.activate.assert_not_called()
    assert backend.writer() is None


def test_later_fence_does_not_reopen_a_rejected_takeover(coordinator):
    request = issue()
    coordinator.fence(issue(), "b")
    rejected = coordinator.takeover(request, "b", "v7", {})
    assert rejected["status"] == "manual-review"
    assert coordinator.fence(issue(), "b")["status"] == "fenced"
    assert coordinator.takeover(request, "b", "v7", fixture()) == rejected
    assert coordinator.backend.writer() is None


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
