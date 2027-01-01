"""Exercise the operator, project approvals and worker from an empty production target."""

import hashlib
import json

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_host import Runtime

from server.hub import operator
from server.hub.identity import Problem, digest
from server.hub.runtime import Hosting
from server.hub.worker import Worker
from server.hub_build import PG


def service(letter="a", **changes):
    return dict(
        dict(image="sha256:" + letter * 64, command=[], config_refs={}, migrations=[], depends_on=[]),
        **changes,
    )


def plan(h, **changes):
    return dict(
        dict(
            project_id=h.pid,
            environment_id=h.eid,
            generation=1,
            service_id=h.sid,
            from_version=None,
            services={"api": service()},
        ),
        **changes,
    )


def evidence(h, stage, **changes):
    return dict(
        dict(
            project_id=h.pid,
            environment_id=h.eid,
            generation=1,
            feature="release",
            revision_id=stage["revision_id"],
            launch_digest=stage["launch_digest"],
            passed=True,
            checks={key: "local-test-" + key for key in operator.REQUIREMENTS["release"][1]},
        ),
        **changes,
    )


@pytest.fixture
def invoke(hub, monkeypatch, tmp_path, capsys):
    h = hub
    monkeypatch.setenv("RELAY_DATABASE_URL", h.database.url)

    def run(body, *, actor=None, sha=None, fail=False):
        capsys.readouterr()
        path = tmp_path / "input.json"
        raw = json.dumps(body).encode()
        path.write_bytes(raw)
        command = (
            ["activate", "--feature", "release", "--receipt"]
            if "feature" in body
            else ["stage-release", "--manifest"]
        )
        argv = [
            "--project",
            h.pid,
            "--actor",
            actor or h.owner,
            *command,
            str(path),
            "--sha256",
            sha or hashlib.sha256(raw).hexdigest(),
        ]
        result = operator.main(argv)
        output = capsys.readouterr()
        assert result == int(fail), output
        if fail:
            assert (
                not output.out and output.err.startswith("error:") and h.database.url not in output.err
            )
        else:
            return json.loads(output.out)

    return run


class Route(Runtime):
    def __init__(self, h):
        super().__init__()
        self.scope = (h.pid, h.eid, 1)
        self.wrong_version = False
        self.tls = True

    def inspect(self, desired):
        return dict(
            ready=True,
            tls=self.tls,
            synthetic_only=True,
            target=self.current,
            services={
                name: dict(
                    ready=True,
                    version="wrong" if self.wrong_version else digest(spec),
                    image=spec["image"],
                )
                for name, spec in desired["services"].items()
            },
        )


def path(h, stage):
    return h.path + "/deployments/" + stage["deployment_id"]


def approve(h, stage, *, version=1, **opts):
    review = next(r for r in h.get("")["reviews"] if r["target_id"] == stage["deployment_id"])
    return h.post(
        path(h, stage) + "/actions",
        dict(action="approve_deployment", version=version, review_id=review["id"], environment_id=h.eid),
        **opts,
    )


def test_launch_and_normal_update_have_separate_gates(hub, invoke):
    h = hub
    route = Route(h)
    worker = Worker(
        h.database, "launch", {"deploy": Hosting(h.database, lambda _: route, local_lab=True)}
    )
    staged = invoke(plan(h))
    assert invoke(plan(h)) == staged
    assert len(h.get("")["reviews"]) == 1
    details = h.get(path(h, staged))
    assert [e["message"] for e in details["events"]] == ["Release submitted for production approval."]
    assert not details["actions"] and not details["from_version"]
    assert "First launch" in details["evidence"][0] and service()["image"] in details["evidence"][1]
    approve(h, staged, status=409)
    proof = evidence(h, staged)
    regular = {k: v for k, v in proof.items() if k != "launch_digest"}
    invoke(regular, fail=True)
    invoke(dict(proof, launch_digest="d" * 64), fail=True)
    invoke(dict(proof, generation=2), fail=True)
    invoke(dict(proof, checks={}), fail=True)
    assert not invoke(proof)["replay"] and invoke(proof)["replay"]
    other = invoke(plan(h, services={"api": service("c")}))
    approve(h, other, status=409)
    approve(h, staged, token=h.dev, status=409)
    assert not route.launched and worker.tick() is None
    review = next(r for r in h.get("")["reviews"] if r["target_id"] == staged["deployment_id"])
    decision = dict(action="approve_deployment", version=1, review_id=review["id"], environment_id=h.eid)
    for _ in range(2):
        h.post(path(h, staged) + "/actions", decision, key="launch")
    h.post(
        h.path + "/services",
        {"name": "db", "kind": "postgres", "source": {"type": "managed"}},
        status=409,
    )
    job = worker.tick()
    assert job["status"] == "completed" and len(route.launched) == 1
    assert worker.tick(job["id"]) is None and not h.get("")["reviews"]
    assert h.get(path(h, other))["status"] == "superseded"
    assert h.get(path(h, staged))["status"] == "deployed"
    assert [e["message"] for e in h.get(path(h, staged))["events"]] == [
        "Release submitted for production approval.",
        "Owner approved the release. Deployment queued.",
        "Deployment verified against the approved revision.",
    ]
    invoke(proof, fail=True)
    invoke(plan(h), fail=True)
    update = invoke(plan(h, from_version=staged["revision_id"], services={"api": service("b")}))
    assert "launch_digest" not in update
    approve(h, update, status=409)
    invoke(regular)
    approve(h, update)
    assert worker.tick()["status"] == "completed" and len(route.switched) == 1


def test_initial_scope_and_catalog_change(hub, invoke):
    h = hub
    invoke(plan(h), actor=h.user, fail=True)
    invoke(plan(h), sha="a" * 64, fail=True)
    invoke(plan(h, generation=True), fail=True)
    invoke(plan(h, services={"api": service(image="api:latest")}), fail=True)
    invoke(plan(h, from_version="old"), fail=True)
    invoke(plan(h, project_id="other"), fail=True)
    invoke(plan(h, approve=True), fail=True)
    h.post(h.path + "/services", {"name": "db", "kind": "postgres", "source": {"type": "managed"}})
    invoke(plan(h), fail=True)
    invoke(plan(h, services={"api": service(), "db": service("c")}), fail=True)
    body = plan(h, services={"api": service(depends_on=["db"]), "db": service(image=PG)})
    stage = invoke(body)
    invoke(evidence(h, stage))
    with h.database.connect() as db:
        db.execute(
            "UPDATE hub_service SET version=version+1 WHERE project_id=%s AND name='db'", (h.pid,)
        )
    approve(h, stage, status=409)
    invoke(evidence(h, stage), fail=True)
    replacement = invoke(body)
    assert replacement["launch_digest"] != stage["launch_digest"]
    approve(h, replacement, status=409)
    with h.database.connect() as db:
        db.execute(
            "INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,'{}')",
            (h.pid, "hosting/" + h.eid + "/1"),
        )
    invoke(body, fail=True)


def test_queued_launch_revoked_before_worker_can_be_reviewed_again(hub, invoke):
    h = hub
    route = Route(h)
    worker = Worker(
        h.database, "launch", {"deploy": Hosting(h.database, lambda _: route, local_lab=True)}
    )
    stage = invoke(plan(h))
    invoke(evidence(h, stage))
    approve(h, stage)
    assert (
        operator.main(["--project", h.pid, "--actor", h.owner, "disable", "--feature", "release"]) == 0
    )
    assert worker.tick() is None and not route.launched
    assert h.get(path(h, stage))["status"] == "review"
    assert h.get(path(h, stage))["events"][-1]["message"].startswith("Dispatch cancelled.")
    assert invoke(plan(h)) == stage
    invoke(evidence(h, stage))
    approve(h, stage, status=409)
    approve(h, stage, version=3)
    assert worker.tick()["status"] == "completed"


def test_reconciliation_rejects_wrong_service_version_tls_and_scope(hub, invoke):
    h = hub
    route = Route(h)
    stage = invoke(plan(h))
    invoke(evidence(h, stage))
    approve(h, stage)
    route.wrong_version = True
    worker = Worker(
        h.database, "launch", {"deploy": Hosting(h.database, lambda _: route, local_lab=True)}
    )
    job = worker.tick()
    assert job["status"] == "held"
    detail = h.get(path(h, stage))
    assert detail["evidence"][-1].startswith("Outcome unknown.")
    assert detail["events"][-1]["message"].endswith("Awaiting reconciliation.")
    assert worker.reconcile(h.pid, job["id"]) is None
    route.wrong_version = False
    route.tls = False
    assert worker.reconcile(h.pid, job["id"]) is None
    route.tls = True
    route.scope = (h.pid, h.eid, 2)
    with pytest.raises(Problem):
        worker.reconcile(h.pid, job["id"])
    route.scope = (h.pid, h.eid, 1)
    assert h.get(path(h, stage))["status"] == "queued"
    assert worker.reconcile(h.pid, job["id"])["actual"]["ready"]
    detail = h.get(path(h, stage))
    assert not any(s.startswith("Outcome unknown.") for s in detail["evidence"])
    assert len(detail["events"]) == 4
    assert h.get(path(h, stage))["status"] == "deployed" and len(route.launched) == 1


@pytest.mark.parametrize(
    "case",
    [
        "wrong_version",
        "tls",
        "image",
        "not_ready",
        "rollback_lost",
        "failed_source",
        "uncertain",
        "drift",
        "switch_lost",
        "not_switched",
        "stale_fallback",
    ],
)
def test_drain_only_after_confirming_the_running_release(hub, invoke, case):
    h = hub
    route = Route(h)
    driver = Hosting(h.database, lambda _: route, local_lab=True)
    worker = Worker(h.database, "deploy-test", {"deploy": driver})
    stage = invoke(plan(h))
    proof = evidence(h, stage)
    invoke(proof)
    approve(h, stage)
    assert worker.tick()["status"] == "completed"
    source = route.current
    update = invoke(plan(h, from_version=stage["revision_id"], services={"api": service("b")}))
    invoke({k: v for k, v in proof.items() if k != "launch_digest"})
    approve(h, update)
    switch, inspect = route.switch, route.inspect

    def change(old, new):
        if case == "not_switched":
            raise TimeoutError
        switch(old, new)
        if case == "switch_lost" or (case == "rollback_lost" and new == source):
            raise TimeoutError

    def report(rev):
        info = inspect(rev)
        if route.current != source:
            if case == "wrong_version":
                info["services"]["api"]["version"] = "old"
            if case in {"tls", "rollback_lost", "failed_source"}:
                info["tls"] = False
            if case == "image":
                info["services"]["api"]["image"] = service()["image"]
            if case == "not_ready":
                info["services"]["api"]["ready"] = False
            if case == "uncertain":
                raise TimeoutError
            if case == "drift":
                route.current = "unknown"
        elif case == "failed_source":
            info["tls"] = False
        return info

    route.inspect, route.switch = report, change
    if case == "stale_fallback":
        with h.database.connect() as db, db.transaction():
            db.execute(
                """UPDATE hub_external_state SET state=state-'revision'
                WHERE project_id=%s AND scope=%s""",
                (h.pid, "hosting/" + h.eid + "/1"),
            )
    if case == "rollback_lost":
        apply = driver.apply

        def lose(*args):
            assert apply(*args)["actual"]["rejected"]
            raise TimeoutError

        driver.apply = lose
    job = worker.tick()
    if case in {"uncertain", "failed_source", "drift", "not_switched", "stale_fallback"}:
        assert job["status"] == "held" and not route.retired
        assert h.get(path(h, update))["status"] == "queued"
        assert worker.tick(job["id"]) is None
        if case != "uncertain":
            assert worker.reconcile(h.pid, job["id"]) is None
        if case in {"not_switched", "stale_fallback"}:
            assert not route.switched
        return
    if case == "rollback_lost":
        assert job["status"] == "held"
        assert worker.reconcile(h.pid, job["id"])["actual"]["rejected"]
    else:
        assert job["status"] == "completed"
    if case == "switch_lost":
        assert route.switched == [route.current] and route.retired == [source]
        details = h.get(path(h, update))
        assert details["status"] == "deployed"
        assert f"Verified running image · {service('b')['image']}" in details["evidence"]
        assert not any("running image" in s for s in h.get(path(h, stage))["evidence"])
    else:
        assert route.switched == [route.launched[-1], source]
        assert route.current == source and route.retired == [route.launched[-1]]
        assert h.get(path(h, update))["status"] == "rejected"
        assert h.get(path(h, update))["events"][-1]["message"].startswith("Release rejected.")
    assert worker.reconcile(h.pid, job["id"])["actual"]["target"] == route.current
    with h.database.connect() as db:
        live = db.execute("SELECT revision_id FROM hub_environment WHERE id=%s", (h.eid,)).fetchone()
        assert live["revision_id"] == (update if case == "switch_lost" else stage)["revision_id"]
        assert not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()
