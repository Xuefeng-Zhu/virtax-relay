import hashlib
import json

import pytest

from server.brief_evidence import checks, baseline, can_repair
from server import brief_evidence as ev, brief_choice as choice


def seal(text, areas):
    payload = json.dumps([text, areas], separators=(',', ':'), ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


def make_bound_frame(text, areas, seq):
    return {'text': text, 'seq': seq, 'areas': areas, 'text_sha256': seal(text, areas)}


def area(name, rows):
    return {'name': name, 'rows': rows}


def frames():
    return [
        make_bound_frame('Stock\n12\n...', [area('Warehouse', ['Stock 12'])], 1),
        make_bound_frame('Stock 12', [area('Office', ['Stock 12'])], 2),
    ]


def crit(**kw):
    c = {'label': 'test title', 'frame': 1, 'covers': [], 'value': 'Stock 12',
         'op': 'contains', 'area': 'Warehouse'}
    c.update(kw)
    return c


def one(criteria, fs):
    return ev.checks(criteria, [dict(fs[1],seq=0), fs[0]])[0]


def test_correct_linked_split_row_passes():
    r = one([crit()], frames())
    assert r['passed'] is True
    assert r['area'] == 'Warehouse' and r['frame'] == 1
    assert set(r) >= {'area', 'passed', 'actual', 'input', 'expected', 'anchor', 'frame'}


@pytest.mark.parametrize('rows', [['Stock -12'], ['Stock 13']])
def test_wrong_sign_or_numeric_value_fails(rows):
    fs = [make_bound_frame('Stock\n12', [area('Warehouse', rows)], 1), frames()[1]]
    assert one([crit()], fs)['passed'] is False


@pytest.mark.parametrize('part', ['text', 'areas'])
def test_tamper_after_seal_raises(part):
    fs = frames()
    if part == 'text':
        fs[0]['text'] = fs[0]['text'] + ' tampered'
    else:
        fs[0]['areas'][0]['rows'].append('Stock 99')
    with pytest.raises(ValueError):
        one([crit()], fs)


def test_correct_value_in_wrong_region_with_fresh_digest_is_false():
    fs = [make_bound_frame('nothing', [area('Warehouse', ['other'])], 1),
          make_bound_frame('Stock 12', [area('Office', ['Stock 12'])], 2)]
    assert one([crit()], fs)['passed'] is False


def test_ambiguous_duplicate_area_names_raise():
    fs = [make_bound_frame('Stock 12', [area('Warehouse', ['Stock 12']),
                                  area('Warehouse', ['Stock 12'])], 1), frames()[1]]
    with pytest.raises(ValueError):
        ev.checks([crit()], fs)


def test_missing_area_raises():
    fs = [make_bound_frame('Stock 12', [area('Office', ['Stock 12'])], 1), frames()[1]]
    with pytest.raises(ValueError):
        ev.checks([crit()], fs)


def test_multiple_related_amounts_raise():
    fs = [make_bound_frame('Stock 12', [area('Warehouse', ['Stock 12', 'Stock 12'])], 1),
          frames()[1]]
    with pytest.raises(ValueError):
        ev.checks([crit()], fs)


def test_narrative_label_does_not_determine_lookup():
    c = crit(label='Unrelated narrative mentioning Office and Stock 99')
    r = one([c], frames())
    assert r['passed'] is True and r['area'] == 'Warehouse'


def verdict(assessment, passed=False):
    return {'pass': passed, 'assessment': assessment}


def repair_rows(*entries):
    return [{'id': i, 'passed': p, 'frame': f} for i, p, f in entries]


def test_can_repair_positive_covered_failure_plus_passed_anchor():
    criteria = [crit(id=1, covers=[1]), crit(id=2)]
    rows = repair_rows((1, False, 1), (2, True, 1))
    v = verdict([{'id': 1, 'status': 'fail', 'frame': 1}])
    assert ev.can_repair(criteria, rows, v) is True


def test_can_repair_rejects_failed_anchor_even_with_covered_failure():
    criteria = [crit(id=1, covers=[1]), crit(id=2)]
    rows = repair_rows((1, False, 1), (2, False, 1))
    v = verdict([{'id': 1, 'status': 'fail', 'frame': 1},
                 {'id': 2, 'status': 'fail', 'frame': 1}])
    assert ev.can_repair(criteria, rows, v) is False


def test_can_repair_rejects_unmatched_additional_qa_fail():
    criteria = [crit(id=1, covers=[1]), crit(id=2)]
    rows = repair_rows((1, False, 1), (2, True, 1))
    v = verdict([{'id': 1, 'status': 'fail', 'frame': 1},
                 {'id': 2, 'status': 'pass', 'frame': 1},
                 {'id': 3, 'status': 'fail', 'frame': 1}])
    assert ev.can_repair(criteria, rows, v) is False


def test_can_repair_rejects_wrong_frame():
    criteria = [crit(id=1, covers=[1])]
    rows = repair_rows((1, False, 1))
    v = verdict([{'id': 1, 'status': 'fail', 'frame': 2}])
    assert ev.can_repair(criteria, rows, v) is False


def test_can_repair_rejects_qa_all_pass():
    criteria = [crit(id=1, covers=[1])]
    rows = repair_rows((1, True, 1))
    v = verdict([{'id': 1, 'status': 'pass', 'frame': 1}], passed=True)
    assert ev.can_repair(criteria, rows, v) is False


def good_option():
    return {'answer': 'a', 'check': 'c', 'tradeoff': 't', 'goal': 'g',
            'replaces': [1, 3]}


def test_option_valid_sorted_1_based_replaces():
    o = choice.option(good_option(), 3, str)
    assert o['replaces'] == [1, 3]


@pytest.mark.parametrize('replaces', [[1, 1], [2, 1], [True], [0], [4]])
def test_option_invalid_replaces(replaces):
    o = good_option()
    o['replaces'] = replaces
    with pytest.raises(ValueError):
        choice.option(o, 3, str)


def make_crit(**over):
    crit = {'frame': 1, 'label': 'x', 'value': 'Weight 12',
            'op': 'contains', 'area': 'Cargo', 'covers': []}
    crit.update(over)
    return crit


def make_frame(seq, cargo_rows, meta_rows):
    areas = [
        {'name': 'Cargo', 'rows': cargo_rows},
        {'name': 'Meta', 'rows': meta_rows},
    ]
    return make_bound_frame("\n".join(cargo_rows + meta_rows), areas, seq)


def make_frames(cargo1, meta1):
    return [make_frame(0, ['Weight 12'], ['Weight 12']),
            make_frame(1, cargo1, meta1)]


def test_checks_pass_same_region():
    rows = checks([make_crit()], make_frames(['Weight 12'], ['Weight 15']))
    assert len(rows) == 1
    assert rows[0]['passed'] is True


def test_checks_fail_wrong_region():
    rows = checks([make_crit()], make_frames(['Weight 15'], ['Weight 12']))
    assert rows[0]['passed'] is False


@pytest.mark.parametrize('row', ['Weight 120', 'Weight 12.2'])
def test_checks_value_must_match_exactly(row):
    rows = checks([make_crit()], make_frames([row], [row]))
    assert rows[0]['passed'] is False


def test_checks_duplicated_scopes_raise():
    criteria = [make_crit(), make_crit(value='Weight 15')]
    with pytest.raises(ValueError):
        checks(criteria, make_frames(['Weight 12', 'Weight 15'], ['Weight 12']))


def test_baseline_true_with_passed_anchor_and_failed_business_rule():
    criteria = [make_crit(label='anchor', area='Cargo', covers=[]),
                make_crit(label='biz', area='Meta', covers=[1])]
    rows = checks(criteria, make_frames(['Weight 12'], ['Weight 15']))
    assert [r['passed'] for r in rows] == [True, False]
    assert baseline(criteria, rows) is True


def test_baseline_false_when_business_rule_passes():
    criteria = [make_crit(label='anchor', area='Cargo', covers=[]),
                make_crit(label='biz', area='Meta', covers=[1])]
    rows = checks(criteria, make_frames(['Weight 12'], ['Weight 12']))
    assert all(r['passed'] for r in rows)
    assert baseline(criteria, rows) is False


def test_baseline_false_when_anchor_fails():
    criteria = [make_crit(label='anchor', area='Cargo', covers=[]),
                make_crit(label='biz', area='Meta', covers=[1])]
    rows = checks(criteria, make_frames(['Weight 15'], ['Weight 15']))
    assert not any(r['passed'] for r in rows)
    assert baseline(criteria, rows) is False


def failed_business():
    criteria = [make_crit(label='biz', area='Meta', covers=[1])]
    rows = checks(criteria, make_frames(['Weight 12'], ['Weight 15']))
    assert rows[0]['passed'] is False
    return criteria, rows


def test_can_repair_true_on_matching_failure():
    criteria, rows = failed_business()
    verdict = {'pass': False,
               'assessment': [{'id': 1, 'status': 'fail', 'frame': 1}]}
    assert can_repair(criteria, rows, verdict) is True


@pytest.mark.parametrize('verdict', [
    {'pass': True, 'assessment': [{'id': 1, 'status': 'pass', 'frame': 1}]},
    {'pass': False, 'assessment': [{'id': 1, 'status': 'untested', 'frame': 1}]},
    {'pass': False, 'assessment': [{'id': 1, 'status': 'fail', 'frame': 0}]},
    {'pass': False, 'assessment': [{'id': 2, 'status': 'fail', 'frame': 1}]},
])
def test_can_repair_false(verdict):
    criteria, rows = failed_business()
    assert can_repair(criteria, rows, verdict) is False


@pytest.mark.parametrize(
    "rows,value,expected",
    [
        pytest.param(
            ["Total due: $1,234.56."],
            "Total due: $1,234.56",
            1,
            id="exact-currency-decimals-and-grouping",
        ),
        pytest.param(
            ["Paid $9,876,543.21 in full."],
            "Paid $9,876,543.21",
            1,
            id="exact-currency-multi-grouping",
        ),
        pytest.param(
            ["Total due: $1,234.56."],
            "Total due: $1,234.5",
            0,
            id="partial-amount-truncated-decimals",
        ),
        pytest.param(
            ["Total due: $1,234.56."],
            "Total due: $1,234",
            0,
            id="partial-amount-missing-decimals",
        ),
        pytest.param(
            ["Balance: -$50.00"],
            "$50.00",
            0,
            id="sign-dropped",
        ),
        pytest.param(
            ["Balance: -$50.00"],
            "Balance: -$50.00",
            1,
            id="sign-kept",
        ),
        pytest.param(
            ["Net $10.00"],
            "Gross $10.00",
            0,
            id="wrong-word-prefix",
        ),
        pytest.param(
            ["$99.99 total"],
            "total $99.99",
            0,
            id="wrong-word-order",
        ),
        pytest.param(
            ["Order 12345 shipped"],
            "12345",
            0,
            id="whole-numeric-exact",
        ),
        pytest.param(
            ["Order 123456 shipped"],
            "12345",
            0,
            id="whole-numeric-embedded",
        ),
        pytest.param(
            ["Total:   $5.00    due"],
            "Total: $5.00 due",
            1,
            id="whitespace-collapse",
        ),
        pytest.param(
            ["Fee $10.00", "Fee $10.00"],
            "Fee $10.00",
            "ValueError",
            id="ambiguity-repeated-text",
        ),
    ],
)
def test_literal(rows, value, expected):
    if expected == "ValueError":
        with pytest.raises(ValueError):
            ev._literal(rows, value)
        return
    result = ev._literal(rows, value)
    assert isinstance(result, tuple)
    assert len(result) == 2
    hits, seen = result
    assert isinstance(hits, list)
    assert all(isinstance(hit, tuple) for hit in hits)
    assert len(hits) == expected


def test_literal_returns_hits_seen_pair():
    result = ev._literal(["alpha beta gamma"], "beta")
    assert isinstance(result, tuple)
    assert len(result) == 2
    hits, seen = result
    assert isinstance(hits, list)
    assert len(hits) == 1
    assert isinstance(hits[0], tuple)


def test_checks_allows_duplicate_non_target_areas():
    frames = [make_bound_frame('first', [area('Page', ['first'])], 0),
              make_bound_frame('second', [area('Other', ['a']), area('Other', ['b']),
                                           area('Warehouse', ['Stock 12'])], 1)]
    assert len(ev.checks([crit()], frames)) == 1


def test_checks_rejects_duplicate_target_area():
    frames = [make_bound_frame('first', [area('Page', ['first'])], 0),
              make_bound_frame('second', [area('Warehouse', ['Stock 12']),
                                           area('Warehouse', ['Stock 12'])], 1)]
    with pytest.raises(ValueError):
        ev.checks([crit()], frames)


def test_literal_rejects_ambiguous_match():
    with pytest.raises(ValueError):
        ev._literal(['Note Note'], 'Note')


def test_baseline_true_when_anchors_pass_business_fails():
    rows = [{'passed': True}, {'passed': True}, {'passed': False}]
    assert ev.baseline([crit(), crit(), crit(covers=[1])], rows) is True


def test_baseline_false_when_anchors_pass_business_passes():
    rows = [{'passed': True}, {'passed': True}, {'passed': True}]
    assert ev.baseline([crit(), crit(), crit(covers=[1])], rows) is False


def test_baseline_false_when_one_anchor_fails_business_fails():
    rows = [{'passed': False}, {'passed': True}, {'passed': False}]
    assert ev.baseline([crit(), crit(), crit(covers=[1])], rows) is False


def test_passing_covered_row_with_failing_covered_row_never_suffices():
    for op in ('contains', 'before', 'absent'):
        criteria = [
            {'op': op, 'covers': [1]},
            {'op': op, 'covers': [2]},
        ]
        rows = [
            {'passed': True},
            {'passed': False},
        ]
        assert ev.baseline(criteria, rows) is False


def test_absent_only_anchor_plus_real_failure_not_sufficient():
    criteria = [
        {'op': 'absent', 'covers': []},
        {'op': 'contains', 'covers': [1]},
    ]
    rows = [
        {'passed': True},
        {'passed': False},
    ]
    assert ev.baseline(criteria, rows) is False
