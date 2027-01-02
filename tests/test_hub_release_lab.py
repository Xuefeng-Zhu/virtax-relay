"""A real Hub ledger with an offline SDK, approval gate and isolated inventory."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import approve, evidence, plan
from test_hub_launch import invoke as invoke
from test_hub_managed_base import bind_offline
from test_hub_production_inventory import label_disks
from test_hub_virtax_base_release import base
from test_hub_workspace_points import Inventory

from scripts import hub_virtax_managed
from scripts.hub_virtax_base_guest import release_spec
from scripts.hub_virtax_release import ReleaseLab
from server.hub import monitor, operations
from server.hub.identity import Problem, digest, grant
from server.hub.lifecycle import enable
from server.hub.orchestrator import Controller
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision
from server.hub_virtax import DISKS


def setup(h, invoke, build):
    refs = {n: build["release"]["services"][n]["image"] for n in ("api", "web", "worker")}
    approved = revision(northwind_services(refs, 42))
    for name, item in approved["services"].items():
        if name == "api":
            continue
        kind = {"pg": "postgres", "redis": "redis"}.get(name, "app")
        src = (
            dict(
                type="image",
                image=item["image"] if "@" in item["image"] else "lab/" + name + "@" + item["image"],
            )
            if kind == "app"
            else dict(type="managed", mode="persistent" if name == "redis" else "strict")
        )
        h.post(h.path + "/services", dict(name=name, kind=kind, source=src))
    stage = invoke(plan(h, services=approved["services"]))
    invoke(evidence(h, stage))
    approve(h, stage)
    with h.database.connect() as db, db.transaction():
        oid = db.execute(
            "SELECT operation_id FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()["operation_id"]
    # The test project is disposable. Only reuse the synthetic archive inputs.
    spec = release_spec(dict(build, scope=[h.pid, "dev", 1]), (h.pid, h.eid, 1), oid, approved["id"])
    lab = Inventory()
    # Each lab has separate physical capacity. A held job keeps its reservation.
    lab.placement = replace(lab.placement, nics=frozenset({"lan"}), target_host="dev-" + h.pid)
    vm = lab.source
    vm.shape.devices[:] = [d for d in vm.shape.devices if d.name in DISKS] + [
        replace(vm.shape.devices[-1], name="lan")
    ]
    label_disks(lab, h.eid)
    bind_offline(lab, dict(id=oid, project_id=h.pid, environment_id=h.eid, generation=1))
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    release = ReleaseLab(platform, vm.id, spec, h.owner, h.sid)
    assert release.rid == stage["revision_id"] != approved["id"]
    return lab, release, oid


def batch(release, ids):
    spec = release.source.spec["release"]
    return dict(
        revision_id=spec["id"],
        api_image=spec["services"]["api"]["image"],
        orders=ids,
        pending=ids,
        clock_ms=1000,
        ttl_ms={"status": -1, "dead": -1},
        postgres={str(i): "incompatible" for i in ids},
        redis={str(i): "pending" for i in ids},
    )


def fixture_console(release, sample):
    host = release.source
    spec = host.spec
    rev = spec["release"]
    target = host.target(rev)

    def console(client, mid, action, binding):
        assert binding == host.binding
        if action == "base-inspect":
            result = dict(
                ready=True,
                tls=True,
                domain="relay-h-" + "a" * 16 + ".northwind.test",
                target=target,
                migrations=["orders-v1"],
                configs=spec["configs"],
                gateway=dict(epoch="b" * 32, inventory=digest("inv"), container_id=digest("gateway")),
                services={
                    k: dict(
                        ready=True,
                        container_id=digest(k),
                        image=v["image"],
                        version=digest(v),
                        started="now",
                    )
                    for k, v in rev["services"].items()
                },
            )
        elif action == "lab-diagnose":
            result = sample(mid)
        else:
            result = {"base-ready": True, "base-route": target}[action]
        return dict(binding=binding, result=result)

    return console


def start(h, release, oid):
    worker = Worker(h.database, "efi-lab", release.drivers())
    launched = worker.tick(oid)
    assert launched["status"] == "completed"
    assert launched["receipt"]["allocation"]["vm"] == release.source.machine_id
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        enable(db, owner, "investigation", True, "private lab")
    return worker, owner


def dispatch(h, lab, release, worker, owner):
    iid = release.observe()
    assert release.observe() == iid
    p = lab.placement
    node = dict(
        id=p.target_worker,
        host=p.target_host,
        pool="development",
        isolated=True,
        production=False,
        healthy=True,
        valid_until=p.valid_until,
        free=1,
        tasks=[],
    )
    with h.database.connect() as db, db.transaction():
        inc = db.execute("SELECT * FROM hub_incident WHERE id=%s", (iid,)).fetchone()
        assert inc["severity"] == "P1" and inc["internal"]["objects"] == ["1105", "1106", "1107"]
        assert len(inc["internal"]["events"]) == 3 and inc["incident_version"] == release.rid
        capture = monitor.captures(db, owner)["operation_id"]
        assert monitor.captures(db, owner)["capture"] is None
    assert worker.tick(capture)["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        assert "investigate" not in monitor.respond(
            db, owner, iid, nodes=[dict(node, host=p.source_host)]
        )
        fork = monitor.respond(db, owner, iid, nodes=[node])["investigate"]
        assert "investigate" not in monitor.respond(db, owner, iid, nodes=[node])
    return iid, fork


def tools(h, iid, result):
    assert result["status"] == "completed"
    report = result["receipt"]["diagnostics"]
    assert report["investigable"] and report["ttl"] == "unchanged"
    controller = Controller(h.database, h.owner, h.pid, {}, worker_id="read", telemetry=None)
    try:
        read = controller.investigation(iid, report["evidence_digest"])
        assert read("queue") == {"pending": 3, "disagreements": 3}
        for i in range(1105, 1108):
            assert read("order", order_id=i) == dict(postgres="incompatible", redis="pending")
    finally:
        controller.close()


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "lost",
        "stale-seal",
        "expired",
        "image",
        "owner",
        "duplicate",
        "network",
        "clone",
        "generation",
        "foreign",
        "ttl",
        "changed",
    ],
)
def test_release_to_investigation(hub, invoke, monkeypatch, fault):
    h = hub
    lab, release, oid = setup(h, invoke, base())
    source = batch(release, [1105])

    def sample(mid):
        if mid != lab.source.id and fault == "clone":
            return batch(release, [1105])
        if mid != lab.source.id and fault == "expired":
            from server.hub import virtax

            monkeypatch.setattr(virtax, "time", SimpleNamespace(time=lambda: lab.expires + 1))
        if fault == "changed":
            lab.source.labels["hub-op"] = "different"
        return source

    monkeypatch.setattr(hub_virtax_managed, "console", fixture_console(release, sample))
    worker, owner = start(h, release, oid)
    if fault not in ("none", "clone", "lost", "stale-seal", "expired"):
        if fault == "image":
            source["api_image"] = "wrong"
        if fault == "duplicate":
            source["orders"] = [1105, 1105, 1105]
        if fault == "ttl":
            source["ttl_ms"]["status"] = True
        if fault == "owner":
            release.owner = h.user
        if fault == "network":
            lab.source.shape.devices[-1] = replace(lab.source.shape.devices[-1], egress=True)
        if fault == "generation":
            with h.database.connect() as db, db.transaction():
                db.execute("UPDATE hub_environment SET generation=2 WHERE id=%s", (h.eid,))
        if fault == "foreign":
            lab.source.labels["hub-project"] = "other"
        with pytest.raises(Problem):
            release.observe()
        with h.database.connect() as db, db.transaction():
            assert not db.execute("SELECT id FROM hub_incident WHERE project_id=%s", (h.pid,)).fetchall()
        return
    first = release.observe()
    assert release.observe() == first
    with h.database.connect() as db, db.transaction():
        assert (
            db.execute("SELECT severity FROM hub_incident WHERE id=%s", (first,)).fetchone()["severity"]
            == "P2"
        )
        assert "investigate" not in monitor.respond(db, owner, first)
    source.update(batch(release, [1105, 1106, 1107]))
    iid, fork = dispatch(h, lab, release, worker, owner)
    assert iid == first
    if fault == "stale-seal":
        with h.database.connect() as db:
            assert (
                db.execute(
                    """UPDATE hub_external_state SET state = state - 'binding' ||
                      '{"binding":"foreign"}'::jsonb WHERE project_id=%s AND scope LIKE 'release-sample/%%'""",
                    (h.pid,),
                ).rowcount
                == 1
            )
        assert worker.tick(fork)["status"] == "held"
        assert not lab.requests
        return
    if fault == "lost":
        apply = release.apply

        def lose_reply(op, guard):
            apply(op, guard)
            raise TimeoutError

        monkeypatch.setattr(release, "apply", lose_reply)
    result = worker.tick(fork)
    if fault == "lost":
        assert result["status"] == "held"
        replacement = ReleaseLab(release.platform, lab.source.id, release.source.spec, h.owner, h.sid)
        worker = Worker(h.database, "replacement", replacement.drivers())
        result = dict(status="completed", receipt=worker.reconcile(h.pid, fork))
    if fault in ("clone", "expired"):
        assert result["status"] == "held"
    else:
        tools(h, iid, result)
    assert worker.tick(fork) is None and len(lab.cuts) == len(lab.requests) == 1


def test_unrelated_incident_never_cuts_orders(hub, invoke, monkeypatch):
    h = hub
    lab, release, oid = setup(h, invoke, base())
    monkeypatch.setattr(
        hub_virtax_managed, "console", fixture_console(release, lambda _: batch(release, [1105]))
    )
    worker, owner = start(h, release, oid)
    with h.database.connect() as db, db.transaction():
        operations.observe(
            db,
            h.pid,
            dict(
                id="exit",
                kind="process_exit",
                at=monitor._seconds(db),
                project_id=h.pid,
                service_id=h.sid,
                environment_id=h.eid,
                deployment_id=release.rid,
            ),
        )
        capture = monitor.captures(db, owner)["operation_id"]
    assert worker.tick(capture)["status"] == "held" and not lab.cuts


@pytest.mark.parametrize("lost", [False, True])
def test_route_read_cannot_hide_reassigned_vm(hub, invoke, monkeypatch, lost):
    h = hub
    lab, release, oid = setup(h, invoke, base())
    monkeypatch.setattr(hub_virtax_managed, "console", fixture_console(release, lambda _: None))
    worker = Worker(h.database, "late", release.drivers())
    route = release.source.read_route
    calls = 0

    def read():
        nonlocal calls
        calls += 1
        if calls == 2:
            if lost:
                raise TimeoutError
            lab.source.labels["hub-op"] = "reassigned"
        if calls == 4:
            lab.source.labels["hub-op"] = "reassigned"
        return route()

    monkeypatch.setattr(release.source, "read_route", read)
    assert worker.tick(oid)["status"] == "held" and calls == 2
    if lost:
        with pytest.raises(Problem):
            worker.reconcile(h.pid, oid)
        assert calls == 4
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_resource WHERE project_id=%s", (h.pid,)).fetchone()
