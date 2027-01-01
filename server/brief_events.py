import hashlib
import itertools
import re

from . import shop_seal

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CODING_TAGS = {"code", "correct", "code2", "correct2"}
_TURN_KEYS = {"role", "prompt", "raw", "meta"}

_A1 = [
    ("flow_phase", "baseline"),
    ("flow_phase", "explore"),
    ("flow_intent", "explore1"),
    ("flow_result", "explore1"),
    ("flow_intent", "explore2"),
    ("flow_result", "explore2"),
    ("flow_phase", "diagnose"),
    ("flow_intent", "diagnose"),
    ("flow_result", "diagnose"),
]


def _b_parts(sfx):
    head = [
        ("flow_phase", "repair" + sfx),
        ("flow_intent", "code" + sfx),
        ("flow_result", "code" + sfx),
        ("flow_phase", "guard" + sfx),
    ]
    opt = [
        ("flow_intent", "correct" + sfx),
        ("flow_result", "correct" + sfx),
        ("flow_phase", "recheck" + sfx),
    ]
    tail = [
        ("flow_phase", "rebuild" + sfx),
        ("flow_phase", "retest" + sfx),
        ("flow_intent", "judge" + sfx),
        ("flow_result", "judge" + sfx),
    ]
    return head, opt, tail


def diagnosis_variants(seqs):
    INSERT = [('flow_intent', 'rediagnose', 'A1'), ('flow_result', 'rediagnose', 'A1')]
    TRIGGER = ('flow_result', 'diagnose', 'A1')
    out = []
    for seq in seqs:
        tags = {tag for _, tag, _ in seq}
        intents = sum(1 for kind, _, _ in seq if kind == 'flow_intent')
        if 'replan1' in tags or 'replan2' in tags or intents >= 9:
            out.append(seq)
            continue
        new_seq = []
        inserted = False
        for item in seq:
            new_seq.append(item)
            if item == TRIGGER:
                new_seq.extend(INSERT)
                inserted = True
        out.append(new_seq if inserted else seq)
    return out


def _build_sequences():
    seqs = []
    h1, o1, t1 = _b_parts("")
    h2, o2, t2 = _b_parts("2")
    for use_o1, retry, use_o2 in itertools.product((False, True), repeat=3):
        if use_o2 and not retry:
            continue
        seq = [(k, tag, "A1") for k, tag in _A1]
        seq += [(k, tag, "B1") for k, tag in h1]
        if use_o1:
            seq += [(k, tag, "B1") for k, tag in o1]
        seq += [(k, tag, "B1") for k, tag in t1]
        last_b = "B1"
        if retry:
            seq.append(("flow_phase", "retry", "B1"))
            seq += [(k, tag, "B2") for k, tag in h2]
            if use_o2:
                seq += [(k, tag, "B2") for k, tag in o2]
            seq += [(k, tag, "B2") for k, tag in t2]
            last_b = "B2"
        seq.append(("flow_phase", "verify", last_b))
        seqs.append(seq)
    new_seqs = []
    for seq in seqs:
        base = list(seq)
        new_seqs.append(base)
        for i, ev in enumerate(base):
            if ev == ('flow_result', 'explore1', 'A1'):
                pair = [('flow_intent', 'replan1', 'A1'), ('flow_result', 'replan1', 'A1')]
            elif ev == ('flow_result', 'explore2', 'A1'):
                pair = [('flow_intent', 'replan2', 'A1'), ('flow_result', 'replan2', 'A1')]
            else:
                continue
            variant = base[:i + 1] + pair + base[i + 1:]
            if sum(1 for e in variant if e[0] == 'flow_intent' and str(e[1]).startswith('replan')) > 1:
                continue
            if sum(1 for e in variant if e[0] == 'flow_intent') > 9:
                continue
            new_seqs.append(variant)
    return new_seqs + [s for s in diagnosis_variants(new_seqs) if s not in new_seqs]


_SEQS = None


def _sequences():
    global _SEQS
    if _SEQS is None:
        _SEQS = _build_sequences()
    return _SEQS


def _role_for(tag):
    return "coding" if tag in _CODING_TAGS else "qa"


def _flow_events(v):
    return [
        {"kind": e["kind"], "detail": e}
        for e in v.get("events", [])
        if str(e.get("kind", "")).startswith("flow_")
    ]


def _detail_ok(ev, kind, tag, step, prev):
    d = ev.get("detail")
    if not isinstance(d, dict):
        return False
    if d.get("tag") != tag or d.get("step") != step:
        return False
    if kind == "flow_phase":
        if tag == "retry":
            prior = d.get("prior")
            if not isinstance(prior, dict):
                return False
            if d.get("prior_sha256") != shop_seal.seal(prior):
                return False
            attempt = prior.get("attempt")
            if not isinstance(attempt, dict) or attempt.get("passed") is not False:
                return False
        elif tag == "verify":
            rs = d.get("report_sha256")
            if not isinstance(rs, str) or not _HEX64.match(rs):
                return False
        return True
    if d.get("role") != _role_for(tag):
        return False
    if kind == "flow_intent":
        s = d.get("sha256")
        return isinstance(s, str) and bool(_HEX64.match(s))
    if kind == "flow_result":
        meta = d.get("meta")
        if not isinstance(meta, dict):
            return False
        cost = meta.get("cost_usd")
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost != 0:
            return False
        if not isinstance(d.get("answer"), str):
            return False
        if prev is None or prev.get("kind") != "flow_intent":
            return False
        pd = prev.get("detail")
        if not isinstance(pd, dict) or pd.get("tag") != tag:
            return False
        return meta.get("prompt_sha256") == pd.get("sha256")
    return False


def _matches(ev, entry, events, i):
    kind, tag, step = entry
    if ev.get("kind") != kind:
        return False
    prev = events[i - 1] if i else None
    return _detail_ok(ev, kind, tag, step, prev)


def _is_prefix(candidate):
    return any(
        len(candidate) <= len(seq)
        and all(_matches(candidate[i], seq[i], candidate, i) for i in range(len(candidate)))
        for seq in _sequences()
    )


def event(kind, detail, v):
    """Record an event; flow_* events must extend an exact valid prefix."""
    if not v.get("run_id"):
        raise ValueError("run_id required on v")
    rec = {"kind": kind, "detail": detail}
    if kind.startswith("flow_"):
        if not _is_prefix(_flow_events(v) + [rec]):
            raise ValueError("invalid flow event sequence")
    if not kind.startswith("flow_"):
        raise ValueError("invalid event kind")
    return rec


def reconcile(v, report):
    """Verify v holds exactly one complete valid flow and report matches it."""
    if not v.get("run_id"):
        raise ValueError("run_id required on v")
    events = _flow_events(v)
    if not any(
        len(events) == len(seq)
        and all(_matches(events[i], seq[i], events, i) for i in range(len(events)))
        for seq in _sequences()
    ):
        raise ValueError("flow events are not a complete valid sequence")
    if events[-1]["detail"].get("report_sha256") != shop_seal.seal(report):
        raise ValueError("report_sha256 does not match shop_seal.seal(report)")
    retry = next(
        (e for e in events if e["kind"] == "flow_phase" and e["detail"].get("tag") == "retry"),
        None,
    )
    prior = retry["detail"]["prior"] if retry else None
    if report.get("prior") != prior:
        raise ValueError("report prior mismatch")
    pairs = {}
    for i, e in enumerate(events):
        if e["kind"] == "flow_intent":
            pairs[e["detail"]["tag"]] = (e, events[i + 1])
    turns = report.get("turns")
    if not isinstance(turns, dict) or set(turns) != set(pairs):
        raise ValueError("report turns keys must exactly match recorded calls")
    for tag, (intent, result) in pairs.items():
        t = turns[tag]
        if not isinstance(t, dict) or set(t) != _TURN_KEYS:
            raise ValueError("turn %r must have exactly %s" % (tag, sorted(_TURN_KEYS)))
        di, dr = intent["detail"], result["detail"]
        if t["role"] != di.get("role") or t["role"] != dr.get("role"):
            raise ValueError("turn %r role mismatch" % tag)
        if t["raw"] != dr.get("answer"):
            raise ValueError("turn %r raw does not match answer" % tag)
        if t["meta"] != dr.get("meta"):
            raise ValueError("turn %r meta mismatch" % tag)
        prompt = t["prompt"]
        if not isinstance(prompt, str) or hashlib.sha256(prompt.encode("utf-8")).hexdigest() != di.get(
            "sha256"
        ):
            raise ValueError("turn %r prompt sha256 mismatch" % tag)
    return True
