"""Offline guard checks. These tests never invoke SSH, install packages or send signals."""

import pytest

from scripts import hub_protection_host as host
from scripts.hub_protection_azure import HOSTS, Azure, loss_receipt, private_hosts
from server.hub_protection import ProtectionError


def placement(tmp_path):
    for i in range(3):
        (tmp_path / f"relay{i}.ip").write_text(f"ignored\n10.73.12.{i + 1}\n")
    return Azure(tmp_path, tmp_path)


def test_roles_and_private_addresses(tmp_path):
    lab = placement(tmp_path)
    assert lab.host("source") == lab.host("master") == lab.host("cache")
    assert lab.host("standby") == lab.host("replica")
    assert lab.host("resync") == lab.host("client") == lab.host("archive")
    assert len(set(lab.bind(name) for name in HOSTS)) == 3
    assert lab.redis_port("cache") != lab.redis_port("master")
    assert all(rule.endswith("/32") for rule in lab.pg_clients)
    assert all(lab.bind(name) == lab.host(name) for name in HOSTS)


@pytest.mark.parametrize(
    "invalid", ["10.73.12.1", "192.0.2.5", "0.0.0.0", "127.0.0.1", "169.254.169.254"]
)
def test_no_duplicate_public_loopback_or_link_local_host(tmp_path, invalid):
    placement(tmp_path)
    (tmp_path / "relay2.ip").write_text("unused\n" + invalid)
    with pytest.raises(ProtectionError):
        private_hosts(tmp_path)


def test_no_credentials_or_addresses_in_failure_message(tmp_path):
    lab = placement(tmp_path)
    message = " ".join([*lab.addresses.values(), *lab.passwords.values()])
    assert lab.safe(message) == " ".join(["[address]"] * 3 + ["[private]"] * 2)


def test_refuse_unassigned_process_or_machine(tmp_path):
    lab = placement(tmp_path)
    for role in ("resync", "client", "archive", "carrier", "unknown", "standby"):
        with pytest.raises(ProtectionError):
            lab.crash(role)
    with pytest.raises(ProtectionError):
        lab.remote(3, "prepare")


def test_no_cleanup_of_another_run(tmp_path, monkeypatch):
    owner = tmp_path / ".owner"
    owner.write_text("someone-else")
    monkeypatch.setattr(host, "ROOT", tmp_path)
    monkeypatch.setattr(host, "OWNER", owner)
    with pytest.raises(RuntimeError, match="owner mismatch"):
        host.cleanup("our-run")
    assert owner.read_text() == "someone-else"


def test_host_loss_excludes_other_machines(tmp_path):
    placement(tmp_path)
    (tmp_path / "relay3.ip").write_text("ignored\n10.73.12.4")
    lab = Azure(tmp_path, tmp_path, host_loss=True)
    assert lab.nodes == (0, 2, 3) and lab.roles["source"] == 3
    with pytest.raises(ProtectionError):
        lab.crash("master")
    with pytest.raises(ProtectionError):
        lab.remote(1, "prepare")
    lab.deallocated = True
    with pytest.raises(ProtectionError):
        lab.remote(3, "cleanup")


@pytest.mark.parametrize(
    "bad",
    [
        {"host": "relay1"},
        {"state": "PowerState/stopped"},
        {"trial": "other"},
        {"skip_shutdown": False},
        {"confirmed_at": 4},
        {"confirmed_at": 20},
    ],
)
def test_operator_receipt_must_match_live_trial(bad):
    receipt = {
        "trial": "x",
        "host": "relay3",
        "state": "PowerState/deallocated",
        "skip_shutdown": True,
        "confirmed_at": 8,
    }
    assert loss_receipt(receipt | {"internal": "suppressed"}, "x", 5, 10) == receipt
    with pytest.raises(ProtectionError):
        loss_receipt(receipt | bad, "x", 5, 10)
