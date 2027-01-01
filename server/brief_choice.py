"""Versioned clarification contract for new browser tasks."""
from itertools import combinations
import re
from decimal import Decimal, InvalidOperation

from .brief_limits import selected as original


def option(o, size, text):
    if not isinstance(o, dict):
        raise ValueError("option must be a dict")
    allowed = {"check", "answer", "tradeoff", "goal", "replaces"}
    unknown = set(o) - allowed
    if unknown:
        raise ValueError("unknown keys: " + ", ".join(sorted(unknown)))
    for key in ("check", "answer", "tradeoff"):
        if key not in o or not isinstance(o[key], str):
            raise ValueError("'%s' is required and must be a string" % key)
    result = {key: text(o[key]) for key in ("check", "answer", "tradeoff")}
    if "goal" in o:
        goal = o["goal"]
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("'goal' must be a non-empty string")
        if "?" in goal:
            raise ValueError("'goal' must be a decided feature title without questions")
        result["goal"] = text(goal)
    if "replaces" in o:
        replaces = o["replaces"]
        if not isinstance(replaces, list):
            raise ValueError("'replaces' must be a list")
        if any(type(i) is not int for i in replaces):
            raise ValueError("'replaces' must contain exact ints only")
        if len(set(replaces)) != len(replaces) or replaces != sorted(replaces):
            raise ValueError("'replaces' must be sorted and unique")
        if any(i < 1 or i > size for i in replaces):
            raise ValueError("'replaces' indexes must be 1-based and within 1..%d" % size)
        result["replaces"] = replaces
    return result


def modern(v):
    return (
        isinstance(v, dict)
        and isinstance(v.get("design"), dict)
        and v["design"].get("protocol") == "scoped-v3"
    )


PLANNING = (
    " Supply the two additional keys for every option. "
    "'goal' is a concise, decided feature title stated as a plain statement, never a question. "
    "'replaces' is a sorted list of unique 1-based indexes of the base check numbers whose behavior this option substitutes; "
    "mark every index where behavior is substituted. "
    "Write the check, answer, and tradeoff strings as mutually consistent observable requirements that are common to both choices, "
    "plus one complete option-specific rule per option so each choice is fully determined on its own. "
    "Prefer genuinely shared checks that would hold under either choice, and keep the shared requirements free of any leakage of either answer. "
    "Do not include examples."
)


def valid_design(design):
    keys = set(design)
    if keys == {"meta", "raw", "plan"}:
        return True
    return (
        keys == {"meta", "raw", "plan", "protocol"}
        and design["protocol"] == "scoped-v3"
    )


def all_slots(plan, check, decision, amendment, original):
    p = dict(plan, checks=[check] + plan['checks'][1:])
    result = original(p, list(range(1, len(plan['checks']))), decision, amendment)
    return dict(result, checks=result['checks'][1:], out_of_scope=list(plan['out_of_scope']))


def apply_change(plan, excluded, decision, amendment, original, replaced):
    if not isinstance(plan, dict):
        raise TypeError("plan must be a dict")
    checks = plan.get("checks")
    if not isinstance(checks, list) or any(not isinstance(c, str) for c in checks):
        raise TypeError("plan['checks'] must be a list of strings")
    n = len(checks)
    manual = set(excluded)
    repl = set(replaced)

    if repl and repl == set(range(n)):
        # The selected option legitimately replaces every base check: rebuild
        # the base from the option's own check, still through original.
        opt = plan['question']['options'][decision]
        if opt is None or not isinstance(opt.get("check"), str):
            raise ValueError("a selected option with a 'check' is required")
        check = opt["check"]
        return all_slots(plan, check, decision, amendment, original)

    return original(plan, sorted(manual | repl), decision, amendment)


_NEG = {"not", "no", "never", "neither", "nor", "without", "hardly"}

_CHANGE = {
    "change", "changes", "changed", "changing",
    "increase", "increases", "increased", "increasing",
    "decrease", "decreases", "decreased", "decreasing",
    "differ", "differs", "differed", "differing",
    "difference", "differences", "different",
    "vary", "varies", "varied", "varying", "variation", "variations",
}

_SAME = {
    "same", "unchanged", "constant", "constantly",
    "stay", "stays", "stayed", "staying",
    "remain", "remains", "remained", "remaining",
    "equal", "equals", "identical", "invariant", "unaltered", "stable",
}

_RELOAD = {
    "reload", "reloads", "reloaded", "reloading",
    "refresh", "refreshes", "refreshed", "refreshing",
    "restart", "restarts", "restarted", "restarting",
    "reboot", "reboots", "rebooted", "rebooting",
    "reopen", "reopens", "reopened", "reopening",
    "persist", "persists", "persisted", "persistence", "persistent",
    "survive", "survives", "survived", "surviving",
}

_SWITCH = {
    "switch", "switches", "switched", "switching",
    "select", "selects", "selected", "selecting",
    "choose", "chooses", "chose", "chosen", "choosing",
    "pick", "picks", "picked", "picking",
    "migrate", "migrates", "migrated", "migrating",
    "upgrade", "upgrades", "upgraded", "upgrading",
    "downgrade", "downgrades", "downgraded", "downgrading",
    "toggle", "toggles", "toggled", "toggling",
}

_STOP = set("""
    a an the and or but if then than that this these those there here
    when whenever where wherever while after before during once until
    for from to of in on at by with into onto upon about as per via vs versus
    is are was were be been being am do does did done doing
    have has had having must should shall will would can could may might
    need needs needed require requires required
    it its itself he she they them their theirs his her hers
    we us our ours you your yours i me my mine
    only also just still even very more most much many any all each every
    some such what which who whom whose how why whether both either
    other another others again further ca wo
""".split())

_VERBS = {
    "show", "shows", "showed", "showing",
    "display", "displays", "displayed", "displaying",
    "keep", "keeps", "kept", "keeping",
    "let", "lets", "make", "makes", "made", "making",
    "get", "gets", "got", "getting", "set", "sets", "setting",
    "ensure", "ensures", "ensured", "mean", "means", "meant",
    "indicate", "indicates", "indicated", "reflect", "reflects", "reflected",
    "represent", "represents", "represented",
    "match", "matches", "matched",
    "look", "looks", "looked", "seem", "seems", "seemed",
    "become", "becomes", "became", "becoming",
}


def _tokens(text):
    t = str(text).lower().replace("\u2019", "'")
    t = t.replace("n't", " not").replace("cannot", "can not")
    t = re.sub(r"'", "", t)
    return re.findall(r"[a-z0-9]+", t)


def _polarity(toks):
    change = same = 0
    for i, w in enumerate(toks):
        negated = any(p in _NEG for p in toks[max(0, i - 3):i])
        if w in _CHANGE:
            if negated:
                same += 1
            else:
                change += 1
        elif w in _SAME:
            if negated:
                change += 1
            else:
                same += 1
    if change > same:
        return "change"
    if same > change:
        return "same"
    return None


def _event(toks):
    # Reload/persistence is its own event; anything else (including an
    # explicit switch/select or no event word) is the primary change event.
    if any(w in _RELOAD for w in toks):
        return "reload"
    return "switch"


def _subject(toks):
    skip = _STOP | _NEG | _CHANGE | _SAME | _RELOAD | _SWITCH | _VERBS
    out = set()
    for w in toks:
        if w in skip or len(w) < 2 or any(ch.isdigit() for ch in w):
            continue
        out.add(w)
    return out


def _predicate_conflict(a, b):
    ta, tb = _tokens(a), _tokens(b)
    pa, pb = _polarity(ta), _polarity(tb)
    if pa is None or pb is None or pa == pb:
        return False
    if _event(ta) != _event(tb):
        return False
    sa, sb = _subject(ta), _subject(tb)
    return bool(sa) and bool(sb) and not sa.isdisjoint(sb)


_NUM = r'\d+(?:\.\d+)?'

# Whitelisted "single exact answer" frames; anything else is skipped.
_LITERAL_FRAMES = (
    ('eq', re.compile(
        r'^\s*([A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*)\s*==\s*(' + _NUM + r')\s*\.?\s*$')),
    ('must_show', re.compile(
        r'^\s*(.+?)\s+must\s+show\s+(' + _NUM + r')\s*\.?\s*$', re.IGNORECASE)),
    ('display_quantity', re.compile(
        r'^\s*display\s+(' + _NUM + r')\s+([A-Za-z]+\b.*?)\s*\.?\s*$', re.IGNORECASE)),
)

# Range / approximation / comparison wording: never treat as an exact literal.
_AMBIGUOUS = re.compile(
    r'[<>~≈≥≤!]'
    r'|\d\s*-\s*\d'
    r'|\b(?:between|than|least|most|approx(?:ximately)?|about|around|roughly|'
    r'minimum|maximum|min|max|range|from|to|plus|or\s+more|or\s+less)\b',
    re.IGNORECASE,
)


def _norm(text):
    return ' '.join(text.lower().split())


def _test_literal(s):
    """Return (context_key, Decimal value) if s states exactly one numeric answer.

    context_key captures the frame plus subject/action context (including any
    trailing clause). Returns None for ranges, multiple numbers, quantity
    inputs, or any uncertain wording, so callers stay conservative.
    """
    if not isinstance(s, str):
        return None
    if _AMBIGUOUS.search(s):
        return None
    if len(re.findall(_NUM, s)) != 1:
        return None
    for frame, pattern in _LITERAL_FRAMES:
        m = pattern.match(s)
        if not m:
            continue
        if frame == 'display_quantity':
            value_raw, context = m.group(1), (frame, _norm(m.group(2)))
        else:
            value_raw, context = m.group(2), (frame, _norm(m.group(1)))
        try:
            return (context, Decimal(value_raw))
        except InvalidOperation:
            return None
    return None


def _conflict(a, b):
    ta = _test_literal(a)
    tb = _test_literal(b)
    if ta is not None and tb is not None and ta[0] == tb[0] and ta[1] != tb[1]:
        return True
    return _predicate_conflict(a, b)


def resolve(plan, decision, excluded, amendment, original):
    q = plan.get('question')
    if q:
        if isinstance(decision, bool) or not isinstance(decision, int) or decision not in (0, 1):
            raise ValueError('decision must be a strict int 0 or 1')
        opt = q['options'][decision]
    else:
        opt = {}
    replaced = [i - 1 for i in opt.get('replaces', [])]
    n = len(plan['checks'])
    if not isinstance(excluded, list):
        raise ValueError('excluded must be a list')
    if any(isinstance(e, bool) or not isinstance(e, int) for e in excluded):
        raise ValueError('excluded must contain only strict ints, never bools')
    if len(set(excluded)) != len(excluded) or excluded != sorted(excluded):
        raise ValueError('excluded must be sorted unique ints')
    if any(not 0 <= e < n for e in excluded):
        raise ValueError('excluded must be ints in 0..len(plan["checks"])-1')
    result = apply_change(plan, excluded, decision, amendment, original, replaced)
    if replaced:
        texts = set()
        for i in replaced:
            c = plan['checks'][i]
            texts.add(str(c).strip())
            if isinstance(c, dict):
                texts.update(str(v).strip() for v in c.values() if isinstance(v, str))
        out_of_scope = result.get('out_of_scope')
        if isinstance(out_of_scope, list):
            result['out_of_scope'] = [
                line for line in out_of_scope
                if not (isinstance(line, str) and line.startswith('Deferred:')
                        and line.split(':', 1)[1].strip() in texts)
            ]
    result['replaced'] = sorted(replaced)
    if q:
        result['goal'] = opt.get('goal') or opt['answer']
    for a, b in combinations(result['checks'], 2):
        if _conflict(a, b):
            raise ValueError('Conflicting requirements. Defer the conflicting shared check or revise the additional check.')
    return result


def preview(v):
    plan = v['design']['plan']
    q = plan.get('question')
    scopes = []
    for i in (range(len(q['options'])) if q else [None]):
        try:
            scopes.append(resolve(plan, i, v.get('excluded', []), v.get('amendment', ''), original))
        except ValueError as e:
            scopes.append({'error': str(e)})
    return scopes
