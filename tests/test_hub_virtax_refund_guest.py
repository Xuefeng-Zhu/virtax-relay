"""Only canned inputs and read-only synthetic evidence can enter the guest receipt."""

import hashlib
import json

import pytest

from scripts import hub_virtax_refund_guest as guest
from scripts.hub_refund_lab import CLEAN, SCHEMA, fixture
from server.hub.workspace import tree_digest


def test_baked_inputs_exactly_match_the_reviewed_fixture():
    data = json.loads(guest.inputs())
    assert data["schema"].encode() == SCHEMA
    assert set(data["variants"]) == {"original", "candidate1", "candidate2"}
    for variant, encoded in data["variants"].items():
        files = {k: v.encode() for k, v in encoded.items()}
        assert files == fixture(variant) and guest.tree(files) == tree_digest(files)


def test_clean():
    raw = {k: CLEAN[k] for k in ("orders", "ledger", "processed_ids")}

    def redis(action, key):
        return {("LLEN", "refunds"): "0", ("GET", "done"): ""}[action, key]

    assert guest.snapshot(lambda _: json.dumps(raw), redis) == CLEAN


@pytest.mark.parametrize("bad", ["-1", "0 1", "1", "ERR"])
def test_unstable_or_invalid_redis(bad):
    raw = {k: CLEAN[k] for k in ("orders", "ledger", "processed_ids")}
    counters = iter(["0", "0", "0", bad])
    with pytest.raises(ValueError):
        guest.snapshot(lambda _: json.dumps(raw), lambda *_: next(counters))


@pytest.mark.parametrize("damage", ["image", "network", "hash", "connection", None])
def test_attest_runtime_before_sending_refunds(monkeypatch, damage):
    files = fixture("candidate2")
    image = "sha256:" + "a" * 64
    calls, sql = [], []
    monkeypatch.setattr(guest, "_launch", lambda name, ref: calls.append((name, ref)))

    def docker(*args):
        if args[0] == "image":
            return image
        if args[:2] == ("network", "inspect"):
            return "false" if damage == "connection" else "true"
        if args[0] == "inspect":
            return json.dumps(
                [
                    "wrong" if damage == "image" else image,
                    {"other" if damage == "network" else guest.LAN: {}},
                    True,
                ]
            )
        if args[0] == "exec":
            if args[2] == "sha256sum":
                if damage == "hash":
                    return "other"
                return "\n".join(hashlib.sha256(files[k]).hexdigest() + "  " + k for k in guest.FILES)
            return "1105</td><td>paid 1106</td><td>paid"
        assert args[0] == "network"

    if damage:
        with pytest.raises(ValueError):
            guest.install(files, image, docker, sql.append)
        return
    result = guest.install(files, image, docker, sql.append)
    assert result == dict(tree=tree_digest(files), image=image, migration=True)
    assert calls == [(n, image) for n in ("api", "worker", "web")]
    assert sql == [files["migration.sql"].decode()] * 2
