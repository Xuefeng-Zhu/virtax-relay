"""Order discovery against a deployed Hub project and an offline Northwind runtime."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_host import rev
from test_hub_launch import Route, approve, evidence, plan
from test_hub_launch import invoke as invoke
from test_hub_order_impact import Host as OrderHost
from test_hub_order_impact import dispatch
from test_hub_tracking import add

from scripts.hub_order_monitor import OrderMonitor
from server.hub.identity import Problem, digest, grant
from server.hub.lifecycle import enable
from server.hub.runtime import Hosting
from server.hub.worker import Worker


class Host(OrderHost, Route):
    def __init__(self, h):
        OrderHost.__init__(self)
        Route.__init__(self, h)
        self.api_container = digest("api")
        self.on_receipts = None

    @staticmethod
    def target(rev):
        return "api-" + digest(rev["services"]["api"])[:16]

    def inspect(self, rev):
        actual = super().inspect(rev)
        for name, item in actual["services"].items():
            item.update(
                container_id=self.api_container if name == "api" else digest(name),
                started="2026-12-01T00:00:00.000000000Z",
            )
        return dict(actual, runtime="local-docker")

    def _sql(self, sql):
        assert sql.startswith("SELECT ")
        if sql.startswith("SELECT id FROM public.orders WHERE state='incompatible'"):
            self.calls.append(sql)
            ids = (k for k, v in self.orders.items() if v.endswith("|incompatible"))
            return "\n".join(sorted(ids, key=int))
        return super()._sql(sql)

    def _exec(self, *args):
        if args[0] == "observer" and self.on_receipts:
            self.on_receipts()
        return super()._exec(*args)


@pytest.fixture
def deployed(hub, invoke):
    h = hub
    web = add(h, "web", "web")
    add(h, "cron", "api")
    add(h, "worker", "worker")
    for name, kind, mode in (("pg", "postgres", "strict"), ("redis", "redis", "persistent")):
        h.post(h.path + "/services", dict(name=name, kind=kind, source=dict(type="managed", mode=mode)))
    stage = invoke(plan(h, services=rev(42)["services"]))
    invoke(evidence(h, stage))
    approve(h, stage)
    host = Host(h)
    hosting = Hosting(h.database, lambda _: host, local_lab=True)
    assert Worker(h.database, "launch", {"deploy": hosting}).tick()["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        enable(db, grant(db, h.owner, h.pid), "investigation", True, "order monitor fixture")
    yield host, stage["revision_id"], web
    assert host.writes == 0


def assert_empty(h):
    with h.database.connect() as db:
        for table in ("hub_incident", "hub_observation", "hub_outbox"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE project_id=%s", (h.pid,)).fetchone()


def test_healthy_release_creates_no_incident(hub, deployed):
    host, _, _ = deployed
    host.orders = {"1121": "1|shipped"}
    host.status = {"1121": "shipped"}
    host.dead.clear()
    assert OrderMonitor(hub.database, hub.owner, hub.sid, host).scan() is None
    assert_empty(hub)


def test_watcher_retries_a_moving_batch_and_announces_only_committed_changes(hub, deployed):
    host, _, _ = deployed
    collector = OrderMonitor(hub.database, hub.owner, hub.sid, host)
    announcements = []

    def arrive_during_read():
        host.on_receipts = None
        host.orders["3040"] = "2|incompatible"
        host.status["3040"] = "pending"

    class ThreePolls:
        count = 0

        def wait(self, delay):
            assert delay == 1
            self.count += 1
            if self.count == 1:
                assert_empty(hub)

        def is_set(self):
            return self.count >= 3

    def observe(sample):
        with hub.database.connect() as db:
            rows = db.execute(
                "SELECT * FROM hub_observation WHERE project_id=%s AND incident_id=%s",
                (hub.pid, sample["incident"]),
            ).fetchall()
        assert len(rows) == sample["added"] == 3
        announcements.append(sample["items"])

    host.on_receipts = arrive_during_read
    collector.watch(ThreePolls(), on_change=observe)
    assert announcements == [["1105", "21", "3040"]]


def test_duplicate_scans_and_a_late_order_share_one_incident(hub, deployed):
    h = hub
    host, rid, _ = deployed

    def scan():
        return OrderMonitor(h.database, h.owner, h.sid, host).scan()

    # Both collectors have read the initial scope before either can record the incident.
    host.on_receipts = Barrier(2, timeout=10).wait
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(scan) for _ in range(2)]
        a, b = [job.result() for job in futures]
    host.on_receipts = None
    assert sorted([a["added"], b["added"]]) == [0, 2]
    assert a["incident"] == b["incident"]
    items = ["1105", "21"]
    request = dict(
        project_id=h.pid,
        environment_id=h.eid,
        generation=1,
        service_id=h.sid,
        service_version=1,
        production_version=rid,
        kind="missing_order",
        objects=items,
    )
    for result in (a, b):
        assert result["items"] == items and result["request_digest"] == digest(request)
        assert result["revision"] == rid and result["generation"] == 1
    host.orders["3040"] = "2|incompatible"
    host.status["3040"] = "pending"
    late = scan()
    assert late["added"] == 1 and late["incident"] == a["incident"]
    assert late["items"] == [*items, "3040"]
    assert late["request_digest"] == digest(dict(request, objects=late["items"]))
    assert scan() == dict(late, added=0)
    with h.database.connect() as db:
        (incident,) = db.execute("SELECT * FROM hub_incident WHERE project_id=%s", (h.pid,)).fetchall()
        assert incident["id"] == a["incident"] and incident["severity"] == "P1"
        assert incident["internal"]["objects"] == late["items"]
        assert incident["incident_version"] == rid and incident["service_id"] == h.sid
        assert (
            db.execute(
                "SELECT count(*) n FROM hub_observation WHERE incident_id=%s", (incident["id"],)
            ).fetchone()["n"]
            == 3
        )
        assert (
            db.execute(
                "SELECT count(*) n FROM hub_outbox WHERE incident_id=%s AND action='capture'",
                (incident["id"],),
            ).fetchone()["n"]
            == 1
        )


@pytest.mark.parametrize("fault", ["service", "approval", "capture", "not_ready"])
def test_unbound_collector_cannot_read_orders(hub, deployed, fault):
    h = hub
    host, _, web = deployed
    with h.database.connect() as db, db.transaction():
        if fault == "approval":
            db.execute("UPDATE hub_deployment SET approval=NULL WHERE project_id=%s", (h.pid,))
        elif fault == "capture":
            enable(db, grant(db, h.owner, h.pid), "investigation", False, "paused")
        elif fault == "not_ready":
            db.execute("UPDATE hub_environment SET status='queued' WHERE id=%s", (h.eid,))
    with pytest.raises((Problem, ValueError)):
        OrderMonitor(h.database, h.owner, web if fault == "service" else h.sid, host).scan()
    assert not host.calls
    assert_empty(h)


@pytest.mark.parametrize("fault", ["owner", "version", "generation", "container", "orders"])
def test_changed_binding_during_scan_discards_the_entire_batch(hub, deployed, fault):
    h = hub
    host, _, _ = deployed

    def change():
        if fault == "container":
            host.api_container = digest("replacement")
        elif fault == "orders":
            host.orders["3040"] = "2|incompatible"
        else:
            with h.database.connect() as db, db.transaction():
                db.execute("SET LOCAL lock_timeout = '2s'")
                if fault == "owner":
                    db.execute(
                        """UPDATE hub_member SET role='revoked',version=version+1
                        WHERE project_id=%s AND actor_id=%s""",
                        (h.pid, h.owner),
                    )
                elif fault == "version":
                    db.execute("UPDATE hub_service SET version=version+1 WHERE id=%s", (h.sid,))
                else:
                    db.execute(
                        "UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,)
                    )

    host.on_receipts = change
    with pytest.raises((Problem, ValueError)):
        OrderMonitor(h.database, h.owner, h.sid, host).scan()
    assert_empty(h)


@pytest.mark.parametrize("fault", ["empty", "conflict"])
def test_incomplete_or_conflicting_carrier_evidence_never_opens_an_incident(hub, deployed, fault):
    host, _, _ = deployed
    if fault == "empty":
        host.carrier.clear()
    else:
        host.carrier.append(dispatch(1105, 503))
    with pytest.raises((Problem, ValueError)):
        OrderMonitor(hub.database, hub.owner, hub.sid, host).scan()
    assert_empty(hub)
