import pytest

from scripts.hub_repair_lab import check_receipts, repair

BROKEN = "fmt = 2 if API_VERSION == 42 and order['shipping'] == 'express' else 1"


def receipts(item=1, at=10):
    return [
        {"id": item, "code": code, "key": f"ship-{item}", "sha256": "a", "at_ns": at + n}
        for n, code in enumerate((503, 200))
    ]


def test_repair_replaces_only_conditional():
    source = f"API_VERSION = 42  # é\n{BROKEN}  # keep\n"
    assert repair(source) == "API_VERSION = 42  # é\nfmt = 1  # keep\n"


@pytest.mark.parametrize(
    "source",
    [
        "fmt = 1",
        f"{BROKEN}\n{BROKEN}",
        BROKEN.replace(" and ", " or "),
        BROKEN.replace("42", "41"),
    ],
)
def test_repair_rejects_unexpected_source(source):
    with pytest.raises(ValueError):
        repair(source)


def test_valid_receipts():
    check_receipts(receipts(), [1], [1], 9)


@pytest.mark.parametrize(
    "rows,ids",
    [
        (receipts() + receipts()[1:], [1]),
        (receipts()[:1], [1]),
        (receipts(), [1, 2]),
        (receipts() + receipts(2), [1]),
        ([receipts()[0], {**receipts()[1], "sha256": "b"}], [1]),
    ],
)
def test_bad_receipts(rows, ids):
    with pytest.raises(ValueError):
        check_receipts(rows, ids)


def test_stale_receipts():
    with pytest.raises(ValueError, match="stale"):
        check_receipts(receipts(), [1], [1], 10)
