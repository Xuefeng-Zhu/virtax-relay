import re

from . import catalog_source as cs
from . import journey_source as src


def field(v):
    s = v["snapshot"]
    if not isinstance(s, dict) or not isinstance(s.get("fields"), list):
        raise ValueError("snapshot")
    for f in s["fields"]:
        if f["id"] == v.get("field_id"):
            return f
    raise ValueError("field_id")


def validate_spec(v):
    if type(v) is not dict or type(v.get("snapshot")) is not dict:
        raise ValueError("snapshot")
    s = v["snapshot"]
    if s.get("schema") != "journey/1":
        raise ValueError("schema")
    src.validate(s)
    f = field(v)
    if type(v.get("source_ref")) is not str or v["source_ref"] != cs.digest(s):
        raise ValueError("source_ref")
    if type(v.get("number")) is not int or v["number"] < 1:
        raise ValueError("number")
    if v.get("blueprint") != "github_form" or type(v.get("field_id")) is not str:
        raise ValueError("blueprint")
    if type(v.get("repair")) is not bool:
        raise ValueError("repair")
    brief = v.get("brief")
    if type(brief) is not str or not 12 <= len(brief) <= 450:
        raise ValueError("brief")
    if cs._SECRET_RE.search(brief) or re.search(
        r"[\x00-\x1f\x7f-\x9f]|[a-z][a-z0-9+.-]*://|www\.", brief, re.I
    ):
        raise ValueError("brief")
    j = v.get("journey")
    if (
        type(j) is not dict
        or set(j) != {"rule", "limit", "required"}
        or type(j["rule"]) is not str
        or type(j["limit"]) is not int
        or type(j["required"]) is not bool
    ):
        raise ValueError("journey")
    rule, limit = j["rule"], j["limit"]
    kind = f["kind"]
    numeric = kind == "number"
    ok = (
        (rule in ("min", "max") and 1 <= limit <= 1000)
        if numeric
        else (
            kind in ("text", "textarea", "search", "tel")
            and rule in ("minlength", "maxlength")
            and 2 <= limit <= 40
        )
    )
    if not ok:
        raise ValueError("rule")
    if any(k in f["attrs"] and k != rule for k in ("min", "max", "minlength", "maxlength")):
        raise ValueError("conflicting limit")
    want, got = examples(v), v.get("examples")
    if type(got) is not list or len(got) != len(want):
        raise ValueError("examples")
    for a, b in zip(got, want):
        if (
            type(a) is not dict
            or set(a) != {"input", "expected"}
            or type(a["input"]) is not str
            or type(a["expected"]) is not int
            or a["input"] != b["input"]
            or a["expected"] != b["expected"]
        ):
            raise ValueError("examples")


def examples(v):
    j = v["journey"]
    n = j["limit"]
    numeric = field(v)["kind"] == "number"
    if type(n) is not int or not 1 <= n <= 1000 or not (numeric or 2 <= n <= 40):
        raise ValueError("limit")
    values = [
        "",
        str(n - 1) if numeric else "x" * (n - 1),
        str(n) if numeric else "x" * n,
        str(n + 1) if numeric else "x" * (n + 1),
    ]
    return [{"input": x, "expected": int(expected(v, x))} for x in values]


def expected(v, value):
    if type(value) is not str:
        raise ValueError("unsafe input")
    kind = field(v)["kind"]
    numeric = kind == "number"
    if numeric:
        if value and (not re.fullmatch(r"0|[1-9][0-9]{0,3}", value) or int(value) > 1200):
            raise ValueError("unsafe input")
    elif kind in ("text", "textarea", "search", "tel"):
        if not re.fullmatch(r"[a-zA-Z ]{0,54}", value):
            raise ValueError("unsafe input")
    else:
        raise ValueError("kind")
    j = v["journey"]
    if not value:
        return not j["required"]
    if numeric and j["rule"] in ("min", "max"):
        n = int(value)
        return n >= j["limit"] if j["rule"] == "min" else n <= j["limit"]
    if j["rule"] == "minlength":
        return len(value) >= j["limit"]
    if j["rule"] == "maxlength":
        return len(value) <= j["limit"]
    raise ValueError("rule")


_RULES = {"minlength", "maxlength", "min", "max"}
_ATTR = re.compile(r"([^\s/>= \"']+)(?:\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>/]*))?")


def _tokens(tag):
    """Quote-aware attribute tokenizer. Values are consumed whole, so quoted
    'required'/'min' text inside placeholder/id/etc is never seen as a name."""
    head = re.match(r"<[^\s/>]+", tag).end()
    close = tag.rindex(">")
    pos, attrs = head, []
    while pos < close:
        ws = re.match(r"\s+", tag[pos:close])
        if not ws:
            break
        start = pos + ws.end()
        if start >= close or tag[start] in "/>":
            break
        m = _ATTR.match(tag, start, close)
        if m is None:
            break
        attrs.append(
            {
                "name": m.group(1),
                "value": m.group(2),
                "span": (pos, m.end()),
                "name_end": start + len(m.group(1)),
                "value_span": (m.start(2), m.end(2)) if m.group(2) is not None else None,
            }
        )
        pos = m.end()
    return head, attrs, close


def _edit(tag, name, value):
    """value: None removes the attribute, True adds it bare, str sets it."""
    head, attrs, close = _tokens(tag)
    for a in attrs:
        if a["name"].lower() == name:
            if value is None:
                s, e = a["span"]
                return tag[:s] + tag[e:]
            if value is True:
                return tag
            if a["value_span"] is None:
                e = a["name_end"]
                return tag[:e] + '="' + value + '"' + tag[e:]
            s, e = a["value_span"]
            q = a["value"][0] if a["value"][:1] in ('"', "'") else '"'
            return tag[:s] + q + value + q + tag[e:]
    if value is None:
        return tag
    at = attrs[-1]["span"][1] if attrs else head
    add = " " + name if value is True else ' %s="%s"' % (name, value)
    return tag[:at] + add + tag[at:]


def patch(v, proposal):
    if set(proposal) != {"rule", "limit", "required"}:
        raise ValueError("proposal must be exactly {rule, limit, required}")
    rule = proposal["rule"]
    limit = proposal["limit"]
    required = proposal["required"]
    if rule != v["journey"]["rule"]:
        raise ValueError("rule does not match the journey rule")
    if type(limit) is not int:
        raise ValueError("limit must be an integer")
    if type(required) is not bool:
        raise ValueError("required must be a boolean")
    bounds = {
        "min": (1, 1000),
        "max": (1, 1000),
        "minlength": (2, 40),
        "maxlength": (2, 40),
    }
    if rule not in bounds:
        raise ValueError("invalid rule")
    low, high = bounds[rule]
    if not low <= limit <= high:
        raise ValueError("limit out of bounds")
    if rule not in _RULES:
        raise ValueError("unsupported rule: %r" % (rule,))
    f = field(v)
    text, tag, start = v["snapshot"]["text"], f["tag"], f["start"]
    if text[start : start + len(tag)] != tag:
        raise ValueError("field tag does not match snapshot at start offset")
    new_tag = _edit(tag, rule, str(proposal["limit"]))
    new_tag = _edit(new_tag, "required", True if proposal["required"] else None)
    if new_tag == tag:
        raise ValueError("proposal produces no change")
    new_text = text[:start] + new_tag + text[start + len(tag) :]
    parsed = src.parse(new_text)
    fields = parsed["fields"] if isinstance(parsed, dict) else parsed
    other = next((x for x in fields if x["id"] == f["id"]), None)
    if other is None:
        raise ValueError("field %r missing after parse" % (f["id"],))
    if other["attrs"].get(rule) != str(proposal["limit"]):
        raise ValueError("limit verification failed for field %r" % (f["id"],))
    if bool(other["required"]) != bool(proposal["required"]):
        raise ValueError("required verification failed for field %r" % (f["id"],))
    return new_text


_PATTERNS = [
    (r"at\s+least\s+(\d+)", "min"),
    (r"minimum(?:\s+length)?(?:\s+of)?\s+(\d+)", "min"),
    (r"no\s+more\s+than\s+(\d+)", "max"),
    (r"at\s+most\s+(\d+)", "max"),
    (r"up\s+to\s+(\d+)", "max"),
    (r"limit(?:ed)?(?:\s+to)?\s+(\d+)", "max"),
    (r"最多\s*(\d+)", "max"),
    (r"至多\s*(\d+)", "max"),
    (r"不超过\s*(\d+)", "max"),
    (r"至少\s*(\d+)", "min"),
    (r"最少\s*(\d+)", "min"),
    (r"不少于\s*(\d+)", "min"),
]


def clarify(target: dict, brief: str) -> dict:
    kind = target.get("kind", "text")
    label = target.get("label") or kind
    text = brief or ""
    rule, limit, _matched = "none", None, ""
    for pattern, sense in _PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            rule, limit, _matched = sense, int(m.group(1)), m.group(0)
            break
    if kind == "number":
        rule = "max" if rule == "max" else "min"
    else:
        rule = "maxlength" if rule == "max" else "minlength"
    label = str(target["label"]).strip().rstrip(":").strip()
    question = f"Can customers leave \u201c{label}\u201d blank?"
    if target["required"]:
        why = "Currently required. Making it optional will allow blank submissions."
    else:
        why = "Currently optional. Requiring an entry will block blank submissions."
    return {"question": question, "why": why, "rule": rule, "limit": limit}
