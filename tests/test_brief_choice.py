import pytest
from copy import deepcopy
from server import brief_choice as ch, brief_spec as sp


@pytest.fixture
def version():
    return {
        'design': {
            'protocol': 'scoped-v3',
            'plan': {
                'goal': 'Choose quota',
                'checks': [
                    'Show capacity',
                    'Quota changes after selecting another level',
                    'Quota stays the same after reload',
                ],
                'out_of_scope': ['History'],
                'question': {
                    'ask': 'Which?',
                    'recommend': 0,
                    'options': [
                        {
                            'answer': 'Vary',
                            'tradeoff': 'x',
                            'check': 'Quota differs by level',
                            'goal': 'Vary quota',
                            'replaces': [],
                        },
                        {
                            'answer': 'Freeze',
                            'tradeoff': 'x',
                            'check': 'Quota stays the same for all levels',
                            'goal': 'Fixed quota',
                            'replaces': [2],
                        },
                    ],
                },
            },
        },
        'decision': 1,
        'amendment': '',
        'excluded': [],
    }


def test_scope_decision_0(version):
    version['decision'] = 0
    result = sp.scope(version)
    assert result == {
        "goal": "Vary quota",
        "decision": 0,
        "amendment": None,
        "replaced": [],
        "out_of_scope": [
            "History"
        ],
        "checks": [
            "Show capacity",
            "Quota changes after selecting another level",
            "Quota stays the same after reload",
            "Quota differs by level"
        ]
    }


def test_scope_decision_1(version):
    version['decision'] = 1
    result = sp.scope(version)
    assert result == {
        "goal": "Fixed quota",
        "decision": 1,
        "amendment": None,
        "replaced": [
            1
        ],
        "out_of_scope": [
            "History"
        ],
        "checks": [
            "Show capacity",
            "Quota stays the same after reload",
            "Quota stays the same for all levels"
        ]
    }


def test_preview_matches_scope(version):
    preview = ch.preview(version)
    assert isinstance(preview, list)
    assert len(preview) == 2

    v0 = deepcopy(version)
    v0['decision'] = 0
    assert preview[0] == sp.scope(v0)

    v1 = deepcopy(version)
    v1['decision'] = 1
    assert preview[1] == sp.scope(v1)


def test_amendment_contradiction_raises(version):
    version['amendment'] = 'Quota must change'
    version['decision'] = 1
    with pytest.raises(ValueError):
        sp.scope(version)

    preview = ch.preview(version)
    assert 'error' in preview[1]
    assert 'error' not in preview[0]


def test_missing_replaces_raises(version):
    del version['design']['plan']['question']['options'][1]['replaces']
    version['decision'] = 1
    with pytest.raises(ValueError):
        sp.scope(version)

    preview = ch.preview(version)
    assert 'error' in preview[1]
    assert 'error' not in preview[0]


def test_manual_exclusions_original_indices(version):
    version['decision'] = 1

    # Exclude original index 0 (not replaced)
    version['excluded'] = [0]
    result = sp.scope(version)
    assert result['checks'] == [
        'Quota stays the same after reload',
        'Quota stays the same for all levels',
    ]
    assert result['replaced'] == [1]

    # Exclude original index 1 (which is replaced) — replacement must remain
    version['excluded'] = [1]
    result = sp.scope(version)
    assert 'Quota changes after selecting another level' not in result['checks']
    assert 'Quota stays the same for all levels' in result['checks']
    assert result['checks'] == [
        'Show capacity',
        'Quota stays the same after reload',
        'Quota stays the same for all levels',
    ]
    assert result['replaced'] == [1]


@pytest.mark.parametrize(
    'bad_excluded',
    [
        [True],
        [-1],
        [3],
        [1, 0],
        [1, 1],
    ],
)
def test_invalid_exclusions_raise(version, bad_excluded):
    version['excluded'] = bad_excluded
    with pytest.raises(ValueError):
        sp.scope(version)


def test_original_untouched(version):
    original = deepcopy(version)
    sp.scope(version)
    ch.preview(version)
    assert version == original


def test_all_replaced_results_only_option_check(version):
    version['design']['plan']['question']['options'][0]['replaces'] = [1, 2, 3]
    version['decision'] = 0
    result = sp.scope(version)
    assert result['checks'] == ['Quota differs by level']
    assert result['replaced'] == [0, 1, 2]
    assert result['goal'] == 'Vary quota'
    assert result['out_of_scope'] == ['History']
