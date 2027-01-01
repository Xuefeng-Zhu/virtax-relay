"""Offline validation and command-boundary checks. No PostgreSQL or Redis daemon."""

from contextlib import nullcontext
from unittest.mock import Mock

import psycopg
import pytest

from server.hub.data_fence import LIMIT, PostgresFence, RedisFence
from server.hub_recovery import RecoveryError

SCOPE = ("project", "prod")


def storage(*rows):
    cursor = Mock(rowcount=1)
    cursor.execute.return_value = cursor
    cursor.fetchone.side_effect = rows
    db = Mock()
    db.cursor.return_value = nullcontext(cursor)
    db.transaction.return_value = nullcontext()
    return PostgresFence(lambda: nullcontext(db), SCOPE), cursor, db


@pytest.mark.parametrize("adapter", [PostgresFence, RedisFence])
def test_reject_ambiguous_identity_before_touching_destination(adapter):
    client = Mock()
    with pytest.raises(RecoveryError):
        adapter(client, ("project|other", "prod"))
    dest = adapter(client, SCOPE)
    for attempt in (
        lambda: dest.seed(0, "a"),
        lambda: dest.halt(1, "a", "a"),
        lambda: dest.promote(2**63 - 1, "a", "b"),
        lambda: dest.write(True, "a", 1),
        lambda: dest.write(1, "a|b", 1),
        lambda: dest.write(1, "a", True),
        lambda: dest.write(1, "a", 2**31),
    ):
        with pytest.raises(RecoveryError):
            attempt()
    client.assert_not_called()


@pytest.mark.parametrize("channel", ["storage", "queue"])
def test_predecessor_receipt_survives_promotion_and_disappears_on_next_halt(channel):
    rows = [
        ("1|a", ""),
        ("1|a|b", "1|a"),
        ("2|b", "1|a|b"),
        ("2|b|c", "2|b"),
    ]
    for index, (state, previous) in enumerate(rows):
        if channel == "queue":
            dest = RedisFence(Mock(return_value=[state.encode(), previous.encode()]), SCOPE)
        else:
            dest, _, _ = storage((state, previous), (state, previous))
        assert dest.writer() == [(1, "a"), None, (2, "b"), None][index]
        receipt = dest.witness()
        if not index:
            assert receipt is None
        else:
            old, generation, target = ("a", 1, "b") if index < 3 else ("b", 2, "c")
            assert receipt == dict(
                channel=channel, old_host=old, generation=generation, target=target, blocked=True
            )


@pytest.mark.parametrize(
    "pair",
    [None, [None, None], ["01|a", ""], ["1|a|b", ""], ["2|b", "1|a|c"], ["3|b", "1|a|b"]],
)
def test_unverifiable_receipts_are_not_successful_halts(pair):
    with pytest.raises(RecoveryError):
        RedisFence(Mock(return_value=pair), SCOPE).writer()


def test_storage_checks_writer_under_lock_in_same_transaction_as_order():
    dest, cursor, db = storage(("1|a",), None)
    assert dest.write(1, "a", 1105)
    db.transaction.assert_called_once()
    lock, lookup, insert = cursor.execute.call_args_list
    assert "FOR UPDATE" in lock.args[0] and lock.args[1] == ("project|prod",)
    assert lookup.args[1] == ("project|prod", 1105)
    assert insert.args[1] == ("project|prod", 1105, 1, "a", "project|prod", LIMIT)


def test_storage_stale_writes_and_conflicting_retries_have_no_effect():
    dest, cursor, _ = storage(("2|b",), ("2|b",), (1, "a"), ("2|b",), (2, "b"))
    assert not dest.write(1, "a", 1106)
    assert not dest.write(2, "b", 1105)
    assert dest.write(2, "b", 1106)
    assert all(call.args[0].startswith("SELECT") for call in cursor.execute.call_args_list)


def test_storage_promotion_retry_requires_same_predecessor():
    dest, cursor, _ = storage(*[("2|b", "1|a|b")] * 3)
    dest.promote(1, "a", "b")
    with pytest.raises(RecoveryError):
        dest.promote(1, "c", "b")
    with pytest.raises(RecoveryError):
        dest.halt(1, "a", "b")
    assert all(call.args[0].startswith("SELECT") for call in cursor.execute.call_args_list)


def test_storage_unavailable_fails_closed():
    dest = PostgresFence(Mock(side_effect=psycopg.OperationalError("private")), SCOPE)
    with pytest.raises(RecoveryError, match="^Storage fence unavailable$"):
        dest.witness()


def test_queue_command_uses_one_script_and_two_keys_in_the_same_slot():
    client = Mock(side_effect=[1, 0, [b"1105|1|a", "1106|2|b"], 0, True])
    dest = RedisFence(client, SCOPE)
    assert dest.write(1, "a", 1105)
    client.assert_called_once()
    command, script, count, writer, queue, *args = client.call_args.args
    assert command == "EVAL" and count == "2" and "RPUSH" in script
    assert writer != queue and "{project|prod}" in writer and "{project|prod}" in queue
    assert args == ["1|a", "1105", str(LIMIT)]
    assert not dest.write(1, "a", 1106)
    assert dest.orders() == [(1105, 1, "a"), (1106, 2, "b")]
    with pytest.raises(RecoveryError):
        dest.promote(1, "a", "b")
    with pytest.raises(RecoveryError):
        dest.write(2, "b", 1106)


@pytest.mark.parametrize("rows", [[b"01|1|a"], [b"1|2|a|b"], [b"1|1|a"] * (LIMIT + 1)])
def test_invalid_queue_history_fails_closed(rows):
    with pytest.raises(RecoveryError):
        RedisFence(Mock(return_value=rows), SCOPE).orders()
