"""Tests for the synthetic order store; no network, stub exporter only."""

import pytest

from server.order_app import store
from server.order_app.store import connect, handle, rows

CALLS = []


def stub_exporter(db, rows, status, page):
    # handle passes the rows function; a real exporter queries what it needs.
    data = rows(db, status, page)
    CALLS.append((status, page, [r["id"] for r in data]))
    return "id,customer\n" + "\n".join(f"{r['id']},{r['customer']}" for r in data)


def stub_exporter_unpaged(db, rows, status, page):
    # a real exporter may ignore page and query all matching rows instead.
    data = rows(db, status, None)
    CALLS.append((status, None, [r["id"] for r in data]))
    return "id,customer\n" + "\n".join(f"{r['id']},{r['customer']}" for r in data)


@pytest.fixture(autouse=True)
def clear_calls():
    CALLS.clear()


def fetch_all(role, status):
    """Collect every matching row through real pagination (pages 1..4)."""
    collected = []
    total = None
    for page in (1, 2, 3, 4):
        res = handle(stub_exporter, role, status, page, "list")
        assert res["code"] == 200
        collected.extend(res["rows"])
        total = res["total"]
    return collected, total


def test_list_all_returns_six_orders_with_totals():
    data, total = fetch_all("viewer", "all")
    assert total == 6
    assert [r["id"] for r in data] == [1101, 1102, 1103, 1104, 1105, 1106]
    first = data[0]
    assert first == {
        "id": 1101,
        "customer": "Pine Supply",
        "city": "Seattle",
        "status": "shipped",
        "total": "15.00",
        "items": 3,
    }


def test_row_totals_and_items():
    data, _ = fetch_all("admin", "all")
    by_id = {r["id"]: r for r in data}
    # total = 10*(Id-1100) + 2.5*2 ; items = (Id-1100) + 2
    assert by_id[1102]["total"] == "25.00" and by_id[1102]["items"] == 4
    assert by_id[1106]["total"] == "65.00" and by_id[1106]["items"] == 8
    assert all(isinstance(r["total"], str) for r in data)


def test_status_filter():
    shipped, _ = fetch_all("viewer", "shipped")
    pending, _ = fetch_all("viewer", "pending")
    cancelled, cancelled_total = fetch_all("viewer", "cancelled")
    assert [r["id"] for r in shipped] == [1101, 1103, 1105]
    assert all(r["status"] == "shipped" for r in shipped)
    assert [r["id"] for r in pending] == [1102, 1104, 1106]
    assert all(r["status"] == "pending" for r in pending)
    assert cancelled == [] and cancelled_total == 0


def test_pagination_two_per_page():
    page1 = handle(stub_exporter, "viewer", "all", 1, "list")
    page2 = handle(stub_exporter, "viewer", "all", 2, "list")
    page3 = handle(stub_exporter, "viewer", "all", 3, "list")
    page4 = handle(stub_exporter, "viewer", "all", 4, "list")
    assert [r["id"] for r in page1["rows"]] == [1101, 1102]
    assert [r["id"] for r in page2["rows"]] == [1103, 1104]
    assert [r["id"] for r in page3["rows"]] == [1105, 1106]
    assert page4["rows"] == []
    assert page1["total"] == 6  # total counts all matching, not just the page
    assert page4["total"] == 6


def test_quotes_unicode_and_commas_survive():
    data, _ = fetch_all("viewer", "all")
    customers = {r["id"]: r["customer"] for r in data}
    assert customers[1102] == "青松贸易"
    assert customers[1103] == "River, Inc."
    assert customers[1104] == 'Luna "East"'
    assert customers[1105] == "Cedar & Co"


def test_internal_rows_supports_none_page():
    db = connect()
    try:
        assert len(rows(db, "all")) == 6  # page defaults to None
        assert len(rows(db, "all", None)) == 6  # explicit None
        assert [r["id"] for r in rows(db, "all", 1)] == [1101, 1102]
        assert [r["id"] for r in rows(db, "all", 3)] == [1105, 1106]
        assert rows(db, "all", 4) == []
        assert len(rows(db, "pending", None)) == 3
    finally:
        db.close()


def test_viewer_export_is_403_and_never_calls_exporter():
    res = handle(stub_exporter, "viewer", "all", 1, "export")
    assert res == {"code": 403, "error": "Admin only"}
    assert CALLS == []


def test_admin_export_calls_exporter_and_returns_csv():
    res = handle(stub_exporter, "admin", "pending", 1, "export")
    assert res["code"] == 200
    assert res["csv"].startswith("id,customer\n")
    assert CALLS == [("pending", 1, [1102, 1104])]


def test_admin_export_exporter_may_query_all_rows():
    res = handle(stub_exporter_unpaged, "admin", "pending", 2, "export")
    assert res["code"] == 200
    assert CALLS == [("pending", None, [1102, 1104, 1106])]
    assert "1106" in res["csv"]


def test_handle_passes_rows_function_to_exporter():
    seen = []

    def spy_exporter(db, rows, status, page):
        seen.append(rows)
        return "id\n1101"

    res = handle(spy_exporter, "admin", "all", 1, "export")
    assert res == {"code": 200, "csv": "id\n1101"}
    assert len(seen) == 1
    assert callable(seen[0])
    assert seen[0] is rows  # the store's rows function itself, not a list


def test_list_action_never_calls_exporter():
    res = handle(stub_exporter, "viewer", "all", 2, "list")
    assert res["code"] == 200
    assert CALLS == []


def test_list_queries_page_and_total_only(monkeypatch):
    calls = []
    real_rows = store.rows

    def counting_rows(db, status, page=None):
        calls.append(page)
        return real_rows(db, status, page)

    monkeypatch.setattr(store, "rows", counting_rows)
    res = store.handle(stub_exporter, "viewer", "all", 2, "list")
    assert res["code"] == 200
    assert [r["id"] for r in res["rows"]] == [1103, 1104]
    assert res["total"] == 6
    assert calls == [2, None]  # each query issued once, only as needed
    assert CALLS == []


def test_export_queries_only_what_exporter_needs(monkeypatch):
    calls = []
    real_rows = store.rows

    def counting_rows(db, status, page=None):
        calls.append(page)
        return real_rows(db, status, page)

    monkeypatch.setattr(store, "rows", counting_rows)
    res = store.handle(stub_exporter, "admin", "all", 2, "export")
    assert res["code"] == 200
    assert calls == [2]  # handle runs no query itself; exporter asked for page 2
    assert CALLS == [("all", 2, [1103, 1104])]


def test_exporter_must_return_str():
    def bad_exporter(db, rows, status, page):
        return b"not text"

    with pytest.raises(ValueError):
        handle(bad_exporter, "admin", "all", 1, "export")


@pytest.mark.parametrize(
    "role,status,page,action",
    [
        ("root", "all", 1, "list"),  # bad role
        ("", "all", 1, "list"),  # empty role
        ("admin", "bogus", 1, "list"),  # bad status
        ("admin", "", 1, "list"),  # empty status
        ("admin", "all", None, "list"),  # page must never be None
        ("admin", "all", 0, "list"),  # page too small
        ("admin", "all", 5, "list"),  # page too large
        ("admin", "all", True, "list"),  # bool is not a valid page
        ("admin", "all", "1", "list"),  # page must be int
        ("admin", "all", 1.5, "list"),  # non-integer page
        ("admin", "all", 1, "delete"),  # bad action
        ("admin", "all", 1, ""),  # empty action
    ],
)
def test_invalid_inputs_raise_valueerror(role, status, page, action):
    with pytest.raises(ValueError):
        handle(stub_exporter, role, status, page, action)
    assert CALLS == []  # validation happens before any processing
