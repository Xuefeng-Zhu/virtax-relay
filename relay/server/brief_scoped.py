"""Route new observations without changing the historical verifier."""
from . import brief_evidence as ev, brief_qa as qa, flow_verify, brief_choice as choice


def modern(v):
    return choice.modern(v)


def prompt(v, frames, criteria=None):
    p = qa.diagnosis(v, frames) if criteria is None else qa.review(v, frames, criteria)
    p = qa.scoped_prompt(p)
    if modern(v):
        p = ev.enrich(p, frames, diagnose=criteria is None)
    return p


def assess(v, issue, frames):
    if modern(v):
        try:
            criteria = ev.scoped_rules(v, issue, frames)
            rows = ev.checks(criteria, frames)
            return issue, criteria, rows, ev.baseline(criteria, rows)
        except ValueError:
            return issue, None, [], False


def routing(v, criteria, rows, verdict):
    if modern(v):
        return ev.can_repair(criteria, rows, verdict)
    return all(a["status"] != "untested" for a in verdict["assessment"])


def compare(s, path, text, before, after, criteria, verdict):
    def sig(f):
        return [
            (c['kind'], c['name'], c['value'] if c['kind'] == 'select' else c['checked'])
            for c in f['controls']
            if c['kind'] in ('select', 'checkbox', 'radio')
        ]

    for b, a in zip(before, after, strict=True):
        ev.validate(b)
        ev.validate(a)
        if b['path'] != a['path']:
            raise ValueError(f"path mismatch: {b['path']!r} != {a['path']!r}")
        if sig(b) != sig(a):
            raise ValueError(f"controls mismatch at {b['path']!r}: {sig(b)!r} != {sig(a)!r}")

    return flow_verify.compare(s, path, text, before, after, criteria, verdict, checker=ev.checks)


def record_evidence(report):
    messages = []
    for b, a in zip(report['branches'][0]['attempts'][-1]['checks'],
                    report['branches'][1]['attempts'][-1]['checks'],
                    strict=True):
        msg = (f"frame {b['frame']!r} vs {a['frame']!r} "
               f"area {b['area']!r} vs {a['area']!r} "
               f"actual {b['actual']!r} vs {a['actual']!r}")
        messages.append('    ' + msg.replace('\r', '\\r').replace('\n', '\\n'))
    return messages
