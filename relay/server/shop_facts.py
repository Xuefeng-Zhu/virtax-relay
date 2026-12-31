import base64
import hashlib
import re


def check_trace(frames, choices):
    def fail(m):
        raise ValueError(m)

    if not isinstance(frames, list) or len(frames) != 8:
        fail("need exactly 8 frames")
    c = choices
    if not isinstance(c, dict) or set(c) != {"link", "item", "first", "second", "cart"}:
        fail("bad choices")
    link, item, first, second, cart = (c[k] for k in ("link", "item", "first", "second", "cart"))
    if not all(
        isinstance(v, int) and not isinstance(v, bool) for v in (link, first, second, cart)
    ) or not isinstance(item, str):
        fail("bad choice types")
    if not (1 <= first < 10 and 1 <= second <= 10 and first + second > 10):
        fail("bad quantities")
    for i, f in enumerate(frames):
        if not isinstance(f, dict) or f.get("seq") != i:
            fail("bad seq")
        try:
            raw = base64.b64decode(f.get("png") or "", validate=True)
        except Exception:
            fail("bad png base64")
        from .shop_seal import check_png

        check_png(raw)
        if not raw.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(raw).hexdigest() != f.get(
            "sha256"
        ):
            fail("bad png")
        if f.get("errors") != [] or f.get("error") != "":
            fail("non-empty errors")
        if not isinstance(f.get("url"), str) or not f["url"].startswith("/shopfront-next/"):
            fail("bad url")
    us = [f["url"] for f in frames]
    if len(set(us[1:6])) != 1 or not re.fullmatch(r"/shopfront-next/products/.+/", us[1]):
        fail("bad product urls")
    if us[6:] != ["/shopfront-next/cart/"] * 2:
        fail("bad cart urls")

    def ctl(fi, cid, name=None, pat=None):
        cs = frames[fi].get("controls")
        if not isinstance(cs, list):
            fail("missing controls")
        for x in cs:
            if isinstance(x, dict) and x.get("id") == cid:
                if x.get("disabled"):
                    fail("disabled control")
                n = x.get("name")
                if name is not None and n != name:
                    fail("wrong control name")
                if pat and not (isinstance(n, str) and re.fullmatch(pat, n)):
                    fail("wrong control name")
                return
        fail("unknown control")

    def act(i):
        a = frames[i].get("action")
        if not isinstance(a, list) or not a:
            fail("bad action")
        return a

    acts = [act(i) for i in range(8)]
    if acts[0] != ["start"] or acts[1] != ["click", link] or acts[7] != ["reload"]:
        fail("bad actions")
    Q = (
        acts[2][1]
        if len(acts[2]) == 3 and acts[2][0] == "select" and acts[2][2] == str(first)
        else fail("bad action 2")
    )
    A = acts[3][1] if len(acts[3]) == 2 and acts[3][0] == "click" else fail("bad action 3")
    if acts[4] != ["select", Q, str(second)] or acts[5] != ["click", A] or acts[6] != ["click", cart]:
        fail("bad actions")
    ctl(0, link, name=item)
    ctl(1, Q, name="Quantity")
    ctl(2, A, name="Add %s to cart" % item)
    ctl(3, Q, name="Quantity")
    ctl(4, A, name="Add %s to cart" % item)
    ctl(5, cart, pat=r"Cart, [0-9]+ items?")


def facts(frames, choices):
    import re
    from decimal import Decimal

    check_trace(frames, choices)
    first, second, item = choices["first"], choices["second"], choices["item"]
    rows = []

    def add(label, expected, actual):
        e, a = str(expected), str(actual)
        rows.append({"input": label, "expected": e, "actual": a, "passed": e == a})

    def text(f):
        return frames[f].get("text") if 0 <= f < len(frames) else None

    def find(f, name=None, pat=None):
        for c in (frames[f].get("controls") or []) if 0 <= f < len(frames) else []:
            n = str(c.get("name", ""))
            if name and n == name:
                return c.get("value")
            m = re.fullmatch(pat, n) if pat else None
            if m:
                return m.group(1)
        return None

    m = re.search(r"\$([\d,]+(?:\.\d{1,2})?)", text(1) or "")
    unit = Decimal(m.group(1).replace(",", "")) if m else None
    if not unit:
        raise ValueError("missing unit price")
    subtotal = f"${unit * first:,.2f}"
    names = {3: "First add", 5: "Second add", 6: "Cart", 7: "Reload"}
    for f, exp in ((3, first), (5, second)):
        add(f"{names[f]} quantity", exp, find(f, "Quantity") or "MISSING")
    for f, exp in ((3, "yes"), (5, "no")):
        t = text(f)
        add(
            f"{names[f]} 'Added ✓'", exp, "MISSING" if t is None else ("yes" if "Added ✓" in t else "no")
        )
    for label, pat in (("max 10", r"\bmax 10\b"), ("remaining", rf"\b{10 - first} remaining\b")):
        t = text(5)
        add(
            f"Second add · {label}",
            "yes",
            "MISSING" if t is None else ("yes" if re.search(pat, t, re.I) else "no"),
        )
    for f in (3, 5, 6, 7):
        add(f"{names[f]} cart count", first, find(f, pat=r"Cart, ([0-9]+) items?") or "MISSING")
    for f in (6, 7):
        t = text(f)
        add(f"{names[f]} item", "yes", "MISSING" if t is None else ("yes" if item in t else "no"))
        sm = re.search(r"Subtotal\n(\$[^\n]*)\nShipping", t or "")
        add(f"{names[f]} subtotal", subtotal, sm.group(1) if sm else "MISSING")
    return rows
