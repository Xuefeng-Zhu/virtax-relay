"""Independent acceptance criteria for the two local software projects."""

import hashlib
import json

import pytest
import test_cloud

from server.controller import Conflict
from server.factory import acceptance

directory = test_cloud.directory
cloud = test_cloud.cloud

TIMERS = dict(
    title="Parse compound durations",
    task="duration",
    model="fixture",
    budget=1,
    deadline_seconds=600,
    pool_generation=1,
    brief=dict(
        project="synthetic/timers",
        goal="Add seconds and minutes.",
        examples=[
            dict(input="2m15s", expected="135000"),
            dict(input="5soops", expected="ValueError"),
        ],
    ),
)
PARKING = TIMERS | dict(
    title="Cap the daily fee",
    task="fee",
    brief=dict(
        project="synthetic/parking",
        goal="Apply the daily cap.",
        examples=[
            dict(input=m, expected=c) for m, c in [("46", "250"), ("226", "1000"), ("1440", "1000")]
        ],
    ),
)
WRONG = TIMERS | dict(brief=TIMERS["brief"] | dict(examples=[dict(input="2m15s", expected="999")]))


def binding(branch):
    return dict(
        branch_id=branch["id"],
        generation=branch["generation"],
        artifact_sha256=branch["state"]["sha256"],
    )


def candidate(data, name="candidate-b"):
    return next(b for b in data["run"]["branches"] if b["name"] == name)


def test_reject_bad_requirements_before_admission(cloud):
    cloud.link()
    b = TIMERS["brief"]
    for change in [
        dict(model="recorded", task="fee", brief=PARKING["brief"]),
        dict(task="fee"),
        dict(priority="urgent"),
        dict(pool_generation=None),
        dict(brief=b | dict(goal=" \n ")),
        dict(brief=b | dict(goal="x" * 241)),
        dict(brief=b | dict(project="other/project")),
        dict(brief=b | dict(examples=[])),
        dict(brief=b | dict(examples=b["examples"] * 2)),
        dict(brief=b | dict(examples=[dict(input=str(n), expected="2") for n in range(6)])),
        dict(brief=b | dict(file="other.py")),
        dict(spec_sha256="a" * 64),
    ]:
        cloud.new(expected=422, **(TIMERS | change))
    for spec, raw, expected in [
        (TIMERS, "2s", 2000),
        (TIMERS, "bad input", "0"),
        (TIMERS, "", "1"),
        (TIMERS, "1" * 33, "0"),
        (TIMERS, "1s", "1" * 41),
        (TIMERS, "1s", "01"),
        (PARKING, "1441", "0"),
        (PARKING, "01", "0"),
        (PARKING, "46", "ValueError"),
    ]:
        brief = spec["brief"] | dict(examples=[dict(input=raw, expected=expected)])
        cloud.new(expected=422, **(spec | dict(brief=brief)))
    assert not cloud.get()["jobs"]


def test_contract_rejects_green_regression_and_pins_revision(cloud):
    q = cloud
    q.new(expected=409, **TIMERS)
    q.link()
    q.new("read", expected=403, **TIMERS)
    rid = q.new(key="revision-one", **WRONG)
    assert q.new(key="revision-one", **WRONG) == rid
    q.new(key="revision-one", expected=409, **TIMERS)
    q.drain()
    first = q.get(rid)
    winner = candidate(first)
    assert winner["state"]["passed"] == winner["state"]["total"] == 8
    result = next(i for i in first["acceptance"]["branches"] if i["branch_id"] == winner["id"])
    assert result["checks"] == [dict(input="2m15s", expected="999", actual="135000", ok=False)]
    q.action(rid, "select", expected=409, **binding(winner))
    q.action(rid, "select", account="read", expected=403, **binding(winner))
    q.action(rid, "cancel")
    q.drain()
    run = q.get(rid)["run"]
    assert not run["selected"] and not run["receipts"] and run["budget"]["spent"] == 0
    new = q.new("owner", **TIMERS)
    q.drain()
    second = q.get(new, "read")
    assert new != rid
    assert second["acceptance"]["base_sha256"] == first["acceptance"]["base_sha256"]
    assert first["acceptance"]["spec_sha256"] != second["acceptance"]["spec_sha256"]
    assert candidate(second)["state"]["sha256"] == winner["state"]["sha256"]
    assert q.get(rid)["acceptance"] == first["acceptance"]
    q.get(new, "other", expected=404)
    assert not q.get(account="blue")["jobs"]


@pytest.mark.parametrize("spec", [TIMERS, PARKING])
def test_same_revision_through_review_and_lost_ack(cloud, spec):
    q = cloud
    q.link()
    rid = q.new(**spec)
    q.drain()
    detail = q.get(rid)
    review = detail["acceptance"]
    main = candidate(detail, "main")
    assert review["base_sha256"] == hashlib.sha256(main["state"]["source"].encode()).hexdigest()
    raw = json.dumps(spec["brief"], sort_keys=True, separators=(",", ":")).encode()
    assert review["spec_sha256"] == hashlib.sha256(raw).hexdigest()
    win = candidate(detail)
    checks = next(i for i in review["branches"] if i["branch_id"] == win["id"])
    assert checks["passed"] == checks["total"] == len(spec["brief"]["examples"])
    assert checks["checks"] == [
        e | dict(actual=e["expected"], ok=True) for e in spec["brief"]["examples"]
    ]
    q.action(rid, "select", expected=409, **binding(candidate(detail, "candidate-a")))
    exact = binding(win)
    q.action(rid, "select", expected=409, **(exact | dict(generation=win["generation"] + 1)))
    q.action(rid, "select", **exact)
    q.drain()
    data = q.get(rid)
    assert not data["run"]["receipts"]
    path = f"/api/runs/{rid}/artifact"
    file = q.client.get(path, headers=q.auth["read"])
    assert (
        file.status_code == 200 and hashlib.sha256(file.content).hexdigest() == exact["artifact_sha256"]
    )
    assert q.client.get(path, headers=q.auth["other"]).status_code == 404
    exact.update(
        policy_version=data["run"]["policy"]["version"], base_revision=data["run"]["ci"]["base_revision"]
    )
    q.action(rid, "approve", **exact)
    q.drain()
    run = q.get(rid)["run"]
    assert not run["receipts"] and not run["budget"]["spent"]
    exact.update(approval_id=run["operations"][-1]["id"], simulate="lost_ack")
    q.action(rid, "publish", key="one-publication", **exact)
    assert q.tick()
    q.advance_retry(rid)
    q.drain()
    assert q.action(rid, "publish", key="one-publication", **exact) == rid
    run = q.get(rid)["run"]
    assert len(run["receipts"]) == run["budget"]["spent"] == 1
    assert len([op for op in run["operations"] if op["kind"] == "publish"]) == 1
    q.action(rid, "cleanup")
    q.drain()
    assert q.get(rid)["acceptance"] == review


def test_renewed_grant_and_policy_do_not_rewind_the_spec(cloud):
    q = cloud
    q.link()
    rid = q.new(**TIMERS)
    q.drain()
    before = q.get(rid)
    q.action(rid, "pause")
    q.drain()
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.action(rid, "resume", expected=409)
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    q.new(expected=409, **TIMERS)
    assert q.get(rid)["job"]["status"] == "paused"
    q.action(rid, "resume")
    q.drain()
    now = q.get(rid)
    assert now["acceptance"] == before["acceptance"]
    assert now["run"]["policy"]["version"] > before["run"]["policy"]["version"]
    assert now["job"]["placement"]["generation"] == 3
    q.action(rid, "revoke")
    q.action(rid, "select", expected=409, **binding(candidate(now)))
    assert not q.get(rid)["run"]["selected"]


def test_evidence_must_match_the_project_and_current_artifact(cloud):
    cloud.link()
    rid = cloud.new(**TIMERS)
    cloud.drain()
    data = cloud.get(rid)
    manifest = data["job"]["manifest"]
    row = candidate(data)
    for field in ("spec_sha256", "base_sha256"):
        with pytest.raises(Conflict):
            acceptance(manifest | {field: "0" * 64}, [row])
    for field, value in [
        ("source", "different"),
        ("tests", []),
        ("passed", True),
        ("strategy", "quick"),
    ]:
        with pytest.raises(Conflict):
            acceptance(manifest, [row | dict(state=row["state"] | {field: value})])


def test_observe_fork_replay_and_generation_fence(cloud):
    q = cloud
    q.link()
    rid = q.new(**TIMERS)

    def observe():
        snapshot = q.get(rid)
        observed = snapshot["acceptance"]["branches"]
        assert {r["branch_id"] for r in observed} == {b["id"] for b in snapshot["run"]["branches"]}
        return snapshot

    initial = observe()
    assert initial["acceptance"]["branches"] == []
    saw_fork = False
    while q.tick():
        detail = observe()
        if len(detail["run"]["branches"]) == 3:
            if candidate(detail)["state"]["sha256"] == detail["acceptance"]["base_sha256"]:
                saw_fork = True
    assert saw_fork and detail["job"]["status"] == "review"
    old = binding(candidate(detail))
    q.action(rid, "revoke")
    q.action(rid, "worker_loss", branch_id=old["branch_id"], generation=old["generation"])
    q.drain()
    restored = observe()
    fresh = binding(candidate(restored))
    assert restored["acceptance"] == detail["acceptance"]
    assert fresh["generation"] > old["generation"]
    assert not restored["run"]["policy"]["allowed"]
    q.action(rid, "select", expected=409, **fresh)
    q.action(rid, "grant")
    q.action(rid, "select", expected=409, **old)
    q.action(rid, "select", **fresh)
    q.drain()
    assert q.get(rid)["run"]["selected"]["generation"] == fresh["generation"]


def test_project_approval_cannot_outlive_policy(cloud):
    q = cloud
    q.link()
    rid = q.new(**PARKING)
    q.drain()
    initial = q.get(rid)
    exact = binding(candidate(initial))
    q.action(rid, "select", **exact)
    q.drain()
    exact.update(
        base_revision=initial["run"]["ci"]["base_revision"],
        policy_version=initial["run"]["policy"]["version"],
    )
    q.action(rid, "approve", **exact)
    q.drain()
    approved = q.get(rid)["run"]["operations"][-1]
    assert approved["kind"] == "approve" and approved["status"] == "succeeded"
    q.action(rid, "revoke")
    q.action(rid, "publish", expected=409, approval_id=approved["id"], **exact)
    q.action(rid, "grant")
    q.action(rid, "publish", expected=409, approval_id=approved["id"], **exact)
    q.drain()
    final = q.get(rid)["run"]
    assert final["policy"]["version"] > exact["policy_version"]
    assert not final["receipts"] and not final["budget"]["spent"]


def test_projects_are_not_a_native_or_legacy_dispatch_path():
    # The separate single-worker private gateway uses CloudManifest.
    from server.compute import CloudManifest
    from server.jobs import Manifest

    with pytest.raises(ValueError):
        CloudManifest.model_validate(TIMERS | dict(pool_id="linux"))
    with pytest.raises(ValueError):
        Manifest.model_validate({k: v for k, v in TIMERS.items() if k != "pool_generation"})
