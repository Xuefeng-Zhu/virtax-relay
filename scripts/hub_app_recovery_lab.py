"""Exercise R03 through real private containers and the incident response worker."""

import json
import time
from pathlib import Path
from uuid import uuid4

from server.hub import monitor, operations, telemetry
from server.hub.gateway_evidence import GatewayEvidence
from server.hub.identity import grant
from server.hub.response import Recovery
from server.hub.worker import Worker
from server.hub_host import require

from .hub_host_docker import wait
from .hub_recovery import FORMATS

HELD_REQUEST = """import json, ssl, sys
from urllib.error import HTTPError
from urllib.request import urlopen
domain, ca = json.load(sys.stdin)
try:
    with urlopen('https://' + domain + ':8443/orders',
                 data=b'{"id":1120,"shipping":"standard"}',
                 context=ssl.create_default_context(cadata=ca), timeout=3) as response:
        print(response.status)
except HTTPError as exc:
    print(exc.code)
"""


def run(database, actor, rt, services, prior, active):
    pid, eid, generation = rt.scope
    old_ids = rt.inventory()
    volumes = rt.volumes()
    before = rt.started("worker")

    def redis(*args):
        return rt._exec("redis", "redis-cli", "--raw", *args)

    def incident(service, current, action, destination, probe, *, lost=False):
        now = int(time.time())
        with database.connect() as db, db.transaction():
            access = grant(db, actor, pid)
            iid = operations.observe(
                db,
                pid,
                dict(
                    project_id=pid,
                    environment_id=eid,
                    service_id=services[service],
                    deployment_id=current,
                    id=uuid4().hex,
                    rule=service + "-" + action,
                    at=now,
                    **probe,
                ),
            )
            oid = monitor.respond(db, access, iid, now=now)["recover"]

        def policy(op):
            require(op["id"] == oid and op["intent"]["incident_id"] == iid, "Wrong incident")
            return dict(action=action, revision_id=destination, formats=FORMATS)

        driver = Recovery(database, None, policy, application_runtime=lambda _: rt)
        if lost:
            apply = driver.apply

            def interrupted(op, guard):
                receipt = apply(op, guard)
                require(receipt["recovery"] == "succeeded", "Rollback not confirmed")
                raise TimeoutError

            driver.apply = interrupted
        responder = Worker(database, "application-recovery", {"recover": driver})
        result = responder.tick(oid)
        if lost:
            require(result["status"] == "held", "Missing simulated interruption")
            epoch = rt._route(rt.inventory()["gateway"])
            fresh = Recovery(database, None, policy, application_runtime=lambda _: rt)
            receipt = Worker(database, "replacement", {"recover": fresh}).reconcile(pid, oid)
            require(epoch == rt._route(rt.inventory()["gateway"]), "Route changed on lookup")
        else:
            require(result["status"] == "completed", "Worker did not finish")
            receipt = result["receipt"]
        require(
            receipt
            and receipt["writer_generation"] == generation
            and receipt["revision_id"] == destination
            and responder.tick(oid) is None,
            "Missing or repeated application recovery",
        )
        with database.connect() as db:
            record = db.execute(
                "SELECT recovery,production_version FROM hub_incident WHERE id=%s", (iid,)
            ).fetchone()
            require(
                record["recovery"] == receipt["recovery"]
                and record["production_version"] == destination
                and not db.execute(
                    "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (eid,)
                ).fetchone(),
                "Incomplete incident projection",
            )
        return receipt

    # Only stop the leased Worker in the disposable production-shaped target.
    rt.docker("stop", "-t", "2", old_ids["worker"])
    running = rt.docker("inspect", "-f", "{{.State.Running}}", old_ids["worker"])
    require(running == "false", "Worker did not stop")
    require(rt.tls({"id": 1115, "shipping": "standard"})["created"], "No pending order")
    wait(lambda: redis("LLEN", "dispatch") == "1")
    restarted = incident("worker", active, "restart", active, dict(kind="process", running=False))
    require(
        restarted["recovery"] == "succeeded"
        and rt.started("worker") != before
        and rt.inventory() == old_ids,
        "Application restart replaced resources",
    )
    wait(lambda: rt.tls()["orders"] == [[1115, "shipped"]])
    for order in range(1116, 1119):
        require(rt.tls({"id": order, "shipping": "express"})["created"], "Duplicate order")
    wait(lambda: redis("LLEN", "dead") == "3")
    dead = redis("LRANGE", "dead", "0", "-1")
    rows = rt.tls()["orders"]
    require(
        [json.loads(line)["shipment_id"] for line in dead.splitlines()] == [1116, 1117, 1118]
        and rows[1:] == [[n, "incompatible"] for n in range(1116, 1119)],
        "Missing affected orders",
    )
    probe = dict(kind="sdk", affected=len(dead.splitlines()))
    rolled = incident("api", active, "rollback", prior, probe, lost=True)
    changed = rt.inventory()
    stable = {k: v for k, v in old_ids.items() if not k.startswith("api-")}
    require(
        rolled["recovery"] == "succeeded"
        and len(changed) == len(old_ids)
        and all(changed.get(k) == v for k, v in stable.items())
        and set(changed.values()) - set(old_ids.values()) == {changed[rolled["actual"]["target"]]}
        and rt.volumes() == volumes
        and rt.tls()["version"] == 41
        and rt.tls()["orders"] == rows
        and redis("LRANGE", "dead", "0", "-1") == dead,
        "Rollback changed data or unrelated services",
    )
    require(rt.tls({"id": 1119, "shipping": "express"})["created"], "Missing post-rollback order")
    wait(lambda: [1119, "shipped"] in rt.tls()["orders"])
    records = GatewayEvidence(database, rt).evidence(pid)
    require(records and all(r["revision_id"] == prior for r in records), "Missing recovered samples")
    parents = {
        (r["trace_id"], r["span_id"])
        for r in records
        if r["kind"] == "span" and r["service_id"] == services["web"]
    }
    children = {
        (r["trace_id"], r.get("parent_span_id"))
        for r in records
        if r["kind"] == "span" and r["service_id"] == services["api"]
    }
    require(parents and parents == children, "Unlinked recovered requests")
    telemetry.collect_once(database, actor, pid, lambda _: records)
    # Unknown live data formats must hold the route even when the policy claims compatibility.
    rt.docker("stop", "-t", "2", changed["worker"])
    invalid = '{"format":99,"order_id":1120}'
    require(redis("RPUSH", "dispatch", invalid) == "1", "Missing incompatible payload")
    held = incident("worker", prior, "restart", prior, dict(kind="process", running=False))
    require(held["recovery"] == "intervention" and held["alert"], "Missing recovery alert")
    gateway = changed["gateway"]
    rt.docker("restart", "-t", "1", gateway)
    wait(lambda: rt._exec("gateway", "test", "-f", "/tmp/recovery-hold") == "")
    request = json.dumps([rt.domain, Path(rt.directory, "ca.crt").read_text()]).encode()
    # Only retry connection establishment. A successful write must fail this drill.
    status = wait(lambda: rt._exec("observer", "python", "-c", HELD_REQUEST, data=request))
    require(
        status == "503"
        and rt._sql("SELECT count(*) FROM orders WHERE id=1120") == "0"
        and redis("LINDEX", "dispatch", "0") == invalid
        and redis("LRANGE", "dead", "0", "-1") == dead
        and rt.docker(
            "inspect", "-f", "{{.State.Running}}", changed["worker"], changed["cron"]
        ).splitlines()
        == ["false", "false"],
        "Hold discarded backlog or resumed writes",
    )
    return dict(
        restarted_worker=True,
        queued_then_shipped=1115,
        API_rollback=[42, 41],
        volumes_preserved=True,
        incident_orders=rows,
        dead_letters=3,
        lost_reply_reconciled=True,
        new_express_order_shipped=1119,
        recovered_linked_requests=len(parents),
        incompatible_live_queue=held["recovery"],
        hold_survived_gateway_restart=True,
        held_write_status=int(status),
    )
