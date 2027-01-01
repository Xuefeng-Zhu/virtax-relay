from dataclasses import FrozenInstanceError

import pytest

from server.hub.compensation import Decision, next_effect, reconcile_batch

SCOPE = "a" * 64
OTHER = "b" * 64
KEY = "c" * 64
KEY2 = "d" * 64


def decide(**changes):
    args = dict(
        expected_scope=SCOPE,
        approved_scope=SCOPE,
        active=True,
        state="unknown",
        key=KEY,
    )
    return next_effect(**(args | changes))


def row(state="unknown", key=KEY, expected=SCOPE):
    return dict(state=state, key=key, expected_scope=expected, approved_scope=SCOPE)


def receipt(key=KEY):
    return {"key": key, "applied": True}


def run(items, lookup, authorized=lambda: True):
    saved = []
    result = reconcile_batch(items, lookup, lambda *args: saved.append(args), authorized)
    return result, saved


def no_lookup(key):
    pytest.fail("lookup must not be called")


def test_pending_sends_only_after_moving_to_checking():
    assert decide(state="pending") == Decision("send", "checking")


@pytest.mark.parametrize("state", ["checking", "unknown"])
def test_uncertain_operation_is_only_looked_up(state):
    assert decide(state=state) == Decision("lookup", state)


@pytest.mark.parametrize("state", ["pending", "checking", "unknown"])
@pytest.mark.parametrize(
    "changes", [{"active": False}, {"expected_scope": ""}, {"expected_scope": OTHER}]
)
def test_unauthorized_holds_without_state_change(state, changes):
    assert decide(state=state, receipt=receipt(), **changes) == Decision("hold", state)


@pytest.mark.parametrize("active", [True, False])
def test_completed_is_always_done(active):
    result = decide(state="completed", active=active, expected_scope=OTHER, receipt=receipt())
    assert result == Decision("done", "completed")


@pytest.mark.parametrize("state", ["checking", "unknown"])
def test_exact_receipt_settles_and_is_sanitized(state):
    result = decide(state=state, receipt=receipt() | {"secret": "x"})
    assert result == Decision("done", "completed", receipt())


@pytest.mark.parametrize(
    "bad",
    [
        {},
        [],
        "applied",
        False,
        {"key": KEY},
        {"applied": True},
        {"key": KEY2, "applied": True},
        {"key": KEY, "applied": False},
        {"key": KEY, "applied": 1},
        {"key": KEY, "applied": "true"},
    ],
)
def test_bad_receipt_remains_unknown(bad):
    assert decide(state="checking", receipt=bad) == Decision("hold", "unknown")


def test_pending_cannot_be_settled_by_receipt():
    assert decide(state="pending", receipt=receipt()) == Decision("hold", "pending")


@pytest.mark.parametrize(
    "changes",
    [
        {"key": ""},
        {"key": "C" * 64},
        {"key": "c" * 63},
        {"key": KEY + "\n"},
        {"key": "g" * 64},
        {"key": None},
        {"approved_scope": ""},
        {"approved_scope": "A" * 64},
        {"expected_scope": None},
        {"active": 1},
        {"state": "sending"},
        {"state": []},
    ],
)
def test_invalid_input_fails_closed(changes):
    with pytest.raises(ValueError):
        decide(**changes)


def test_decision_is_frozen():
    with pytest.raises(FrozenInstanceError):
        decide().action = "send"


def test_multiple_rows_skip_pending_and_completed():
    looked_up = []

    def lookup(key):
        looked_up.append(key)
        return receipt(key) | {"extra": 1}

    items = [row("pending"), row("completed"), row("checking"), row(key=KEY2)]
    result, saved = run(items, lookup)
    assert result is False
    assert looked_up == [KEY, KEY2]
    assert saved == [
        (KEY, "completed", receipt()),
        (KEY2, "completed", receipt(KEY2)),
    ]


@pytest.mark.parametrize("items", [[], [row("completed")], [row()]])
def test_fully_settled_batch_returns_true(items):
    result, _ = run(items, receipt)
    assert result is True


@pytest.mark.parametrize("failure", [TimeoutError, ConnectionError, None])
def test_unavailable_receipt_saves_unknown_and_stops(failure):
    calls = []

    def lookup(key):
        calls.append(key)
        if failure:
            raise failure
        return None

    result, saved = run([row("checking"), row(key=KEY2)], lookup)
    assert result is False
    assert calls == [KEY]
    assert saved == [(KEY, "unknown", None)]


def test_malformed_receipt_saves_unknown_and_continues():
    def lookup(key):
        return {"key": key, "applied": 1} if key == KEY else receipt(key)

    result, saved = run([row("checking"), row(key=KEY2)], lookup)
    assert result is False
    assert saved == [(KEY, "unknown", None), (KEY2, "completed", receipt(KEY2))]


@pytest.mark.parametrize("timeout", [False, True])
def test_actor_revoked_during_lookup_saves_nothing(timeout):
    authorized = [True]

    def lookup(key):
        authorized[0] = False
        if timeout:
            raise TimeoutError
        return receipt(key)

    result, saved = run([row(), row(key=KEY2)], lookup, lambda: authorized[0])
    assert result is False
    assert saved == []


def test_revoked_actor_never_looks_up():
    assert run([row()], no_lookup, lambda: False) == (False, [])


def test_changed_scope_is_held_and_other_rows_continue():
    result, saved = run([row(expected=OTHER), row(key=KEY2)], receipt)
    assert result is False
    assert saved == [(KEY2, "completed", receipt(KEY2))]


def test_duplicate_receipt_never_causes_a_send():
    result, saved = run([row(), row("completed")], receipt)
    assert result is True
    assert saved == [(KEY, "completed", receipt())]
    assert decide(state="completed", receipt=receipt()) == Decision("done", "completed")


@pytest.mark.parametrize("state", ["pending", "unknown", "completed"])
def test_corrupt_key_in_batch_raises(state):
    with pytest.raises(ValueError):
        run([row(state, key="bad")], no_lookup)


@pytest.mark.parametrize("item", [{}, None, []])
def test_malformed_item_raises(item):
    with pytest.raises(ValueError):
        run([item], no_lookup)


def test_nonbool_authorization_raises():
    with pytest.raises(ValueError):
        run([row()], no_lookup, lambda: 1)


def test_unexpected_lookup_error_propagates():
    def lookup(key):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        run([row()], lookup)


def test_save_error_propagates():
    def save(*args):
        raise RuntimeError("rollback")

    with pytest.raises(RuntimeError, match="rollback"):
        reconcile_batch([row()], receipt, save, lambda: True)
