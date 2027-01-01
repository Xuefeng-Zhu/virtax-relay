import csv
import io

from server.order_app import all_matches, page_only

HEADER = ["Order ID", "Customer", "City", "Status", "Total", "Items"]
ROWS = [
    {
        "id": 1,
        "customer": 'Ali, "The Boss"',
        "city": "Beijing",
        "status": "shipped",
        "total": "10.50",
        "items": 2,
    },
    {"id": 2, "customer": "Zoë", "city": "上海", "status": "pending", "total": "0.00", "items": 1},
    {"id": 3, "customer": "Bob", "city": "Paris", "status": "shipped", "total": "99.99", "items": 5},
]


def make_rows(data):
    def rows(db, status, page=None):
        matched = [r for r in data if r["status"] == status]
        return matched if page is None else matched[(page - 1) * 2 : page * 2]

    return rows


def parse(text):
    assert text.endswith("\r\n") and not text.startswith("﻿")
    return list(csv.reader(io.StringIO(text)))


def test_columns_and_format():
    for mod in (page_only, all_matches):
        assert parse(mod.export_csv(None, make_rows(ROWS), "shipped", 1))[0] == HEADER


def test_page_only_current_page():
    rows = parse(page_only.export_csv(None, make_rows(ROWS), "shipped", 1))
    assert [r[0] for r in rows[1:]] == ["1", "3"]
    assert parse(page_only.export_csv(None, make_rows(ROWS), "shipped", 2)) == [HEADER]


def test_all_matches_ignores_page():
    for page in (1, 2, 99):
        rows = parse(all_matches.export_csv(None, make_rows(ROWS), "shipped", page))
        assert [r[0] for r in rows[1:]] == ["1", "3"]


def test_special_chars_roundtrip():
    rows = parse(page_only.export_csv(None, make_rows(ROWS), "pending", 1))
    assert rows[1] == ["2", "Zoë", "上海", "pending", "0.00", "1"]
    rows = parse(all_matches.export_csv(None, make_rows(ROWS), "shipped", None))
    assert rows[1][1] == 'Ali, "The Boss"'


def test_no_results_header_only():
    for mod in (page_only, all_matches):
        assert parse(mod.export_csv(None, make_rows(ROWS), "cancelled", 1)) == [HEADER]
        assert parse(mod.export_csv(None, make_rows([]), "shipped", None)) == [HEADER]
