"""Require the same live database, branch, transaction and fenced queue at admission."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from scripts.hub_fence_peer import verify_current
from scripts.hub_fence_pg import ProtectedOrders
from server.hub_protection import ProtectionError
from server.hub_recovery import RecoveryError


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "sync",
        "cluster",
        "rows",
        "timeline",
        "canary",
        "uncertain",
        "missing",
        "writer",
        "fence",
        "queue",
    ],
)
def test_join_unconfirmed_and_reused_xid_by_timeline_and_order(fault):
    # 104 never received a reply on timeline 1. On the promoted timeline
    # PostgreSQL may assign its transaction number to the new order 105.
    rows = [(101, "11", 1, "ready"), (103, "12", 1, "ready"), (105, "13", 1, "ready")]
    receipt = [dict(id=i, xid=x, format=f, state=s, timeline=1 if i < 105 else 2) for i, x, f, s in rows]
    evidence = dict(
        system_id="pg",
        after=dict(receiver="resync", through="0/ABCD", timeline=2, standby_names="FIRST 1 (resync)"),
        receipts=receipt,
        replica=receipt,
        uncertain=dict(id=104, xid="13", timeline=1),
        before_resync=dict(id=105, xid="13", timeline=2),
        redis=dict(observation=dict(after=dict(keys=dict(fence="held"), queue=["101", "103"]))),
    )
    db, queue = Mock(), Mock()
    live = ("pg", 2, False, "FIRST 1 (resync)", "on", True)
    queue.writer.return_value = None
    queue.witness.return_value = "held"
    queue.orders.return_value = [(101, 1, "a"), (103, 1, "a")]
    if fault == "sync":
        live = (*live[:-1], False)
    if fault == "cluster":
        evidence["system_id"] = "other"
    if fault == "rows":
        rows[1] = (103, "changed", 1, "ready")
    if fault == "timeline":
        receipt[-1]["timeline"] = 1
    if fault == "canary":
        evidence["before_resync"]["xid"] = "other"
    if fault == "uncertain":
        evidence["uncertain"]["timeline"] = 2
    if fault == "missing":
        rows.pop()
    if fault == "writer":
        queue.writer.return_value = (1, "a")
    if fault == "fence":
        queue.witness.return_value = None
    if fault == "queue":
        queue.orders.return_value.reverse()
    db.execute.return_value.fetchone.return_value = live
    db.execute.return_value.fetchall.return_value = rows
    dest = dict(storage=Mock(client=lambda: nullcontext(db), key="scope"), queue=queue)
    with nullcontext() if fault == "none" else pytest.raises(RecoveryError):
        verify_current(dest, evidence)


@pytest.mark.parametrize("fault", ["none", "storage", "external", "extra", "identity", "gate"])
def test_promoted_database_reconciles_business_rows_and_delivery(fault):
    key = "relay-fence-" + "a" * 16 + "|production"
    orders = ProtectedOrders(None, key)
    snapshot = dict(fences=dict.fromkeys(orders.keys, ["2|b", "1|a|b"]), orders=[])
    for i in (101, 103, 105, 106, 109):
        generation, host = (1, "a") if i < 105 else (2, "b")
        row = dict(id=i, xid=str(i), format=1, state="ready")
        if i <= 105:
            orders.receipts.append(dict(row, lsn=f"0/{i}"))
        snapshot["orders"].append(dict(row, scope=key, generation=generation, host=host))
        if i != 105:
            snapshot["orders"].append(
                dict(row, scope=key + "|external", generation=generation, host=host)
            )
    if fault == "storage":
        snapshot["orders"][0]["xid"] = "unrelated"
    if fault == "external":
        snapshot["orders"].pop()
    if fault == "extra":
        snapshot["orders"].append(dict(snapshot["orders"][0], id=104))
    if fault == "identity":
        snapshot["orders"][0]["host"] = "b"
    if fault == "gate":
        snapshot["fences"][key + "|route"] = ["1|a|b", "1|a"]
    with nullcontext() if fault == "none" else pytest.raises(ProtectionError):
        orders._check(snapshot, canary=True, active=True)
