import sqlite3
from types import SimpleNamespace

import pytest

from scripts.hub_build import lab_sources
from scripts.hub_delivery import LocalPulls, example, exercise
from server.hub_delivery import (
    DeliveryError,
    Journal,
    apply,
    binding,
    file_map,
    integration_target,
    merge_check,
    observe,
)


def test_offline_git_end_to_end(tmp_path):
    receipt = exercise(tmp_path)
    assert receipt["unapproved_writes"] == 0
    assert receipt["reconciled"]["pr"]["draft"] is False
    assert receipt["writes"] == 2 and receipt["updated"]["pr"]["number"] == 1
    assert [x["previous"]["status"] for x in receipt["checks"]] == ["pending", "pending"]
    assert receipt["closed"]["state"] == "closed" and receipt["conflict_preserved"]
    assert receipt["production_deployments"] == 0 and not receipt["real_github"]


@pytest.mark.parametrize(
    "damage",
    [
        "file",
        "missing",
        "report",
        "candidate_id",
        "digest",
        "tree",
        "unaccepted",
        "generation",
        "repository",
        "write_repo_id",
        "member_version",
        "service_version",
        "actor_version",
        "role",
        "branch",
        "task_id",
        "approval",
        "revoked",
    ],
)
def test_denial_precedes_any_provider_access(damage, tmp_path):
    provider = SimpleNamespace(source=lab_sources()[0]["api"], original="a" * 40, main={})
    candidate, grant, files = example(provider)
    approval = binding(candidate, grant)
    if damage == "file":
        files["app/data.json"] = b"replacement"
    elif damage == "missing":
        files.pop("tests/case.json")
    elif damage == "unaccepted":
        candidate["accepted"] = None
    elif damage == "report":
        candidate["report"]["passed"] = False
    elif damage == "tree":
        candidate["manifest"]["migrations"].append("v2")
    elif damage == "digest":
        candidate["digest"] = "0" * 64
    elif damage == "repository":
        grant["source"]["repo_id"] = 101
    elif damage == "branch":
        grant["source"]["branch"] = "other"
    elif damage == "approval":
        approval["version"] = 400
    elif damage == "revoked":
        grant["active"] = False
    else:
        grant[damage] = 2
    with pytest.raises(DeliveryError):
        apply(Journal(tmp_path / "journal"), candidate, approval, lambda: grant, provider, files=files)


@pytest.mark.parametrize(
    "path", ["outside", "src/../other", "src//a", "/src/a", "src/.git/config", "src"]
)
def test_scoped_paths(path):
    with pytest.raises(DeliveryError):
        file_map({path: b"data"}, "src")


def test_revocation_between_lookup_and_dispatch(tmp_path):
    provider = LocalPulls(tmp_path / "remote", lab_sources()[0]["api"])
    item, grant, files = example(provider)
    approval = binding(item, grant)
    grants = iter([grant, grant | {"active": False}])
    with pytest.raises(DeliveryError, match="Revoked"):
        apply(Journal(tmp_path / "journal"), item, approval, lambda: next(grants), provider, files=files)
    assert provider.writes == 0


def test_unknown_outcome_cannot_resend_even_after_restart(tmp_path):
    provider = LocalPulls(tmp_path / "remote", lab_sources()[0]["api"])
    item, grant, files = example(provider)
    approval = binding(item, grant)
    provider.lost = True

    def attempt():
        return apply(Journal(tmp_path / "journal"), item, approval, lambda: grant, provider, files=files)

    assert attempt()["status"] == "unknown"
    provider.hide_once = True
    assert attempt()["status"] == "unknown" and provider.writes == 1
    assert attempt()["status"] == "confirmed"
    provider.pr["number"] = 200
    with pytest.raises(DeliveryError, match="identity"):
        attempt()


def test_integration_requires_current_refs_and_real_protection():
    live = dict(
        repo_id=10,
        number=1,
        base_sha="a" * 40,
        head_sha="b" * 40,
        merge_tree="c" * 40,
        dependencies={"worker": "v17"},
        required_check=True,
    )
    record = dict(target=integration_target(live), passed=True)
    assert merge_check(live, record) == {"status": "passed", "required_check_verified": False}
    assert merge_check(live | {"strict": True}, record)["required_check_verified"]
    for change in (
        {"head_sha": "d" * 40},
        {"merge_tree": "e" * 40},
        {"dependencies": {"worker": "v18"}},
        {"base_sha": "c" * 40},
        {"number": 2},
        {"repo_id": 20},
    ):
        assert merge_check(live | change, record)["status"] == "pending"


def test_missing_duplicate_and_out_of_order_events_query_authoritative_main(tmp_path):
    mappings, grant = lab_sources()
    path = tmp_path / "outbox"
    for source in mappings.values():
        state = {"repo_id": source["repo_id"], "branch": "main", "state": "absent", "main_sha": "f" * 40}
        transport = SimpleNamespace(observe=lambda _: state)
        for n in range(3):
            result = observe(Journal(path), source, lambda: grant, transport, "a" * 40)
            assert result["suggest_new_base"] == (n == 0)
        state["state"] = "merged"
        with pytest.raises(DeliveryError, match="merge evidence"):
            observe(Journal(path), source, lambda: grant, transport, "a" * 40)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM base_requests").fetchone()[0] == 2
