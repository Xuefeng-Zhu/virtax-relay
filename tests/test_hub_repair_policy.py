"""Offline proof checks for the clean Northwind regression."""

import json

import pytest

from scripts.hub_repair_policy import (
    CASE,
    CASE_TREES,
    PLAN,
    REVISION,
    check_run,
    incident_version,
    prepare,
)
from scripts.hub_virtax_development import INPUTS
from scripts.hub_virtax_install import COMMITTED_CRON
from server.hub.identity import digest
from server.hub_build import BuildError, source_for
from server.provider import ReviewRequired

IMAGE = "sha256:" + digest("build")


def original():
    return dict(
        tree=CASE_TREES["original"],
        image=IMAGE,
        created=[True, True, False],
        postgres=[[7101, 2, "incompatible"], [7102, 1, "shipped"]],
        redis={"7101": "pending", "7102": "shipped"},
        dead=[{"format": 2, "shipment_id": 7101}],
        queue=0,
        carrier={"7102": [503, 200]},
        page=True,
    )


def setup():
    source = source_for("api", "project", 1, 1)
    grant = dict(
        source=source,
        project_id="project",
        active=True,
        write_repo_id=source["repo_id"],
        installation_id=1,
        generation=1,
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
    )
    case = dict(
        id="incident",
        service_id="service",
        incident_version=incident_version("project"),
        evidence_digest=digest("observation"),
    )
    answers = {
        "summary": dict(
            evidence_digest=case["evidence_digest"], revision_digest=REVISION, pending_count=1
        ),
        "order": dict(postgres="incompatible", redis="pending"),
        "queue": dict(pending=1, disagreements=1),
    }

    def read(tool, *, order_id=None):
        assert order_id == (1105 if tool == "order" else None)
        return answers[tool]

    inputs = dict(
        read=read,
        project_id="project",
        incident_id=case["id"],
        service_id=case["service_id"],
        version=case["incident_version"],
        evidence_digest=case["evidence_digest"],
        authorization=grant,
        tree=CASE_TREES["original"],
        image=IMAGE,
        receipt=original(),
    )
    return inputs, case, answers


def test_proof_only_carries_the_regression_digest_and_scope():
    inputs, case, _ = setup()
    assert CASE_TREES["original"] == digest({"api.py": INPUTS["api"], "cron.py": COMMITTED_CRON})
    policy = prepare(**inputs)
    proof = policy("project", case)
    assert proof == dict(
        incident_id="incident",
        service_id="service",
        version=case["incident_version"],
        evidence_digest=case["evidence_digest"],
        authorized_repo="Xuefeng-Zhu/relay-lab-northwind-api",
        reproduced=True,
        already_fixed=False,
        budget=2,
        sanitized_case=CASE,
        plan_digest=digest(PLAN),
    )
    assert all(token not in json.dumps(proof) + PLAN for token in ("1105", "7101", "pending", IMAGE))
    assert policy("other", case) is None
    for key in case:
        assert policy("project", case | {key: "other"}) is None


def test_policy_rechecks_repository_scope_and_evidence():
    inputs, case, answers = setup()
    policy = prepare(**inputs)
    assert policy("project", case)
    grant = inputs["authorization"]
    grant["active"] = False
    with pytest.raises(BuildError):
        policy("project", case)
    grant["active"] = True
    grant["source"]["branch"] = grant["repositories"][0]["branch"] = "other"
    with pytest.raises(ReviewRequired):
        policy("project", case)
    grant["source"]["branch"] = grant["repositories"][0]["branch"] = "main"
    for tool, changes in (
        (
            "summary",
            dict(evidence_digest=digest("stale"), revision_digest=digest("other"), pending_count=True),
        ),
        ("queue", dict(pending=0, disagreements=0)),
        ("order", dict(postgres="shipped", redis="shipped")),
    ):
        for key, wrong in changes.items():
            old = answers[tool][key]
            answers[tool][key] = wrong
            with pytest.raises(ReviewRequired):
                policy("project", case)
            answers[tool][key] = old
    with pytest.raises(ReviewRequired):
        prepare(**(inputs | {"version": incident_version("other")}))


@pytest.mark.parametrize(
    "change",
    [
        {"tree": CASE_TREES["fixed"]},
        {"image": "sha256:" + digest("different")},
        {"created": [1, 1, 0]},
        {"postgres": [[7101, 2, "incompatible"]]},
        {"redis": {"7101": "shipped", "7102": "shipped"}},
        {"dead": []},
        {"queue": False},
        {"carrier": {7102: [503, 200]}},
        {"page": 1},
        {"raw": "not expected"},
    ],
)
def test_no_proof_from_incomplete_or_changed_reproduction(change):
    inputs, _, _ = setup()
    inputs["receipt"].update(change)
    with pytest.raises(ReviewRequired):
        prepare(**inputs)


def test_verified_candidate_must_ship_both_orders_and_cannot_serve_as_reproduction():
    inputs, _, _ = setup()
    tree = CASE_TREES["fixed"]
    outcome = original() | dict(
        tree=tree,
        postgres=[[7101, 1, "shipped"], [7102, 1, "shipped"]],
        redis={"7101": "shipped", "7102": "shipped"},
        dead=[],
        carrier={"7101": [503, 200], "7102": [503, 200]},
    )
    assert check_run(outcome, fixed=True, tree=tree, image=IMAGE) == digest(outcome)
    with pytest.raises(ReviewRequired):
        prepare(**(inputs | dict(tree=tree, receipt=outcome)))
    outcome["carrier"]["7101"].append(200)
    with pytest.raises(ReviewRequired):
        check_run(outcome, fixed=True, tree=tree, image=IMAGE)
