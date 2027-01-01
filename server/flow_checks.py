MAX_TEXT = 200


def _collapse(s):
    return " ".join(s.split())


def _text(s, short=False):
    return type(s) is str and bool(s.strip()) and (not short or len(s) <= MAX_TEXT)


def _validate_frames(frames):
    if type(frames) is not list:
        raise ValueError("frames must be a list")
    for i, f in enumerate(frames):
        if type(f) is not dict:
            raise ValueError("invalid frame")
        seq = f.get("seq")
        if (
            type(seq) is not int
            or seq != i
            or type(f.get("text")) is not str
            or type(f.get("controls")) is not list
        ):
            raise ValueError("invalid frame")
    return frames


def _frame_at(frames, n):
    if type(n) is not int or not 0 <= n < len(frames):
        raise ValueError("frame out of range")
    return frames[n]


def _expected(c):
    if c["op"] == "contains":
        return f'contains "{c["value"]}"'
    if c["op"] == "absent":
        return f'absent "{c["value"]}"'
    return f'"{c["value"]}" before "{c.get("other", "")}"'


def rules(obj, frames):
    _validate_frames(frames)
    if type(obj) is not dict or set(obj) != {"finding", "impact", "criteria"}:
        raise ValueError("invalid diagnosis object")
    if not _text(obj["finding"]) or not _text(obj["impact"]):
        raise ValueError("invalid finding/impact")
    cs = obj["criteria"]
    if type(cs) is not list or not 2 <= len(cs) <= 8:
        raise ValueError("criteria must have 2..8 items")
    labels, tests = set(), set()
    for c in cs:
        if type(c) is not dict:
            raise ValueError("invalid criterion")
        op = c.get("op")
        if type(op) is not str or op not in {"contains", "absent", "before"}:
            raise ValueError("invalid op")
        keys = {"frame", "label", "op", "value"} | ({"other"} if op == "before" else set())
        if set(c) != keys and not (
            op != "before" and set(c) == keys | {"other"} and c["other"] in (None, "")
        ):
            raise ValueError("invalid criterion keys")
        frame, label, value = c["frame"], c["label"], c["value"]
        if type(frame) is not int or not 1 <= frame < len(frames):
            raise ValueError("invalid frame index")
        if not _text(label, True) or not _text(value, True):
            raise ValueError("invalid label/value")
        if op == "before":
            if not _text(c["other"], True):
                raise ValueError("invalid other")
            test = (frame, op, value, c["other"])
        else:
            test = (frame, op, value)
        if label in labels or test in tests:
            raise ValueError("duplicate test")
        labels.add(label)
        tests.add(test)
    return cs


def checks(criteria, frames):
    out = []
    for c in criteria:
        frame, label, op, value = c["frame"], c["label"], c["op"], c["value"]
        try:
            raw = _frame_at(frames, frame)["text"]
            if type(raw) is not str or not raw.strip():
                raise ValueError("bad text")
            text = _collapse(raw)
        except (ValueError, KeyError, TypeError, AttributeError):
            out.append(
                {
                    "input": label,
                    "expected": _expected(c),
                    "actual": "missing frame evidence",
                    "passed": False,
                    "frame": frame,
                }
            )
            continue
        if op == "contains":
            pos = text.find(value)
            passed = pos >= 0
            actual = f"found at index {pos}" if passed else "not found"
        elif op == "absent":
            pos = text.find(value)
            passed = pos < 0
            actual = "not found" if passed else f"found at index {pos}"
        else:
            other = c["other"]
            pv, po = text.find(value), text.find(other)
            passed = pv >= 0 and po >= 0 and pv < po
            if pv < 0 and po < 0:
                actual = "both missing"
            elif pv < 0:
                actual = f"value missing, other at index {po}"
            elif po < 0:
                actual = f"value at index {pv}, other missing"
            else:
                actual = f"value at index {pv}, other at index {po}"
        out.append(
            {
                "input": label,
                "expected": _expected(c),
                "actual": actual,
                "passed": passed,
                "frame": frame,
            }
        )
    return out


def verdict(obj, frames):
    _validate_frames(frames)
    if type(obj) is not dict or set(obj) != {"pass", "finding", "frames"}:
        raise ValueError("invalid verdict object")
    if type(obj["pass"]) is not bool or not _text(obj["finding"]):
        raise ValueError("invalid pass/finding")
    cited = obj["frames"]
    if type(cited) is not list or not cited:
        raise ValueError("invalid frames")
    for n in cited:
        if type(n) is not int or not 0 <= n < len(frames):
            raise ValueError("invalid cited frame")
    return obj
