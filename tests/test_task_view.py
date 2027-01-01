"""Tests for task_view read-only projection."""

import copy

import pytest
from test_workstreams import cloud, create, directory, get, line  # noqa: F401

from server.task_view import task_view

SID = "ws_" + "a" * 32
SHA = "b" * 64


def _stream(stage="review", version=1, versions=None, **kw):
    return {
        "id": SID,
        "version": version,
        "versions": versions or [{"number": version, "stage": stage, **kw}],
    }


def _sel_ver(**kw):
    return {
        "number": 1,
        "stage": "selected",
        "run_id": "run_1",
        "approved_by": "alice",
        "report": {
            "mode": "local-fork",
            "branches": [{"name": "A", "attempts": [{"passed": True, "sha256": SHA}]}],
        },
        "selection": {"branch": "A", "sha256": SHA},
        **kw,
    }


@pytest.mark.parametrize(
    "stage,lane",
    [
        ("review", "planning"),
        ("approved", "planning"),
        ("queued", "backlog"),
        ("tested", "review"),
        ("blocked", "review"),
        ("held", "review"),
        ("superseded", "review"),
        ("bogus", "review"),
    ],
)
def test_stage_lanes(stage, lane):
    v = task_view(_stream(stage), "r1")
    assert v["lane"] == lane
    assert v["state"] == ("unknown" if stage == "bogus" else stage)
    assert v["delivery"] == "none"


def test_running_no_spent():
    v = task_view(_stream("running", spent=0), "r1")
    assert v["state"] == "running" and v["lane"] == "implementing"


def test_running_with_spent():
    v = task_view(_stream("running", spent=5), "r1")
    assert v["state"] == "running" and v["lane"] == "verifying"


def test_running_spent_bool():
    v = task_view(_stream("running", spent=True), "r1")
    assert v["lane"] == "implementing"


def test_selected_valid():
    v = task_view(_stream(versions=[_sel_ver()]), "r1")
    assert v["state"] == "selected" and v["lane"] == "done" and v["delivery"] == "draft_ready"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: v.update(run_id=""),
        lambda v: v.update(approved_by=None),
        lambda v: v["report"].update(mode="prod"),
        lambda v: v["selection"].update(branch="C"),
        lambda v: v["selection"].update(sha256="B" * 64),
        lambda v: v["selection"].update(sha256="short"),
        lambda v: v["report"]["branches"][0]["attempts"][-1].update(passed=False),
        lambda v: v["report"]["branches"][0]["attempts"][-1].update(sha256="c" * 64),
        lambda v: v["report"]["branches"].append(
            {"name": "A", "attempts": [{"passed": True, "sha256": SHA}]}
        ),
        lambda v: v["report"]["branches"].append(
            {"name": "A", "attempts": [{"passed": False, "sha256": SHA}]}
        ),
        lambda v: v["report"]["branches"][0].update(name="B"),
        lambda v: v["report"]["branches"][0].update(attempts=[]),
        lambda v: v.pop("report"),
        lambda v: v.pop("selection"),
        lambda v: v.pop("run_id"),
        lambda v: v.pop("approved_by"),
    ],
)
def test_selected_invalid(mutate):
    ver = _sel_ver()
    mutate(ver)
    v = task_view(_stream(versions=[ver]), "r1")
    assert v["state"] == "unknown" and v["lane"] == "review" and v["delivery"] == "none"


def test_unordered_versions():
    versions = [
        {"number": 3, "stage": "running", "run_id": "run_3", "spent": 1},
        {"number": 1, "stage": "review", "run_id": "run_1"},
        {"number": 2, "stage": "queued", "run_id": "run_2"},
    ]
    v = task_view(_stream(version=3, versions=versions), "r1")
    assert v["state"] == "running" and v["run_ids"] == ["run_1", "run_2", "run_3"]


def test_missing_history():
    v = task_view({"id": SID, "version": 1}, "r1")
    assert v["state"] == "unknown" and v["lane"] == "review" and v["delivery"] == "none"


def test_malformed_children():
    versions = ["bad", {"number": 1, "stage": "review", "run_id": "run_1"}, {"x": 1}, None]
    v = task_view(_stream(version=1, versions=versions), "r1")
    assert v["state"] == "review" and v["run_ids"] == ["run_1"]


def test_ambiguous_duplicate_number():
    versions = [{"number": 1, "stage": "review"}, {"number": 1, "stage": "approved"}]
    v = task_view(_stream(version=1, versions=versions), "r1")
    assert v["state"] == "unknown" and v["lane"] == "review"


def test_no_matching_version():
    v = task_view(_stream(version=1, versions=[{"number": 2, "stage": "review"}]), "r1")
    assert v["state"] == "unknown"


def test_selection_older_version_no_leak():
    old = _sel_ver()
    old["number"] = 1
    cur = {"number": 2, "stage": "running", "spent": 0}
    v = task_view(_stream(version=2, versions=[old, cur]), "r1")
    assert v["state"] == "running" and v["delivery"] == "none"


def test_duplicate_run_ids_unique():
    versions = [
        {"number": 1, "stage": "review", "run_id": "run_1"},
        {"number": 2, "stage": "queued", "run_id": "run_1"},
        {"number": 3, "stage": "running", "run_id": "run_2"},
    ]
    v = task_view(_stream(version=3, versions=versions), "r1")
    assert v["run_ids"] == ["run_1", "run_2"]


def test_no_mutation():
    s = _stream("review", run_id="run_1")
    original = copy.deepcopy(s)
    task_view(s, "r1")
    assert s == original


def test_no_new_id_and_constants():
    v = task_view(_stream("review"), "r1")
    assert v["id"] == SID and v["project"] == "vercel/ms"
    assert v["blueprint"] == "fortnight" and v["blueprint_version"] == 1
    assert v["environment"] == "local-fork" and v["revision"] == "r1"


def test_same_id_across_revisions():
    s = _stream("review")
    assert task_view(s, "r1")["id"] == task_view(s, "r2")["id"] == SID


def test_invalid_stream_id():
    v = task_view({"id": "bad", "version": 1, "versions": []}, "r1")
    assert v["state"] == "unknown" and v["id"] == ""


def test_invalid_version_number():
    v = task_view({"id": SID, "version": "1", "versions": []}, "r1")
    assert v["state"] == "unknown"


def test_version_number_bool():
    v = task_view({"id": SID, "version": True, "versions": []}, "r1")
    assert v["state"] == "unknown"


def test_version_number_float():
    v = task_view({"id": SID, "version": 1.0, "versions": []}, "r1")
    assert v["state"] == "unknown"


def test_integration(line, cloud):  # noqa: F811
    path, ref = create(line)
    stream = get(line, path).json()
    assert stream["task"]["id"] == stream["id"]
    assert stream["task"]["project"] == "vercel/ms"
    assert stream["task"]["revision"] is not None
    items = get(line).json()["items"]
    row = next(i for i in items if i["id"] == stream["id"])
    assert row["task"] == stream["task"]
    get(line, path, role="other", expect=404)
    after = get(line, path).json()
    assert after.get("runs") == stream.get("runs")
    assert after["task"] == stream["task"]
