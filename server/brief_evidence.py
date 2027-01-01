"""Browser evidence for protocol scoped-v3. Recorded older runs use brief_observations."""
import hashlib
import json
import re
from typing import NamedTuple

from . import flow_checks

_OPS = ("before", "contains", "absent")


MAX_AREAS = 50
MAX_NONEMPTY_ROWS = 240
MAX_CHARS = 16000
FRAME_KEYS = frozenset(('areas', 'text', 'text_sha256'))
AREA_KEYS = frozenset(('name', 'rows'))
LIGHT_ROWS_PER_AREA = 32
LIGHT_ROWS_PER_SEQ = 64


def validate(f):
    """Validate a frame's exact structure, text digest, and size bounds."""
    if not isinstance(f, dict) or not FRAME_KEYS.issubset(f):
        raise ValueError('frame must have keys areas, text, text_sha256')
    text, digest, areas = f['text'], f['text_sha256'], f['areas']
    if not isinstance(text, str) or not isinstance(digest, str) or not isinstance(areas, list):
        raise ValueError('invalid frame field types')
    validate_binding(f)
    if len(areas) > MAX_AREAS:
        raise ValueError('too many areas')
    nonempty_rows = 0
    total_chars = len(text)
    for area in areas:
        if not isinstance(area, dict) or set(area) != AREA_KEYS:
            raise ValueError('area must have exactly the keys name, rows')
        if not isinstance(area['name'], str) or not isinstance(area['rows'], list):
            raise ValueError('invalid area field types')
        total_chars += len(area['name'])
        for row in area['rows']:
            if not isinstance(row, str):
                raise ValueError('area rows must be strings')
            total_chars += len(row)
            if row.strip():
                nonempty_rows += 1
    if nonempty_rows > MAX_NONEMPTY_ROWS:
        raise ValueError('too many nonempty rows')
    if total_chars > MAX_CHARS:
        raise ValueError('too many characters')


def _seq_items(frames):
    if isinstance(frames, dict):
        return list(frames.items())
    if isinstance(frames, (list, tuple)):
        return list(enumerate(frames))
    raise ValueError('frames must be a sequence or mapping of frames')


def enrich(prompt, frames, diagnose=True):
    """Append QA instructions to the prompt JSON; embed bounded named rows per seq."""
    if not isinstance(prompt, str):
        raise ValueError('prompt must be a JSON string')
    obj = json.loads(prompt)
    if not isinstance(obj, dict) or not isinstance(obj.get('prompt'), str):
        raise ValueError('prompt JSON must be an object with a string "prompt" field')
    items = _seq_items(frames)
    for _, f in items:
        validate(f)
    observation = []
    for seq, f in items:
        areas = []
        used = 0
        for area in f['areas']:
            rows = []
            for row in area['rows']:
                if len(rows) >= LIGHT_ROWS_PER_AREA or used >= LIGHT_ROWS_PER_SEQ:
                    break
                if row.strip():
                    rows.append(row)
                    used += 1
            areas.append({'name': area['name'], 'rows': rows})
        observation.append({'seq': seq, 'areas': areas})
    obj['observation'] = observation
    return json.dumps(decorate(obj, diagnose), sort_keys=True, ensure_ascii=False)


def scoped_rules(v, issue, frames):
    from .brief_qa import rules

    if not isinstance(issue, dict):
        raise ValueError("issue must be a dict")
    criteria = issue.get("criteria")
    if not isinstance(criteria, list):
        raise ValueError("issue['criteria'] must be a list")
    stripped = []
    for c in criteria:
        if not isinstance(c, dict):
            raise ValueError("each criterion must be a dict")
        frame = c.get("frame")
        if isinstance(frame, bool) or not isinstance(frame, int) or not 1 <= frame < len(frames):
            raise ValueError("frame must be an int with 1 <= frame < len(frames)")
        area = c.get("area")
        if not isinstance(area, str) or not area:
            raise ValueError("area must be a nonempty string")
        areas = frames[frame].get("areas")
        if not isinstance(areas, list):
            raise ValueError("frames[frame]['areas'] must be a list")
        matches = [a for a in areas if isinstance(a, dict) and a.get("name") == area]
        if len(matches) != 1:
            raise ValueError("area must exactly and uniquely match a name in frames[frame]['areas']")
        stripped.append({k: val for k, val in c.items() if k != "area"})
    rules(v, dict(issue, criteria=stripped), frames)
    return criteria


def validate_binding(f):
    digest = hashlib.sha256(
        json.dumps([f["text"], f["areas"]], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != f["text_sha256"]:
        raise ValueError("text/areas binding digest mismatch")


def decorate(data, diagnose):
    original = data.get('prompt')
    if diagnose:
        constraints = (
            'Authoritative constraints: each assertion must add a field area whose value is the exact unique name '
            'of a listed observation area for its own frame; label is a unique narrative identifier, not a literal '
            'match string; value is the exact visible phrase including display label and number, treated as one '
            'logical row even if the DOM wraps, preserving currency precision and excluding any UI action text; '
            'position each new feature in its expected existing target area, not another region; use covers=[] only for regression anchors '
            'and anchors must include at least one known-good positive contains already observed in the original; '
            'never test uncertain business rules; no generic matching across rows or regions; different states are '
            'distinct checks; cover ALL approved checks.'
        )
        data['prompt'] = (original + '\n' + constraints) if original else constraints
    else:
        requirement = (
            'Require review based on the recorded target region rows and decisions; actual results are valid only '
            'in the cited frames; report untested for any missing proof; no schema change.'
        )
        data['prompt'] = (original + '\n' + requirement) if original else requirement
    return data


def _scope(c, frames):
    if not isinstance(c, dict):
        raise ValueError('malformed criterion')
    op, area = c.get('op'), c.get('area')
    label, value, other = c.get('label'), c.get('value'), c.get('other')
    idx, covers = c.get('frame'), c.get('covers')
    if (op not in _OPS or not isinstance(area, str) or not area
            or not isinstance(label, str) or not isinstance(value, str)
            or (op == 'before' and not isinstance(other, str))
            or not isinstance(idx, int) or isinstance(idx, bool)
            or not isinstance(covers, list)):
        raise ValueError('malformed criterion: %r' % (c,))
    if isinstance(frames, dict):
        frame = frames.get(idx)
    elif isinstance(frames, (list, tuple)) and 0 <= idx < len(frames):
        frame = frames[idx]
    else:
        frame = None
    if not isinstance(frame, dict) or not isinstance(frame.get('areas'), list):
        raise ValueError('missing or malformed frame %r' % (idx,))
    hits = []
    for a in frame['areas']:
        if (not isinstance(a, dict) or not isinstance(a.get('name'), str)
                or not isinstance(a.get('rows'), list)
                or not all(isinstance(r, str) for r in a['rows'])):
            raise ValueError('malformed area evidence')
        if a['name'] == area:
            hits.append(a)
    if len(hits) != 1:
        raise ValueError('area %r missing or duplicated' % area)
    return op, area, label, value, other, hits[0]['rows'], covers


_WS = re.compile(r"\s+")
_NUM = r"[-+−]?[$€£¥]?\d[\d,]*(?:\.\d+)?%?"
# boundary required after a numeric token: no word char, no %, no . or , continuing into digits
_NUM_END = r"(?!\w)(?!%)(?![.,]\d)"


def _norm(text):
    return _WS.sub(" ", text).strip()


def _phrase_pattern(text, numeric_end=False):
    p = re.escape(text)
    if text and re.match(r"\w", text[0]):
        p = r"(?<!\w)" + p
    if numeric_end:
        p += _NUM_END
    elif text and re.match(r"\w", text[-1]):
        p += r"(?!\w)"
    return p


_AMOUNT_RE = re.compile(_NUM + _NUM_END)


def _normalize_field(text: str) -> str:
    if not text:
        return text
    out: list[str] = []
    for i, ch in enumerate(text):
        out.append(ch)
        if ch in ":|" and i > 0 and not text[i - 1].isdigit():
            if _AMOUNT_RE.match(text, i + 1):
                out.append(" ")
    return "".join(out)


class _Hit(NamedTuple):
    """Half-open offsets in a normalized row, with original text for reporting."""

    row: int
    start: int
    end: int
    text: str


def _field_candidates(nrows, rows, label_q_cf):
    amt = r'[-+−]?[$€£¥]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?'
    boundary = r'(?=$|[\s.,!])(?!,\d)(?!\.\d)'
    pattern = re.compile(amt + boundary)
    trailing = re.compile(r'[\s|:]+$')

    for i, nrow in enumerate(nrows):
        matches = list(pattern.finditer(nrow))
        for m in matches:
            start = m.start()
            if start == 0 or not nrow[start - 1].isspace():
                continue
            prefix = trailing.sub('', nrow[:start]).casefold()
            if prefix != label_q_cf:
                continue
            if any(other.start() > start for other in matches):
                raise ValueError('ambiguous amounts')
            # The matched label starts at the beginning of the row. Its
            # separator can differ from the one used in the query.
            yield _Hit(i, 0, m.end(), rows[i]), m.group()


def _literal(rows: list[str], value: str) -> tuple[list[_Hit], str | None]:
    def clean_label(s: str) -> str:
        s = _norm(s)
        return re.sub(r'[\s|:]+$', '', s)

    q = _normalize_field(_norm(value))
    if not q:
        return ([], None)

    nrows = [_normalize_field(_norm(r)) for r in rows]

    if re.fullmatch(_NUM, q):
        matches = []
        for i, nrow in enumerate(nrows):
            if nrow == q:
                matches.append(_Hit(i, 0, len(nrow), rows[i]))
        if len(matches) > 1:
            raise ValueError("ambiguous target number: multiple rows exactly match")
        if matches:
            return matches, matches[0].text
        return ([], None)

    tokens = q.split(' ')
    if len(tokens) >= 2 and re.fullmatch(_NUM, tokens[-1]):
        amount_q = tokens[-1]
        label_q = clean_label(' '.join(tokens[:-1]))
        if label_q:
            label_q_cf = label_q.casefold()
            candidates = list(_field_candidates(nrows, rows, label_q_cf))
            if len(candidates) > 1:
                raise ValueError("ambiguous: multiple same-label rows or amounts")
            if candidates:
                hit, amount_str = candidates[0]
                return ([hit] if amount_str == amount_q else []), hit.text
            return ([], None)

    numeric_end = q[-1].isdigit()
    pattern = _phrase_pattern(q, numeric_end=numeric_end)
    matches = []
    for i, nrow in enumerate(nrows):
        row_matches = list(re.finditer(pattern, nrow))
        if len(row_matches) > 1:
            raise ValueError("ambiguous: repeated matches in one row")
        if row_matches:
            m = row_matches[0]
            matches.append(_Hit(i, m.start(), m.end(), rows[i]))
    if len(matches) > 1:
        raise ValueError("ambiguous repeated phrase")
    return matches, matches[0].text if matches else None


def _before(hits: list[_Hit], ohits: list[_Hit], value: str, other: str) -> bool:
    if len(hits) != 1 or len(ohits) != 1:
        raise ValueError("exactly one hit per side required")
    first, second = hits[0], ohits[0]
    v, w = _normalize_field(_norm(value)), _normalize_field(_norm(other))
    if not v or not w or v == w:
        raise ValueError("empty or identical phrases")
    if first.row != second.row:
        return first.row < second.row
    if first.text != second.text:
        raise ValueError("row text disagreement")
    if first.start < second.end and second.start < first.end:
        raise ValueError("overlapping hits")
    return first.end <= second.start


def _eval(c, frames):
    op, area, narrative, value, other, rows, covers = _scope(c, frames)
    hits, seen = _literal(rows, value)
    ohits, oseen = _literal(rows, other) if op == "before" else ([], None)

    if op == "contains":
        ok = bool(hits)
    elif op == "absent":
        ok = not hits
    elif op == "before":
        ok = _before(hits, ohits, value, other)
    else:
        raise ValueError(f"unsupported op {op!r}")

    if op == "before":
        actual = (
            f"{area}: "
            + (f"observed {seen!r}" if seen else f"literal {value!r} not found")
            + "; "
            + (f"other observed {oseen!r}" if oseen else f"other literal {other!r} not found")
        )
    else:
        actual = f"{area}: " + (
            f"observed {seen!r}" if seen else f"literal {value!r} not found"
        )
    return (ok, actual, area, covers)


def checks(criteria, frames):
    if not criteria or not isinstance(criteria, list):
        raise ValueError('empty criteria')
    for i, f in enumerate(frames):
        if f.get('seq') != i:
            raise ValueError('non-strict frame seq')
        validate(f)

    rows = []
    for c in criteria:
        ok, actual, area, covers = _eval(c, frames)
        rows.append({
            'input': c['label'],
            'expected': flow_checks._expected(c),
            'actual': actual,
            'area': area,
            'anchor': not covers,
            'frame': c['frame'],
            'passed': ok,
        })
    return rows


def baseline(criteria, rows):
    if not isinstance(criteria, list) or not isinstance(rows, list):
        return False
    if not criteria or not rows or len(criteria) != len(rows):
        return False
    for c, r in zip(criteria, rows):
        if c.get('op') not in ('contains', 'before', 'absent'):
            return False
        if type(r.get('passed')) is not bool:
            return False
    positive_anchor_passing = False
    failing_non_anchor = False
    for c, r in zip(criteria, rows):
        if c['covers'] == []:
            if not r['passed']:
                return False
            if c['op'] in ('contains', 'before'):
                positive_anchor_passing = True
        elif not r['passed']:
            failing_non_anchor = True
    return positive_anchor_passing and failing_non_anchor


def can_repair(criteria, rows, verdict):
    try:
        if not isinstance(criteria, list) or not isinstance(rows, list) or not isinstance(verdict, dict):
            return False
        if len(criteria) != len(rows):
            return False
        if verdict.get('pass') is not False:
            return False
        assessments = verdict.get('assessment')
        if not isinstance(assessments, list) or not assessments:
            return False

        # validate criteria, collect union of covered 1-based ids
        covered = set()
        for c in criteria:
            if not isinstance(c, dict) or 'frame' not in c:
                return False
            covers = c.get('covers')
            if not isinstance(covers, list):
                return False
            for cid in covers:
                if type(cid) is not int or cid < 1:
                    return False
                covered.add(cid)

        # validate rows
        for r in rows:
            if not isinstance(r, dict) or 'frame' not in r:
                return False
            if type(r.get('passed')) is not bool:
                return False

        # validate assessments: unique 1-based ids, status pass/fail
        by_id = {}
        for a in assessments:
            if not isinstance(a, dict) or 'frame' not in a:
                return False
            aid = a.get('id')
            if type(aid) is not int or aid < 1 or aid in by_id:
                return False
            status = a.get('status')
            if not isinstance(status, str) or status not in ('pass', 'fail'):
                return False
            by_id[aid] = a

        # complete coverage: no untested, missing, or duplicate ids
        if set(by_id) != covered:
            return False

        # at least one failure
        fails = [a for a in assessments if a['status'] == 'fail']
        if not fails:
            return False
        failed = [i for i, r in enumerate(rows) if r['passed'] is False]
        if not failed:
            return False

        # Each failed row needs a covered QA failure at the same step.
        for i in failed:
            c, r = criteria[i], rows[i]
            if not c['covers']:
                return False
            matched = False
            for cid in c['covers']:
                a = by_id[cid]
                if a['frame'] == r['frame'] == c['frame']:
                    if a['status'] == 'fail':
                        matched = True
                    else:
                        return False  # contradictory pass, same id and frame
            if not matched:
                return False

        # converse: every fail assessment is covered by some failed row with matching frames
        for a in fails:
            if not any(a['id'] in criteria[i]['covers']
                       and a['frame'] == rows[i]['frame'] == criteria[i]['frame']
                       for i in failed):
                return False

        return True
    except Exception:
        return False
