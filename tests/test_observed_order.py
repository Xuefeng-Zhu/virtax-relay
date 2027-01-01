import pytest
from test_brief_scoped import area, crit, make_bound_frame

from server.brief_evidence import _Hit, _before, checks

THE = _Hit(0, 0, 3, "the quick brown fox")
X = _Hit(1, 0, 1, "x")


def test_orderings():
    rows = [THE.text, X.text]
    assert observed(rows, "quick", "fox") is True
    assert observed(rows, "fox", "quick") is False
    assert observed(rows, "the", "x") is True
    assert observed(rows, "x", "the") is False
    assert observed(rows, "  the  ", "x") is True


@pytest.mark.parametrize(
    "hits,others,first,second",
    [
        ([], [X], "the", "x"),
        ([THE], [], "the", "x"),
        ([THE, THE], [X], "the", "x"),
        ([THE], [X, X], "the", "x"),
        ([THE], [_Hit(0, 0, 9, THE.text)], "the", "the quick"),
        ([THE], [X], "fox", " fox "),
        ([THE], [X], "   ", "x"),
        ([_Hit(0, 0, 1, "abc")], [_Hit(0, 1, 2, "abd")], "a", "b"),
    ],
)
def test_invalid(hits, others, first, second):
    with pytest.raises(ValueError):
        _before(hits, others, first, second)


def observed(rows, first, second):
    frame = make_bound_frame("\n".join(rows), [area("Warehouse", rows)], 0)
    rule = crit(frame=0, op="before", value=first, other=second)
    return checks([rule], [frame])[0]["passed"]


@pytest.mark.parametrize(
    "row,first,second",
    [
        ("Weight | 12 kg", "Weight 12", "12 kg"),
        ("Weight | 12 kg", "Weight | 12", "12 kg"),
        ("Count:3 A B", "Count:3 A", "A B"),
        ("Count: 3 A B", "Count: 3 A", "A B"),
        ("Count:3 A B", "Count:3", "3 A"),
    ],
)
def test_overlapping_phrases_are_rejected_in_both_directions(row, first, second):
    for left, right in [(first, second), (second, first)]:
        with pytest.raises(ValueError, match="overlapping hits"):
            observed([row], left, right)


@pytest.mark.parametrize(
    "rows,first,second",
    [
        (["Weight | 12 kg"], "Weight 12", "kg"),
        (["Weight 12 kg"], "Weight | 12", "kg"),
        (["Count:3 A B"], "Count:3", "A B"),
        (["Count:3 A B"], "Count: 3 A", "B"),
        (["Status:ready"], "Status:", "ready"),
        (["Fruits 2", "Apple", "Banana"], "Apple", "Banana"),
    ],
)
def test_disjoint_phrases_keep_their_observed_order(rows, first, second):
    assert observed(rows, first, second) is True
    assert observed(rows, second, first) is False
