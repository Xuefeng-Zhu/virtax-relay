import re

import pytest

from server.flow_browser import Browser

PAGE = ("<!doctype html><html><head><meta charset='utf-8'>"
        "<style>%s</style></head><body>%s</body></html>")

TWO_GROUPS = """
<section aria-label="fruits">
  <header><h2>Fruits</h2><span>8</span></header>
  <div>
    <div><h3>Apple</h3><p>crisp and sweet</p><button type="button">Buy</button></div>
    <div><h3>Banana</h3><p>soft and yellow</p></div>
  </div>
</section>
<section aria-label="tools">
  <header><h2>Tools</h2><output>3</output></header>
  <ul>
    <li><h3>Hammer</h3><p>steel head</p></li>
    <li><h3>Nail</h3><p>sharp point</p></li>
  </ul>
</section>
"""


def row_texts(area):
    out = []
    for row in area.get("rows", []):
        if isinstance(row, (list, tuple)):
            out.append(" ".join(str(c) for c in row))
        else:
            out.append(str(row))
    return out


def find_group(areas, name, count):
    pat = re.compile(r"^%s\s+%s$" % (re.escape(name), re.escape(count)))
    for area in areas:
        if area.get("name") == name and any(pat.match(t) for t in row_texts(area)):
            return area
    return None


def load_areas(tmp_path, body, css=""):
    root = tmp_path / "site"
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(PAGE % (css, body), encoding="utf-8")
    with Browser(root, tmp_path / "shots") as b:
        return b.frames[0]["areas"]


def test_group_scopes_titles_and_preserves_displayed_count(tmp_path):
    areas = load_areas(tmp_path, TWO_GROUPS)
    fruits = find_group(areas, "Fruits", "8")
    assert fruits is not None
    frows = row_texts(fruits)
    assert re.match(r"^Fruits\s+8$", frows[0])
    assert "Apple" in frows and "Banana" in frows
    assert frows.index("Apple") < frows.index("Banana")
    assert not any(re.match(r"^Fruits\s+2$", t) for t in frows)
    for leaked in ("crisp", "soft", "Buy", "Hammer", "Nail", "steel", "sharp"):
        assert not any(leaked in t for t in frows), leaked
    tools = find_group(areas, "Tools", "3")
    assert tools is not None
    trows = row_texts(tools)
    assert re.match(r"^Tools\s+3$", trows[0])
    assert "Hammer" in trows and "Nail" in trows
    assert trows.index("Hammer") < trows.index("Nail")
    assert not any("Apple" in t or "Banana" in t for t in trows)
    names = {a.get("name") for a in areas}
    assert {"Apple", "Banana", "Hammer", "Nail"} <= names
    assert "Buy" not in names


def test_missing_heading_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div>
        <div><p>no title</p></div>
        <div><h3>Banana</h3></div>
      </div>
    </section>
    """
    assert find_group(load_areas(tmp_path, body), "Fruits", "8") is None


def test_duplicate_heading_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div>
        <div><h3>Apple</h3></div>
        <div><h3>Apple</h3></div>
      </div>
    </section>
    """
    assert find_group(load_areas(tmp_path, body), "Fruits", "8") is None


def test_hidden_title_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div>
        <div><h3 style="display:none">Apple</h3><p>body</p></div>
        <div><h3>Banana</h3></div>
      </div>
    </section>
    """
    assert find_group(load_areas(tmp_path, body), "Fruits", "8") is None


def test_different_depth_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div>
        <div><div><h3>Apple</h3></div></div>
        <div><h3>Banana</h3></div>
      </div>
    </section>
    """
    assert find_group(load_areas(tmp_path, body), "Fruits", "8") is None


def test_reversed_visual_order_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div class="rev">
        <div><h3>Apple</h3></div>
        <div><h3>Banana</h3></div>
      </div>
    </section>
    """
    css = ".rev{display:flex;flex-direction:column-reverse;}"
    assert find_group(load_areas(tmp_path, body, css), "Fruits", "8") is None


def test_two_independent_lists_rejected(tmp_path):
    body = """
    <section>
      <header><h2>Fruits</h2><span>8</span></header>
      <div><div><h3>Apple</h3></div></div>
      <div><div><h3>Banana</h3></div></div>
    </section>
    """
    assert find_group(load_areas(tmp_path, body), "Fruits", "8") is None


@pytest.mark.parametrize('item', [
    pytest.param('<div><h4>Item</h4><span>x</span></div>', id='mismatched-heading-h4'),
    pytest.param('<div><span>5</span><h3>Item</h3></div>', id='preceding-field-before-title'),
    pytest.param('<div>loose text<h3>Item</h3></div>', id='meaningful-direct-text'),
    pytest.param('<div aria-label="Item"><h3>Item</h3></div>', id='aria-labelled-item'),
    pytest.param('<div><h3>Item</h3><span role="heading">Sub</span></div>', id='nested-role-heading'),
])
def test_anomaly_returns_none(tmp_path, item):
    body = (
        '<section><header><h2>Supplies</h2><span>5</span></header>'
        + '<div>' + item + '</div>'
        + '</section>'
    )
    areas = load_areas(tmp_path, body)
    assert find_group(areas, 'Supplies', '5') is None
