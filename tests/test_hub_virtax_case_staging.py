"""No incident orders, markers or payloads enter the clean shipping workspace."""

import secrets
from pathlib import Path

import pytest
from test_hub_virtax_refund_image import BLOCK, disk

from scripts import hub_virtax_guest as guest
from scripts import hub_virtax_refund_image as image


def test_shipping_overlay_only_contains_executable_fixtures(monkeypatch, tmp_path):
    original = disk(monkeypatch, tmp_path, bytes(BLOCK * 2))

    def stage(root, files):
        assert set(files) == {image.GUEST, "hub_virtax_case_guest.py", "hub_virtax_refund_build.py"}
        for name, data in files.items():
            assert data == (Path(image.__file__).parent / name).read_bytes()
        (root / image.PARTITION).write_bytes(b"x" * BLOCK * 2)

    monkeypatch.setattr(image, "_stage", stage)
    assert image.prepare(repair=True)
    assert Path("ubuntu.raw").read_bytes() == original
    with pytest.raises(ValueError):
        image.prepare(repair=True, probe_only=True)


@pytest.mark.parametrize("dirty", [None, "orders", "redis", "marker"])
def test_isolated_workspace_only_before_any_orders(monkeypatch, tmp_path, dirty):
    roots = {name: tmp_path / name for name in guest.ROOTS}
    for root in roots.values():
        root.mkdir()
    monkeypatch.setattr(guest, "APP", tmp_path / "app")
    monkeypatch.setattr(guest, "ROOTS", roots)
    monkeypatch.setattr(guest, "hardware", lambda: None)
    monkeypatch.setattr(
        guest, "seed", lambda *a: pytest.fail("synthetic production orders in clean workspace")
    )
    pg = {
        "SELECT count(*) FROM orders": "0",
        "SHOW synchronous_standby_names": "",
        "SELECT value FROM relay_probe WHERE id=1": "base",
    }
    writes = []

    def sql(query):
        if query.startswith(("CREATE", "ALTER", "UPDATE")):
            writes.append(query)
            return ""
        return pg[query]

    cache = {
        ("DBSIZE",): "1",
        ("GET", "relay-probe"): "base",
        ("SET", "relay-probe", "base"): "OK",
        ("EXISTS", "dead", "dispatch", "status"): "0",
    }
    monkeypatch.setattr(guest, "sql", sql)
    monkeypatch.setattr(guest, "redis", lambda *a: cache[a])
    challenge = secrets.token_hex(32)
    memory = secrets.token_bytes(32)
    with pytest.raises(ValueError):
        guest.handle(memory, "case-seed", "")
    assert not writes
    (tmp_path / "hub_virtax_case_guest.py").touch()
    assert guest.handle(memory, "case-seed", "") == {"ok": True}
    with pytest.raises(ValueError):
        guest.handle(memory, "case-seed", "")
    if dirty == "orders":
        pg["SELECT count(*) FROM orders"] = "1"
    if dirty == "redis":
        cache["EXISTS", "dead", "dispatch", "status"] = "1"
    if dirty == "marker":
        cache["GET", "relay-probe"] = "a"
    if dirty:
        with pytest.raises(ValueError):
            guest.handle(memory, "case-read", challenge)
    else:
        sample = guest.handle(memory, "case-read", challenge)
        assert sample == dict(guest.attest(memory, challenge), orders=[], backlog=[], value="base")
        assert len(set(sample["markers"].values())) == 3
