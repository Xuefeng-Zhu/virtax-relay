"""I04 on a fresh synthetic Northwind source. The two retained Points are out of scope."""

import re
import secrets
import time
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from scripts.hub_virtax import console
from scripts.hub_virtax_development import INPUTS
from scripts.hub_virtax_install import COMMITTED_CRON
from scripts.hub_virtax_refund import Instrumented
from scripts.hub_virtax_refund_image import prepare
from scripts.hub_virtax_workspace import _check_vm
from server.db import uid
from server.hub import monitor, operations
from server.hub.identity import grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable, save_revision
from server.hub.points import Points
from server.hub.virtax import Runtime, Virtax
from server.hub.worker import Worker
from server.hub_build import revision
from server.hub_virtax import devices, require


class Diagnosis(Instrumented):
    def setup(self, root):
        self.overlay = prepare(probe_only=True)

    def diagnose(self, mid, challenge):
        self.t.verify()
        require(
            self.state["diagnosis_trial"] is True
            and re.fullmatch("[a-f0-9]{64}", challenge)
            and time.time() < self.t.layout["deadline"]
            and not self.c.port.list(),
            "Outside private observation window",
        )
        vm = self.owned_vm(mid)
        _check_vm(self, mid, vm.labels["hub-op"], vm.labels["hub-role"], self.trial)
        return console(self.client, mid, "diagnose", challenge)


def observe(lab, mid, challenge):
    sample = lab.diagnose(mid, challenge)
    identity = Runtime._identity(sample)
    expiry = sample.get("ttl_ms")
    require(
        sample.get("orders") == sample.get("backlog") == [1105]
        and sample.get("value") == "base"
        and sample.get("cache") == "pending"
        and identity["sync"] is False
        and sample.get("revision") == dict(INPUTS, cron=COMMITTED_CRON)
        and type(sample.get("clock_ms")) is int
        and isinstance(expiry, dict)
        and expiry.keys() == {"status", "dead"}
        and all(type(v) is int and v >= -1 for v in expiry.values()),
        "Incomplete diagnostic observation",
    )
    # 'sample' checks every PG row against 'incompatible' before returning its ID.
    return dict(
        memory=identity["memory"],
        disks=identity["markers"],
        revision=sample["revision"],
        postgres={str(k): "incompatible" for k in sample["orders"]},
        redis={"1105": sample["cache"]},
        pending=sample["backlog"],
        clock_ms=sample["clock_ms"],
        ttl_ms=expiry,
    )


def register(h, lab, host):
    """Register just this trial's guest and inject a severe signal into the monitor."""
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        enable(db, owner, "investigation", True, "synthetic incident only")
        rid = save_revision(db, h.pid, revision(lab.services))
        row = db.execute(
            """UPDATE hub_environment SET status='ready',revision_id=%s,observed=%s
            WHERE project_id=%s AND id=%s AND kind='production' AND status='unconfigured'
            RETURNING generation""",
            (rid, Jsonb({"host": host}), h.pid, h.eid),
        ).fetchone()
        require(row, "Expected an empty synthetic project")
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,environment_id,project_id,generation)
            VALUES ('vm',%s,%s,%s,%s)""",
            (lab.source.id, h.eid, h.pid, row["generation"]),
        )
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=monitor._seconds(db),
                id="synthetic-exit",
                kind="process_exit",
            ),
        )
        capture = monitor.captures(db, owner)
        require(capture and capture.get("operation_id"), "Missing additional capture")
        return iid, capture["operation_id"]


def run(h, lab):
    require(lab.state.get("diagnosis_trial") is True, "Expected a fresh diagnosis trial")

    def record(event, oid, **data):
        lab.record(event, dict(operation_id=oid, project_id=h.pid, inventory=lab.inventory(), **data))

    owner = uid("op")
    record("source-dispatch", owner)
    lab.bind(owner)
    mid = lab.source.id
    source = _check_vm(lab, mid, owner, "source", lab.trial)
    record("source-bound", owner, machine_id=mid, worker=source.on)
    p = lab.placement_for(dict(id=owner, project_id=h.pid), mid, "inspect")
    require(source.on == p.source_worker and p.target_host != p.source_host, "Wrong placement")
    node = dict(
        id=p.target_worker,
        host=p.target_host,
        pool="development",
        isolated=True,
        production=False,
        healthy=True,
        valid_until=int(p.valid_until),
        free=1,
        tasks=[],
    )
    challenge = secrets.token_hex(32)
    before = observe(lab, mid, challenge)
    iid, capture = register(h, lab, p.source_host)
    record("capture-dispatch", capture, machine_id=mid, incident_id=iid)
    lab.state["source_observation"] = before
    lab.save("observed-source")
    previous_ttl = before["ttl_ms"]

    def verify_source():
        nonlocal previous_ttl
        _check_vm(lab, mid, owner, "source", lab.trial)
        after = observe(lab, mid, challenge)
        # Compare successive readings for countdowns, preserving the original
        # observation for the report. Redis -1 means no expiry, never zero.
        current = after["ttl_ms"]
        require(
            after == dict(before, clock_ms=after["clock_ms"], ttl_ms=current)
            and all(current[k] == v or 0 <= current[k] < v for k, v in previous_ttl.items()),
            "Source changed across capture",
        )
        previous_ttl = current
        lab.state.setdefault("source_rechecks", []).append(
            dict(clock_ms=after["clock_ms"], ttl_ms=current)
        )

    def diagnose(op, clone, guard):
        guard()
        require(
            op["id"] == fork_id
            and op["intent"]["point_id"] == point
            and op["intent"]["incident_id"] == iid
            and clone != mid,
            "Foreign investigation",
        )
        vm = _check_vm(lab, clone, fork_id, "machine", lab.trial)
        require(vm.on == node["id"] and vm.on != source.on, "Co-located investigation")
        record("investigation-bound", fork_id, machine_id=clone, worker=vm.on, point_id=point)
        observed = observe(lab, clone, challenge)
        verify_source()
        guard()
        copy = _check_vm(lab, clone, fork_id, "machine", lab.trial)
        source_disks, source_nics = devices(source.shape)
        copy_disks, copy_nics = devices(copy.shape)
        cut = lab.client.point.get(point)
        frozen = {d.disk for d in cut.disks}
        require(
            cut.of == mid
            and cut.labels.get("hub-op") == capture
            and len(frozen | set(source_disks.values()) | set(copy_disks.values())) == 9
            and all(lab.client.disk.get(d).frozen is True for d in frozen)
            and source_nics["lan"].network != copy_nics["lan"].network,
            "Unverified disk or network separation",
        )
        with h.database.connect() as db:
            require(
                db.execute(
                    """SELECT 1 FROM hub_point_pin WHERE point_id=%s AND owner_id=%s
                AND kind='additional'""",
                    (point, iid),
                ).fetchone(),
                "Unpinned Point",
            )
        lab.state["copy_observation"] = observed
        lab.save("observed-copy")
        # Both networks have one NIC, no external connections and no egress.
        # The sealed template provisions only synthetic credentials and data.
        original = dict(
            before, point_id=point, protected=True, verified=True, ready=True, connections=[]
        )
        restored = dict(
            observed,
            point_id=point,
            machine_id=clone,
            isolated=True,
            egress_denied=True,
            diagnostics=True,
            source_readonly=True,
            production_credentials_blocked=True,
            blocked_connections=[],
        )
        return original, restored, node

    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    driver = Points(h.database, platform, SimpleNamespace(diagnose=diagnose))
    worker = Worker(h.database, "private-diagnosis", dict(capture=driver, investigate=driver))
    worker.runner = Runner(h.database, seconds=300)

    def execute(oid):
        job = worker.tick(oid)
        require(job and job["id"] == oid and job["status"] == "completed", "Unconfirmed incident step")
        return job["receipt"]

    point = execute(capture)["point_id"]
    verify_source()
    record("capture-complete", capture, machine_id=mid, point_id=point)
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid, "owner")
        fork_id = monitor.respond(db, access, iid, nodes=[node]).get("investigate")
        require(fork_id, "No isolated slot for this incident")
    record("investigation-dispatch", fork_id, source_id=mid, point_id=point, worker=node["id"])
    receipt = execute(fork_id)
    report = receipt["diagnostics"]
    require(
        receipt["point_id"] == point
        and report["investigable"] is True
        and report["pending_count"] == 1
        and report["orders"] == {"1105": {"postgres": "incompatible", "redis": "pending"}},
        "Missing contradiction",
    )
    lab.state["diagnosis_receipt"] = receipt
    record("diagnosis-verified", fork_id, machine_id=receipt["external_id"], point_id=point)
    print("Diagnosis verified", report["ttl"], report["clock_delta_ms"], flush=True)
    return receipt
