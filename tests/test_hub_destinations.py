"""R01 transitions and draining under real PostgreSQL row locks."""

from contextlib import contextmanager
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_hub_controller import database as database

from server.hub.data_fence import PostgresFence
from server.hub.destinations import DeliverySink, Destinations, Ingress
from server.hub_host import HostIntent
from server.hub_recovery import RecoveryCoordinator, RecoveryError


@pytest.fixture
def setup(database):
    scope = (uuid4().hex, "orders")
    op = HostIntent("fence", *scope, 1, "operator", "test")
    route = Ingress(database.connect, scope)
    stores = dict(
        storage=PostgresFence(database.connect, scope),
        external=DeliverySink(database.connect, scope),
        route=route,
    )
    for dest in stores.values():
        dest.seed(1, "a")
    queue = Mock(scope=scope, channel="queue")
    queue.writer.return_value = None
    queue.witness.return_value = dict(
        channel="queue", old_host="a", generation=1, target="b", blocked=True
    )
    queue.promote.side_effect = lambda *_: setattr(queue.writer, "return_value", (2, "b"))
    backend = Destinations(
        scope,
        "a",
        "b",
        stores | {"queue": queue},
        reservation=Mock(return_value=True),
        health=Mock(return_value=True),
        notify=Mock(),
    )
    return backend, op, route


def test_admitted_requests_finish_before_a_new_writer_can_route(database, setup):
    backend, op, route = setup

    @contextmanager
    def deadline():
        with database.connect() as db:
            db.execute("SET lock_timeout='80ms'")
            yield db

    other = Ingress(deadline, backend.scope)
    storage = backend.channels["storage"]
    delivery = backend.channels["external"]
    with route.admitted(1, "a") as allowed:
        assert allowed and storage.write(1, "a", 10)
        with pytest.raises(RecoveryError, match="Storage fence unavailable") as blocked:
            other.halt(1, "a", "b")
        assert blocked.value.__context__.sqlstate == "55P03"  # PostgreSQL lock_not_available
        assert delivery.write(1, "a", 10)
    backend.halt(op)
    with route.admitted(1, "a") as allowed:
        assert not allowed
    backend.activate(op, "b", "v42")
    with route.admitted(2, "b") as allowed:
        assert allowed and storage.write(2, "b", 11) and delivery.write(2, "b", 11)
    assert not storage.write(1, "a", 12) and not delivery.write(1, "a", 12)
    assert not storage.write(2, "b", 10)
    assert storage.orders() == delivery.orders() == [(10, 1, "a"), (11, 2, "b")]
    assert backend.writer() == (2, "b")
    with pytest.raises(OSError):
        backend.halt(op)
    assert route.writer() == (2, "b")


@pytest.mark.parametrize("fault", ["queue", "reservation", "health", "notification", "control"])
def test_no_route_opens_on_an_unfinished_transition(setup, fault):
    backend, op, route = setup
    state = dict(host_id="a", generation=1, phase="active", revision_id="v42")
    engine = RecoveryCoordinator(backend, state=state, guard=lambda *_: True, journal=lambda *_: None)
    if fault in ("notification", "control"):
        backend.channels["queue"].halt.side_effect = TimeoutError
        if fault == "notification":
            backend.notify.side_effect = TimeoutError
        assert engine.fence(op, "b")["status"] == "manual-review"
        assert state["operations"][op.operation_id]["alert_pending"] == (fault == "notification")
        backend.notify.assert_called_once()
        assert state["phase"] == "held"
    else:
        assert engine.fence(op, "b")["status"] == "fenced"
        if fault == "queue":
            backend.channels["queue"].promote.side_effect = TimeoutError
        elif fault == "health":
            backend.healthy.side_effect = [True, False]
        else:
            backend.capacity.side_effect = [True, False]
        with pytest.raises((RecoveryError, TimeoutError)):
            backend.activate(op, "b", "v42")
        with pytest.raises(RecoveryError, match="Partial writer transition"):
            backend.writer()
    for gen, host in ((1, "a"), (2, "b")):
        with route.admitted(gen, host) as allowed:
            assert not allowed


def test_foreign_project_receipts_are_rejected_before_writes(setup):
    backend, op, route = setup
    other = HostIntent(op.operation_id, "foreign", op.environment_id, 1, "operator", "test")
    with pytest.raises(RecoveryError):
        backend.halt(other)
    with pytest.raises(RecoveryError):
        backend.activate(other, "b", "v42")
    backend.channels["queue"].halt.assert_not_called()
    assert route.writer() == (1, "a")
