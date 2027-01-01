import server.brief_observations
import pytest

@pytest.mark.parametrize("value,expected", [
    ("-4", False),
    ("44", False),
    ("4.5", False),
    ("4", False),
    ("4\n4", True),
])
def test_brief_observations_check(value, expected):
    result = server.brief_observations.checks(
        [dict(op='contains', frame=1, label='total', value='4')],
        [dict(seq=0, text='start', controls=[]),
         dict(seq=1, text=value, controls=[dict(kind='button', name='4')])],
    )[0]['passed']
    assert result is expected
