import copy

import pytest

from scripts import hub_refund_lab as lab


def good():
    evidence = {
        "dev_before": lab.CLEAN,
        "dev_after": lab.CLEAN,
        "statuses": ["passed", "failed"],
        "points": {"fork": "p", "qa": ["p", "p"]},
        "diffs": {},
        "digests": {},
        "dev_network": "dev",
    }
    for name, count in (("reproduction", 2), ("candidate1", 2), ("candidate2", 1)):
        ids = ["request-a", "request-b"][:count]
        image = "sha256:" + {"reproduction": "a", "candidate1": "b", "candidate2": "c"}[name] * 64
        evidence[name] = dict(
            orders=[[1105, "refunded"], [1106, "paid"]],
            refunds=count,
            effects=count,
            queue=0,
            done=count,
            processed=count,
            accepted=count,
            network=name,
            ledger=[[1105, 500, key] for key in ids],
            processed_ids=[[1105, key] for key in ids],
            worker_log=["processed 1105 " + key for key in ids],
            test_passed=count == 1,
            page=True,
            migration=True,
            image=image,
            initial=lab.CLEAN,
        )
        variant = "original" if name == "reproduction" else name
        evidence["digests"][name] = {"tree": lab.tree_digest(lab.fixture(variant)), "build_image": image}
    evidence["dev_image"] = evidence["reproduction"]["image"]
    for name in ("candidate1", "candidate2"):
        evidence["diffs"][name] = lab.diff(lab.fixture("original"), lab.fixture(name))
    return copy.deepcopy(evidence)


def test_accepts_complete_evidence():
    lab.verify(good())


@pytest.mark.parametrize(
    "path,value",
    [
        (("statuses",), ["failed", "passed"]),
        (("digests", "candidate2", "tree"), "wrong"),
        (("digests", "candidate2", "build_image"), "sha256:wrong"),
        (("points", "qa"), ["p", "later"]),
        (("diffs", "candidate2", "migration.sql"), "unrelated"),
    ],
)
def test_rejects_status_or_digest(path, value):
    evidence = good()
    target = evidence
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        lab.verify(evidence)


@pytest.mark.parametrize("key", list(good()))
def test_rejects_missing_evidence(key):
    evidence = good()
    del evidence[key]
    with pytest.raises(ValueError):
        lab.verify(evidence)


@pytest.mark.parametrize(
    "name,key,value",
    [
        ("candidate1", "effects", 1),
        ("candidate2", "effects", 2),
        ("candidate2", "page", False),
        ("candidate2", "test_passed", False),
        ("reproduction", "processed", 1),
        ("dev_after", "effects", 1),
        ("candidate2", "accepted", True),
        ("candidate1", "network", "dev"),
        ("candidate2", "network", "candidate1"),
        ("candidate2", "ledger", [[1105, 499, "request-a"]]),
        ("candidate2", "processed_ids", [[1106, "request-a"]]),
        ("candidate2", "worker_log", ["processed 1105 request-b"]),
        ("candidate2", "initial", {"queue": 1}),
        ("candidate1", "image", "sha256:x"),
    ],
)
def test_rejects_wrong_outcome(name, key, value):
    evidence = good()
    evidence[name][key] = value
    with pytest.raises(ValueError):
        lab.verify(evidence)


@pytest.mark.parametrize("env,host", [({}, "tcp://example:2375"), ({"DOCKER_HOST": "x"}, "unix:///s")])
def test_rejects_nonlocal_docker(env, host):
    with pytest.raises(ValueError):
        lab.check_docker(env, host)


def test_fixtures_compile():
    for variant in ("original", "candidate1", "candidate2"):
        for name, data in lab.fixture(variant).items():
            if name.endswith(".py"):
                compile(data, name, "exec")


def test_synthetic_retry_has_static_input_and_no_workspace(monkeypatch):
    import json
    import os
    from pathlib import Path
    from types import SimpleNamespace

    from scripts import hub_refund_model as model

    proposal = {
        "conflict": "ON CONFLICT (order_id) DO NOTHING",
        "migration": "CREATE UNIQUE INDEX IF NOT EXISTS once ON refunds (order_id);",
        "check": "rows == 1 and effects == 1",
    }

    def run(command, *, cwd, env, **kwargs):
        assert not list(Path(cwd).iterdir()) and Path(cwd) != Path.cwd()
        assert env.keys() <= {"HOME", "PATH", "USER", "TMPDIR", "LANG"}
        assert command[-1] == model.PROMPT and "--trust-tools=" in command and "untrusted" in command
        assert kwargs["check"] and kwargs["timeout"] <= 100
        return SimpleNamespace(stdout="> " + json.dumps(proposal), stderr="Credits: 0.52 • Time")

    monkeypatch.setenv("FAKE_PRIVATE_INFO", "hidden")
    monkeypatch.setattr(model.subprocess, "run", run)
    result = model.generate()
    assert result == {"model": model.MODEL, "parts": proposal, "credits": 0.52}
    assert os.environ.get("FAKE_PRIVATE_INFO") not in str(result)
    evidence = good()
    evidence["proposal"] = result
    with pytest.raises(ValueError, match="digest mismatch"):
        lab.verify(evidence)
    files = lab.fixture("candidate2", result)
    assert proposal["migration"].encode() == files["migration.sql"]
    evidence["digests"]["candidate2"]["tree"] = lab.tree_digest(files)
    evidence["diffs"]["candidate2"] = lab.diff(lab.fixture("original"), files)
    lab.verify(evidence)
    for key, value in (
        ("check", "True"),
        ("conflict", "ON CONFLICT (request_id) DO NOTHING"),
        ("migration", proposal["migration"] + " SELECT 1;"),
        ("extra", "app"),
    ):
        with pytest.raises(ValueError):
            model.parse(json.dumps(proposal | {key: value}), "")
    with pytest.raises(ValueError):
        model.parse(json.dumps(proposal) * 2, "")
