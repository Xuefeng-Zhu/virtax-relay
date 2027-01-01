"""Application recovery updates the service catalog and diagnostic binding together."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_gateway_evidence import REV, deployed, row
from test_hub_tracking import add
from test_hub_workflow import prepare, release

from server.db import uid
from server.hub import monitor, operations
from server.hub.gateway_evidence import GatewayEvidence
from server.hub.identity import Problem, digest, grant
from server.hub.runtime import recovery_observations, service_observations
from server.hub.worker import Worker


def observation():
    actual = deployed()
    actual["runtime"] = "local-docker"
    actual["gateway"].update(container_id=digest("gateway"), inventory=digest("inventory"))
    return actual


@pytest.mark.parametrize(
    "drift",
    ["project_id", "environment_id", "revision_id", "generation", "writer", "image", "target", "epoch"],
)
def test_invalid_observation_does_not_project_services(drift):
    actual = observation()
    env = dict(project_id="project", id="prod", generation=2, observed={})
    receipt = dict(actual=actual, writer_generation=2)
    if drift == "writer":
        receipt["writer_generation"] += 1
    elif drift == "image":
        actual["services"]["redis"]["image"] = "unexpected"
    elif drift == "epoch":
        del actual["gateway"]["epoch"]
    else:
        actual[drift] = "unexpected"
    db = Mock()
    with pytest.raises(Problem):
        recovery_observations(db, env, receipt, REV)
    db.execute.assert_not_called()


@pytest.mark.parametrize("state", ["succeeded", "failed", "intervention"])
def test_recovered_services_and_gateway_replace_the_deployment_binding(hub, state):
    h = hub
    web = add(h, "web", "web")
    add(h, "cron", "api")
    for name, kind, source in (
        (
            "worker",
            "app",
            dict(type="image", image="relay/worker@" + REV["services"]["worker"]["image"]),
        ),
        ("pg", "postgres", dict(type="managed", mode="strict")),
        ("redis", "redis", dict(type="managed", mode="persistent")),
    ):
        h.post(h.path + "/services", dict(name=name, kind=kind, source=source))
    prepare(h)
    actual = dict(observation(), project_id=h.pid, environment_id=h.eid, generation=1)
    with h.database.connect() as db, db.transaction():
        rid = release(db, h, 41)
        incident = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=500,
                id="stopped",
                kind="process_exit",
            ),
        )
        oid = monitor.respond(db, grant(db, h.owner, h.pid), incident, now=500)["recover"]
        old = dict(actual, gateway=dict(actual["gateway"], epoch="2" * 32))
        env = dict(project_id=h.pid, id=h.eid, generation=1)
        prior = service_observations(db, env, old, REV)
        prior[web]["status"] = "degraded"
        db.execute("UPDATE hub_environment SET observed=%s WHERE id=%s", (Jsonb(prior), h.eid))
        db.execute(
            """INSERT INTO hub_operation(id,project_id,kind,actor_id,actor_version,member_version,
            environment_id,generation,request_key,digest,intent,status,created_at,receipt)
            SELECT %s,project_id,'deploy',actor_id,actor_version,member_version,environment_id,
            generation,'earlier',digest,'{}','completed',created_at-interval '1 second',%s
            FROM hub_operation WHERE id=%s""",
            (uid("op"), Jsonb(dict(actual=old)), oid),
        )

    def apply(op, guard):
        guard()
        return dict(
            operation_id=oid,
            digest=op["digest"],
            generation=1,
            writer_generation=1,
            external_id="recovery/" + oid,
            host_id="local",
            revision_id=rid,
            recovery=state,
            alert="private diagnostics",
            actual=actual,
        )

    driver = SimpleNamespace(apply=apply, project=monitor.project)
    result = Worker(h.database, "local", {"recover": driver}).tick(oid)
    assert result["status"] == "completed"
    now = int(time.time())
    read = Mock(return_value=[row(1, observed_at=now, epoch="2" * 32), row(2, observed_at=now)])
    reader = SimpleNamespace(scope=(h.pid, h.eid, 1), request_samples=read)
    provider = GatewayEvidence(h.database, reader)
    with h.database.connect() as db:
        messages = [
            r["message"]
            for r in db.execute(
                "SELECT message FROM hub_activity WHERE project_id=%s AND target_id=%s",
                (h.pid, incident),
            )
        ]
    assert not any("private diagnostics" in m for m in messages)
    assert sum(m.startswith("Automatic recovery stopped.") for m in messages) == int(
        state == "intervention"
    )
    if state != "succeeded":
        # Reject both an untrusted observation and a fallback to the previous
        # deployment even when its generation, images and revision still match.
        assert provider.evidence(h.pid) == []
        read.assert_not_called()
        if state == "intervention":
            services = h.get(h.path + "/services")["items"]
            assert len(services) == 6
            assert all(s["status"] == "degraded" and s["health"] == "unknown" for s in services)
        return
    services = h.get(h.path + "/services")["items"]
    assert len(services) == 6 and all(s["status"] == "ready" for s in services)
    assert next(s for s in services if s["id"] == web)["dependencies"] == [
        dict(service_id=h.sid, kind="declared")
    ]
    log, span = provider.evidence(h.pid)
    assert log["span_id"] == span["span_id"] == f"{2:016x}"
    assert log["revision_id"] == rid
    read.assert_called_once_with(actual)
