import pytest
from server.brief_evidence import _literal


def rows(*texts):
    return list(texts)

@pytest.mark.parametrize("texts,value,want_hits,want_actual", [
    (["Widget: 12"], "widget:12", True, "Widget: 12"), (["Bolts|24"], "bolts 24", True, "Bolts|24"),
    (["Bolt: 12"], "bolt:120", False, "Bolt: 12"),
    (["Items 12"], "Items 12", True, "Items 12"), (["Total Items 12"], "Items 12", False, None),
    (["Items 12", "Old Items 9"], "Items 12", True, "Items 12"), (["Old Items 9", "Items 12"], "Items 12", True, "Items 12"),
    (["Items | 12"], "Items 12", True, "Items | 12"), (["Total $1,234.56"], "Total $1,234.56", True, "Total $1,234.56"),
    (["Total $1,234.56"], "Total $1,234.55", False, "Total $1,234.56"), (["Total -$1,234.56"], "Total $1,234.56", False, "Total -$1,234.56"),
    (["Items 13"], "Items 12", False, "Items 13"), (["Stock 12"], "Items 12", False, None),
])
def test_literal(texts, value, want_hits, want_actual):
    hits, actual = _literal(rows(*texts), value)
    assert bool(hits) is want_hits
    assert actual == want_actual

@pytest.mark.parametrize("texts", [["Items 12", "Items 12"], ["Items 13", "Items 13"]])
def test_duplicate_label_rows_raise(texts):
    with pytest.raises(ValueError):
        _literal(rows(*texts), "Items 12")

def test_prose_phrase_single_row_passes():
    hits, actual = _literal(rows("He paid cash yesterday"), "paid cash")
    assert bool(hits) and actual == "He paid cash yesterday"

def test_prose_phrase_across_two_rows_raises():
    with pytest.raises(ValueError):
        _literal(rows("He paid cash", "She paid cash"), "paid cash")
