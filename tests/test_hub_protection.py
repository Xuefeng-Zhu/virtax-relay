"""Negative controls for the PG and Redis receipt checks used in the Docker drills."""

import pytest

from server.hub_protection import (
    ProtectionError,
    reconcile_orders,
    recovery_segments,
    redis_gap,
    require_sync,
    verify_archive,
)


def test_wal_rollover_and_exact_boundary():
    manifest = {
        "System-Identifier": 101,
        "WAL-Ranges": [{"Timeline": 3, "Start-LSN": "A/FF100000", "End-LSN": "B/00000100"}],
    }
    opts = dict(system_id="101", timeline=3, target="B/01000000", segment_bytes=2**24)
    plan = recovery_segments(manifest, **opts)
    assert plan == ["000000030000000A000000FF", "000000030000000B00000000"]
    hashes = dict.fromkeys(plan, "a" * 64)
    verify_archive(plan, hashes, hashes)
    for broken in ({}, {plan[0]: "b" * 64}, {plan[0]: "a" * 64}):
        with pytest.raises(ProtectionError):
            verify_archive(plan, hashes, broken)
    for change in ({"timeline": 4}, {"system_id": 1}, {"target": "B/01"}, {"segment_bytes": 5}):
        with pytest.raises(ProtectionError):
            recovery_segments(manifest, **(opts | change))


@pytest.mark.parametrize(
    "change",
    [
        {"sync_state": "async"},
        {"synchronous_commit": "local"},
        {"receiver": "other"},
        {"receiver_system_id": "9"},
        {"standby_names": "*"},
        {"fsync": "off"},
        {"receiver_fsync": "off"},
        {"receiver_in_recovery": False},
        {"received_tli": 1},
        {"flush_lsn": "0/FF"},
        {"received_lsn": None},
        {"replay_lsn": "0/8"},
    ],
)
def test_wrong_sync_receipt_is_not_a_commit_fence(change):
    proof = dict(
        state="streaming",
        sync_state="sync",
        synchronous_commit="on",
        receiver="next",
        standby_names="FIRST 1 (next)",
        fsync="on",
        receiver_fsync="on",
        timeline=2,
        received_tli=2,
        receiver_in_recovery=True,
        system_id="42",
        receiver_system_id="42",
        flush_lsn="0/102",
        received_lsn="0/101",
        replay_lsn="0/100",
    )
    args = dict(system_id="42", receiver="next", timeline=2, through="0/100")
    require_sync(proof, **args)
    with pytest.raises(ProtectionError):
        require_sync(proof | change, **args)


def test_exact_rows_and_uncertain_transactions_are_separate():
    rows = [{"id": n, "format": 1, "state": "ready", "xid": str(100 + n)} for n in range(1, 4)]
    receipts = [r | {"lsn": f"0/{r['id']}"} for r in rows[:2]]
    for found, status in ((rows, "present"), (rows[:2], "absent")):
        result = reconcile_orders(receipts, found, confirmed=[1, 2], unknown=[3])
        assert result == {"confirmed": 2, "lost": 0, "unacknowledged": {"3": status}}
    for bad in (rows[:1], [*rows, rows[1]], [rows[0], rows[1] | {"state": "shipped"}]):
        with pytest.raises(ProtectionError):
            reconcile_orders(receipts, bad, confirmed=[1, 2], unknown=[3])
    with pytest.raises(ProtectionError):
        reconcile_orders(receipts[:1], rows, confirmed=[1, 2], unknown=[3])


def test_asynchronous_offsets_do_not_count_transactions():
    a = {"id": "a", "offset": 900}
    b = {"id": "a", "offset": 700}
    details = dict(
        before={"keys": {"one": "v2", "two": ""}, "queue": ["new"]},
        after={"keys": {"one": "v1"}, "queue": ["old"]},
        consumed=["old"],
        uncertain=["three"],
    )
    report = redis_gap(a, b, **details)
    assert report["missing_keys"] == ["two"] and report["stale_keys"] == ["one"]
    assert report["observed_gap_bytes"] == 200
    assert report["uncertain"] == {"three": None}
    assert report["redeliverable"] == ["old"] and report["missing_queue_items"] == ["new"]
    for invalid in (b | {"id": "b"}, b | {"offset": 901}):
        with pytest.raises(ProtectionError):
            redis_gap(a, invalid, **details)
