import json
import os
import pathlib

import pytest

from server import discovery_review as review


@pytest.fixture
def v():
    root = os.environ.get("RELAY_SHOP_EVIDENCE")
    if not root:
        pytest.skip("RELAY_SHOP_EVIDENCE is not set")
    base = pathlib.Path(root)
    if not base.is_dir():
        pytest.skip(f"RELAY_SHOP_EVIDENCE is not a directory: {root}")
    s = json.loads((base / "snapshot.json").read_text(encoding="utf-8"))
    body = json.loads((base / "body.json").read_text(encoding="utf-8"))
    body.update(snapshot=s, agents=s["agents"])
    return body


@pytest.fixture
def report(v):
    reservations = []

    def forbid(*args, **kwargs):
        raise AssertionError(f"forbidden callback called: args={args!r} kwargs={kwargs!r}")

    result = review.execute(
        v,
        lambda name, index: reservations.append((name, index)),
        forbid,
        forbid,
    )
    assert reservations == [("A", 1), ("B", 1)]
    return result


def test_success(v, report):
    assert review.verify(v["snapshot"]) is None
    assert review.validate_report(v, report) is True


def test_invalid_source_ref(v):
    v["source_ref"] = "wrong"
    with pytest.raises(ValueError):
        review.validate_spec(v)


def test_unapproved_bundle(v, report):
    with pytest.raises(ValueError):
        review.bundle(
            "ws_local",
            dict(v, report=report, stage="tested", approved_by="owner"),
        )


def test_verify_rejects_empty_finding(v):
    s = v["snapshot"]
    s["finding"] = {}
    with pytest.raises(ValueError):
        review.verify(s)


def test_verify_rejects_fix_raw_empty(v):
    s = v["snapshot"]
    s["turns"]["fix"]["raw"] = "{}"
    with pytest.raises(ValueError):
        review.verify(s)


def test_verify_rejects_fix_role_qa(v):
    s = v["snapshot"]
    s["turns"]["fix"]["role"] = "qa"
    with pytest.raises(ValueError):
        review.verify(s)


def test_verify_rejects_checks_after_wrong(v):
    s = v["snapshot"]
    s["checks"][0]["after"] = "wrong"
    with pytest.raises(ValueError):
        review.verify(s)


def test_verify_rejects_after_sha256_wrong(v):
    s = v["snapshot"]
    s["after"][0]["sha256"] = "wrong"
    with pytest.raises(ValueError):
        review.verify(s)


def test_verify_rejects_after_action_back(v):
    s = v["snapshot"]
    s["after"][5]["action"] = ["back"]
    with pytest.raises(ValueError):
        review.verify(s)
