"""Scope limits for QA brief planning: verifiable-check rules and scope selection."""

import re

__all__ = ["INSTRUCTIONS", "unsupported", "selected"]

INSTRUCTIONS = (
    "QA planning rules: every criterion must be concrete and verifiable using only visible text "
    "substrings or text order on the current page, after interactions limited to fill, click, "
    "enter, select, and reload, in just two rounds of 1 to 6 actions each. No extra journeys, no "
    "drag, no hover, no reordering via drag, and no visual, layout, URL, or source verification. "
    "Do not test actions the user did not ask for. Use at most 2 distinct examples and keep each "
    "check short, under 180 characters. If a criterion cannot be verified this way, put it in "
    "out_of_scope. Ask a single material user-visible choice only if the request is unclear."
)

_QUOTED_SPANS = re.compile(
    r"'[^'\n]*'"
    r"|\"[^\"\n]*\""
    r"|`[^`\n]*`"
    r"|“[^”\n]*”"
    r"|‘[^’\n]*’"
    r"|「[^」\n]*」"
    r"|『[^』\n]*』"
)

_I = re.IGNORECASE

_PATTERNS = (
    # drag & drop, drag-based reordering
    re.compile(r"\bdrag(?:s|ged|ging)?\b", _I),
    re.compile(r"拖拽|拖动|拖動|拖放|拖曳"),
    # hover
    re.compile(r"\bhover(?:s|ed|ing)?\b|\bmouse\s*over\b|\bmousing\s+over\b", _I),
    re.compile(r"悬停|懸停|悬浮|懸浮|划过|劃過"),
    # context menu / right click
    re.compile(r"\bcontext\s*menu\b|\bright[-\s]?click(?:s|ed|ing)?\b", _I),
    re.compile(r"右键|右鍵|上下文菜单|上下文選單|快捷菜单|快捷選單"),
    # keyboard shortcuts and raw key presses
    re.compile(
        r"\bkeyboard\b|\bshortcuts?\b|\bhotkeys?\b|\bkey\s*combinations?\b"
        r"|\bkeypress\b|\bkey\s+press(?:es|ed|ing)?\b",
        _I,
    ),
    re.compile(r"\b(?:ctrl|control|cmd|command|alt|option|shift)\s*\+", _I),
    re.compile(
        r"\bpress(?:es|ed|ing)?\s+(?:the\s+)?"
        r"(?:esc|escape|ctrl|control|alt|option|shift|cmd|command|tab|backspace)\b",
        _I,
    ),
    re.compile(r"快捷键|快捷鍵|组合键|組合鍵|键盘|鍵盤"),
    # scrolling (outside the allowed interactions)
    re.compile(r"\bscroll(?:s|ed|ing)?\b", _I),
    re.compile(r"滚动|滾動|卷轴|卷軸"),
    # external authentication
    re.compile(r"\b(?:oauth|sso|captcha|2fa)\b", _I),
    re.compile(r"\bsingle\s*sign[-\s]?on\b|\btwo[-\s]?factor\b|\bsocial\s+log(?:in|on)\b", _I),
    re.compile(r"\b(?:log|sign)\s*(?:in|on|up)\s+(?:with|via)\b", _I),
    re.compile(
        r"\b(?:external|third[-\s]?party)\s+"
        r"(?:auth(?:entication)?|log(?:in|on)|sign[-\s]?in)\b",
        _I,
    ),
    re.compile(
        r"第三方登[录錄陸]|扫码|掃碼|单点登[录錄陸]|單點登[录錄陸]"
        r"|外部认证|外部認證|外部登[录錄陸]|验证码|驗證碼"
    ),
    # remote backend / external services
    re.compile(r"\bback[-\s]?end\b|\bserver[-\s]?side\b", _I),
    re.compile(
        r"\b(?:remote|external)\s+"
        r"(?:back[-\s]?end|server|service|system|database|api)\b",
        _I,
    ),
    re.compile(
        r"\bapi\s+(?:call|request|endpoint)s?\b"
        r"|\b(?:call(?:s|ed|ing)?|via|through)\s+(?:the\s+)?api\b",
        _I,
    ),
    re.compile(r"远程|遠程|后端|後端|服务器|伺服器"),
    # appearance / image / visual verification
    re.compile(
        r"\b(?:visual(?:ly)?|appearance|screenshots?|pixels?|colou?rs?"
        r"|layout|fonts?|images?)\b",
        _I,
    ),
    re.compile(r"\blooks?\s+like\b|\blook\s+and\s+feel\b", _I),
    re.compile(
        r"外观|外觀|视觉|視覺|图片|圖片|图像|圖像|截图|截圖"
        r"|颜色|顏色|色彩|布局|佈局|字体|字體|像素|样式|樣式"
    ),
    # URL or page-source verification
    re.compile(r"\burls?\b", _I),
    re.compile(
        r"\bhtml\s+(?:source|code|markup)\b|\bsource\s+code\b"
        r"|\bpage\s+source\b|\bview\s+source\b",
        _I,
    ),
    re.compile(r"网址|網址|源代码|源代碼|源码|源碼"),
)


def unsupported(text: str) -> bool:
    """True when text plainly requires an unavailable interaction.

    Deterministic keyword detection for English and Chinese; quoted literal
    spans are ignored so plain visible-text and text-order checks pass.
    """
    if not isinstance(text, str):
        raise TypeError("unsupported() expects a str")
    cleaned = _QUOTED_SPANS.sub(" ", text)
    return any(pattern.search(cleaned) for pattern in _PATTERNS)


def selected(plan, excluded, decision, amendment):
    """Contract the plan, then move excluded base checks into out_of_scope.

    excluded must be a sorted, unique list of strict int zero-based indices
    into plan["checks"] (the base checks only); any invalid entry rejects
    the whole call. Only non-excluded checks are incorporated, excluded ones
    appear as 'Deferred: ..' in out_of_scope, and the decision and amendment
    checks are always retained. Any unsupported() check remaining in the
    returned scope raises ValueError. No input is mutated.
    """
    from .brief_plan import contract

    result = contract(plan, decision, amendment)

    if not isinstance(plan, dict) or not isinstance(plan.get("checks"), list):
        raise ValueError("plan must be a dict with a list of base checks")
    limit = len(plan["checks"])

    if not isinstance(excluded, list):
        raise ValueError("excluded must be a list of sorted unique int indices")
    excluded_set = set()
    previous = -1
    for index in excluded:
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("excluded indices must be strict ints")
        if index < 0 or index >= limit:
            raise ValueError("excluded index outside the base checks")
        if index <= previous:
            raise ValueError("excluded must be sorted and unique")
        excluded_set.add(index)
        previous = index

    if len(excluded_set) >= limit:
        raise ValueError("keep at least one original check")
    returned_checks = result["checks"]
    if not isinstance(returned_checks, list):
        raise ValueError("contract returned invalid checks")
    kept = [
        check
        for position, check in enumerate(returned_checks)
        if position >= limit or position not in excluded_set
    ]
    deferred = [
        "Deferred: " + returned_checks[position]
        for position in sorted(excluded_set)
        if position < len(returned_checks)
    ]

    for check in kept:
        if unsupported(check):
            raise ValueError("unsupported check remains in scope: %r" % (check,))

    out = dict(result)
    out["checks"] = kept
    out["out_of_scope"] = list(result.get("out_of_scope") or []) + deferred
    return out
