import json

import pytest

from scripts.ci_trial import run
from scripts.verify_ci import DEFAULT, verify


def test_actual_http_and_sigkill():
    report = run()
    assert verify(report)["consistent"]


def test_offline_ci_record():
    assert verify(json.loads(DEFAULT.read_bytes()))["consistent"]


@pytest.mark.parametrize("tamper", ["duplicate", "policy", "lookup", "artifact", "restart"])
def test_false_ci_claims(tamper):
    report = json.loads(DEFAULT.read_bytes())
    if tamper == "duplicate":
        report["external_after_rewind"] *= 2
    elif tamper == "policy":
        report["after_restart"]["policy"]["allowed"] = True
    elif tamper == "lookup":
        report["no_lookup"]["budget"]["held"] = 0
    elif tamper == "artifact":
        report["external_before_kill"][0]["payload"]["artifact_sha256"] = "f" * 64
    else:
        report["pids"]["receiver_reopened"] = report["pids"]["receiver"]
    with pytest.raises(ValueError):
        verify(report)
