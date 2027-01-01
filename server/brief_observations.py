import json


def current(report):
    try:
        prompt = json.loads(report["turns"]["explore1"]["prompt"])["prompt"]
    except (KeyError, TypeError, ValueError):
        return False
    return isinstance(prompt, str) and "identity-v2" in prompt


import re
from . import flow_checks

def checks(criteria, frames):
    if any("area" in c for c in criteria):
        from . import brief_evidence
        return brief_evidence.checks(criteria, frames)
    rows = flow_checks.checks(criteria, frames)
    for c, row in zip(criteria, rows):
        value = c['value']
        if c['op'] not in ('contains', 'absent') or not re.search(r'\d', value):
            continue
        frame = frames[c['frame']]
        lines = [' '.join(l.split()) for l in frame['text'].splitlines()]
        lines = [l for l in lines if l]
        if not lines:
            raise ValueError('frame text is empty')
        if re.fullmatch(r'[+-]?\d+(?:\.\d+)?', value):
            count = sum(1 for l in lines if l == value)
            count -= sum(1 for ctl in frame.get('controls', []) if ctl.get('name') == value)
        else:
            pat = r'(?<!\d)' + re.escape(value) + r'(?!\d|[.]\d)'
            count = sum(1 for l in lines if re.search(pat, l))
        row['passed'] = count > 0 if c['op'] == 'contains' else count <= 0
        row['actual'] = 'match' if count > 0 else 'no match'
    return rows


def evidence(report):
    lines = ['Only recorded inputs and states were tested.', '']
    before = report['before']
    for i in range(1, len(before)):
        fr, prev = before[i], before[i - 1]
        a = fr['action']
        name = next((c['name'] for c in prev['controls'] if c['id'] == a.get('id')), None)
        lines.append(f"    seq={fr['seq']} op={a['op']!r} value={a.get('value')!r} target={name!r}")
    lines.append('')
    branches = report['branches']
    orig = branches[0]['attempts'][-1]['checks']
    final = branches[1]['attempts'][-1]['checks'] if len(branches) > 1 else []
    for step, (o, p) in enumerate(zip(orig, final)):
        lines.append(f"    step={step} frame={o['frame']} expected={o['expected']!r} original={'pass' if o['passed'] else 'fail'} patch={'pass' if p['passed'] else 'fail'}")
    return lines


def compare(s, path, text, before, after, criteria, verdict):
    from . import flow_verify
    return flow_verify.compare(s, path, text, before, after, criteria, verdict, checker=checks)
