"""Offline delivery protocol checks. The receiver below never opens a socket."""

import json
from types import SimpleNamespace

import pytest

from server.hub import monitor
from server.hub.notification import LIMIT, DeliveryError, Webhook

PID = "project_" + "a" * 32
IID = "inc_" + "b" * 32
URL = "https://alerts.example.invalid:8443/v1/deliveries"


def operation(kind="page"):
    return dict(
        id="op_" + "c" * 32,
        generation=3,
        digest="d" * 64,
        project_id=PID,
        request_key=IID + ":" + kind,
        kind=kind,
        intent=dict(
            incident_id=IID,
            severity="P1",
            kind="private signal",
            revision_id="private revision",
            guest={"order": "private data"},
            url="https://unused.invalid",
        ),
    )


class Gateway:
    def __init__(self):
        self.calls, self.records = [], {}
        self.status, self.closed, self.raw = 200, 0, None
        self.driver = Webhook(PID, URL, bearer="demo-only", connection=self)

    def __call__(self, host, port, timeout):
        assert (host, port, timeout) == ("alerts.example.invalid", 8443, 5)
        return self

    def request(self, method, path, body, headers):
        self.calls.append((method, path, body, headers))
        if method == "POST":
            self.key = headers["Idempotency-Key"]
            self.records.setdefault(self.key, dict(json.loads(body), delivered=True, extra="private"))
        else:
            self.key = path.rsplit("/", 1)[1]

    def getresponse(self):
        if self.status == "lost":
            raise TimeoutError("private delivery trace")

        def read(limit):
            assert limit == LIMIT + 1
            raw = self.raw or json.dumps(self.records[self.key]).encode()
            return raw[:limit]

        return SimpleNamespace(status=self.status, read=read)

    def close(self):
        self.closed += 1


def test_public_fields_only_idempotent_delivery_and_escalation():
    gateway = Gateway()
    driver = gateway.driver
    assert driver.project is monitor.project
    assert "demo-only" not in repr(driver)
    guards = []
    for kind in ("notify", "notify", "page"):
        op = operation(kind)
        receipt = driver.apply(op, lambda: guards.append(len(gateway.calls)))
        method, path, body, headers = gateway.calls[-1]
        assert method == "POST" and path == "/v1/deliveries"
        assert headers["Authorization"] == "Bearer demo-only"
        assert json.loads(body) == dict(
            delivery_id=headers["Idempotency-Key"], incident_id=IID, severity="P1", action=kind
        )
        assert receipt == dict(
            operation_id=op["id"],
            generation=3,
            digest=op["digest"],
            incident_id=IID,
            delivered=True,
            external_id=headers["Idempotency-Key"],
        )
    assert guards == [0, 1, 2]
    assert len(gateway.records) == 2 and gateway.closed == 3


def test_lost_receipt_only_reconciled_by_read_after_restart():
    gateway, op = Gateway(), operation()
    gateway.status = "lost"
    with pytest.raises(DeliveryError, match="^Delivery unconfirmed$"):
        gateway.driver.apply(op, lambda: None)
    restarted = Webhook(PID, URL, bearer="demo-only", connection=gateway)
    for status in (404, 202):
        gateway.status = status
        assert restarted.lookup(op) is None
    gateway.status = 200
    found = restarted.lookup(op)
    assert found["delivered"] and found["external_id"] == next(iter(gateway.records))
    assert [call[0] for call in gateway.calls] == ["POST", "GET", "GET", "GET"]
    for _, path, body, headers in gateway.calls[1:]:
        assert path == "/v1/deliveries/" + found["external_id"]
        assert body is None and "Idempotency-Key" not in headers
    assert gateway.closed == 4


@pytest.mark.parametrize("status", [202, 301, 302, 307, 308, 429, 500])
def test_no_redirect_retry_or_unconfirmed_receipt(status):
    gateway = Gateway()
    gateway.status = status
    with pytest.raises(DeliveryError):
        gateway.driver.apply(operation(), lambda: None)
    assert gateway.closed == len(gateway.calls) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"delivery_id": "other"},
        {"incident_id": "other"},
        {"action": "notify"},
        {"severity": "P0"},
        {"delivered": 1},
        {"delivered": False},
        b'{"delivered":false,"delivered":true}',
        b" " * LIMIT + b"{}",
        b"garbage",
    ],
)
def test_mismatched_or_untrusted_receipts_are_never_confirmed(change):
    gateway, op = Gateway(), operation()
    gateway.driver.apply(op, lambda: None)
    if isinstance(change, dict):
        gateway.records[gateway.key].update(change)
    else:
        gateway.raw = change
    with pytest.raises(DeliveryError):
        gateway.driver.lookup(op)
    assert gateway.closed == 2


def test_authorization_and_scope_precede_transport():
    gateway = Gateway()

    def revoked():
        raise PermissionError

    with pytest.raises(PermissionError):
        gateway.driver.apply(operation(), revoked)
    with pytest.raises(DeliveryError, match="operation changed"):
        gateway.driver.apply(operation(), lambda: dict(operation(), generation=4))
    for op in (
        dict(kind="recover", intent={}),
        operation("recover"),
        dict(operation(), project_id="other"),
        dict(operation(), request_key="different"),
        dict(operation(), intent=dict(incident_id="private", severity="P1")),
        dict(operation(), intent=dict(incident_id=IID, severity="private")),
    ):
        with pytest.raises(DeliveryError):
            gateway.driver.apply(op, lambda: None)
        with pytest.raises(DeliveryError):
            gateway.driver.lookup(op)
    assert gateway.calls == []


@pytest.mark.parametrize(
    "config",
    [
        dict(endpoint="http://alerts.invalid/path"),
        dict(endpoint=URL + "?user=other"),
        dict(endpoint="https://a@alerts.invalid/path"),
        dict(endpoint=URL + "/.."),
        dict(endpoint=URL + "#x"),
        dict(endpoint=URL + "\n"),
        dict(bearer="bad\nheader"),
        dict(timeout=0),
        dict(timeout=float("nan")),
        dict(timeout=11),
    ],
)
def test_only_fixed_https_endpoints_and_bounded_timeouts(config):
    with pytest.raises(ValueError):
        Webhook(PID, **(dict(endpoint=URL, bearer="demo-only") | config))
