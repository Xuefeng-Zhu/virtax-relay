"""Read-only Northwind diagnostics through the guest's serial protocol."""

import hashlib
import io
import json

import pytest

from scripts import hub_virtax_guest as guest

MEMORY = b"m" * 32
CHALLENGE = "b" * 64


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    app = tmp_path.resolve() / "app"
    app.mkdir()
    for name in ("api", "worker", "web", "cron", "sink"):
        (app / (name + ".py")).write_bytes(name.encode() + b"\n")
    (app.parent / "cron.py").write_bytes(b"unmounted producer")
    monkeypatch.setattr(guest, "APP", app)
    roots = {key: tmp_path / key for key in guest.ROOTS}
    for key, path in roots.items():
        path.mkdir()
        (path / "relay-marker").write_text(hashlib.sha256(key.encode()).hexdigest())
    (roots["boot"] / "value").write_text("base")
    monkeypatch.setattr(guest, "ROOTS", roots)
    monkeypatch.setattr(guest, "hardware", lambda: None)
    pg = {
        "SELECT value FROM relay_probe WHERE id=1": "base",
        "SELECT relay_tag FROM orders WHERE id=1105": "base",
        "SELECT id,state FROM orders ORDER BY id": "1105|incompatible",
        "SHOW synchronous_standby_names": "",
    }
    redis = {
        ("GET", "relay-probe"): "base",
        ("HGET", "status", "1105"): "pending",
        ("LRANGE", "dead", "0", "-1"): '{"shipment_id":1105}',
        ("PTTL", "status"): "-1",
        ("PTTL", "dead"): "502",
    }
    mounts = [[dict(Type="bind", Source=str(app), Destination="/app", RW=False)] for _ in range(5)]

    def inspect(*args):
        assert args[:3] == ("inspect", "-f", "{{json .Mounts}}")
        assert args[3:] == tuple("northwind-" + n for n in ("api", "worker", "web", "cron", "observer"))
        return "\n".join(map(json.dumps, mounts))

    # Refuse all PG/Redis commands outside this fixed read set.
    monkeypatch.setattr(guest, "sql", pg.__getitem__)
    monkeypatch.setattr(guest, "redis", lambda *args: redis[args])
    monkeypatch.setattr(guest, "docker", inspect)
    monkeypatch.setattr(guest.time, "time_ns", lambda: 12345678901)
    return redis, mounts


def serial():
    req = dict(nonce="1" * 32, action="diagnose", arg=CHALLENGE)
    port = io.BytesIO(guest.PREFIX + json.dumps(req).encode() + b"\n")
    guest.serve(port)
    line = port.getvalue().splitlines()[1]
    assert line.startswith(guest.PREFIX) and len(line) <= 8192
    response = json.loads(line[len(guest.PREFIX) :])
    assert response["nonce"] == req["nonce"]
    return response["data"]


def test_bound_diagnostic_includes_guest_time_ttls_and_mounted_sources(fixture, monkeypatch):
    monkeypatch.setattr(guest.secrets, "token_bytes", lambda size: MEMORY)
    base = guest.handle(MEMORY, "read", CHALLENGE)
    assert set(base) == {"memory", "markers", "sync", "orders", "cache", "backlog", "value"}
    expected = {
        n: hashlib.sha256(n.encode() + b"\n").hexdigest()
        for n in ("api", "worker", "web", "cron", "sink")
    }
    assert serial() == dict(base, clock_ms=12345, ttl_ms={"status": -1, "dead": 502}, revision=expected)
    assert guest.handle(MEMORY, "read", CHALLENGE) == base


@pytest.mark.parametrize("ttl", ["", "-2", "-3", "0.1", "+7", "1\n0", "ERR", str(1 << 63)])
def test_missing_or_malformed_ttl_returns_no_evidence(fixture, ttl):
    redis, _ = fixture
    redis["PTTL", "status"] = ttl
    assert serial() is None


@pytest.mark.parametrize("bad", ["mount", "missing", "nested", "empty", "link", "backlog", "cache"])
def test_reject_incomplete_or_misleading_observations(fixture, bad):
    redis, mounts = fixture
    source = guest.APP / "cron.py"
    if bad == "mount":
        mounts[0][0]["RW"] = True
    elif bad == "missing":
        mounts.pop()
    elif bad == "nested":
        mounts[3].append(dict(Destination="/app/cron.py"))
    elif bad == "empty":
        source.write_bytes(b"")
    elif bad == "link":
        source.unlink()
        source.symlink_to(guest.APP.parent / "cron.py")
    elif bad == "backlog":
        redis["LRANGE", "dead", "0", "-1"] = '{"shipment_id":1106}'
    else:
        redis["HGET", "status", "1105"] = "ready"
    assert serial() is None


def test_only_docker_and_exact_challenge(fixture, monkeypatch):
    with pytest.raises(ValueError):
        guest.handle(MEMORY, "diagnose", CHALLENGE[:-1])
    monkeypatch.setattr(guest, "SYSTEMD", True)
    with pytest.raises(ValueError):
        guest.handle(MEMORY, "diagnose", CHALLENGE)
