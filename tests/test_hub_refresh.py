from datetime import datetime, timezone

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, new, prepare

from server.hub import base
from server.hub.identity import digest, grant
from server.hub.worker import Worker
from server.hub_build import northwind_services


@pytest.mark.parametrize("mode", ["pass", "contaminated", "moved", "lost"])
def test_merge_refresh_is_clean_single_and_no_automatic_production(hub, mode):
    h = hub
    original = prepare(h)
    path = new(h)
    action(h, path, "plan")
    latest = "b" * 40

    class Build:
        result = None
        count = 0

        def build(self, op, guard):
            nonlocal latest
            guard()
            self.count += 1
            self.result = dict(
                operation_id=op["id"],
                machine_id="vm-" + h.pid,
                commit_sha=latest,
                services=northwind_services(
                    {k: "sha256:" + digest(k) for k in ("web", "api", "worker")}, 43
                ),
                point_id="point-" + h.pid,
                captured_at=datetime.now(timezone.utc).isoformat(),
                memory="ram",
                disks=dict(boot="boot", postgres="pg", redis="redis"),
                synthetic_only=True,
                production_access=mode == "contaminated",
                ready=True,
                isolated=True,
            )
            if mode == "lost":
                raise TimeoutError()
            if mode == "moved":
                latest = "c" * 40
            return self.result

        def lookup(self, op):
            return self.result

    builder = Build()

    def tip(pid, sid):
        assert (pid, sid) == (h.pid, h.sid)
        return latest

    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        db.execute(
            "INSERT INTO hub_base_refresh(project_id,service_id,commit_sha) VALUES (%s,%s,%s)",
            (h.pid, h.sid, "a" * 40),
        )
        assert not base.stage(db, access, tip)
        oid = base.stage(db, access, tip)
        assert oid and not base.stage(db, access, tip)
    worker = Worker(h.database, "publish", {"base": base.Publisher(builder, tip)})
    result = worker.tick(oid)
    assert result["status"] == ("completed" if mode in ("pass", "moved") else "held")
    if mode == "lost":
        assert worker.reconcile(h.pid, oid)
    assert builder.count == 1
    assert h.get(path)["base_point"] == original
    other = new(h)
    action(h, other, "plan")
    assert h.get(other)["base_version"] == (43 if mode in ("pass", "lost") else 42)
    assert not h.get(h.path + "/deployments")["items"]
