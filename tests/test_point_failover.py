"""Real SIGKILL, separate workers and PostgreSQL. Only the Virtax SDK is simulated."""

import copy
import multiprocessing
import signal

from test_pair_pool import Adapter

from scripts.point_failover import run_trial, source
from server.activity_point import ActivityPoint
from server.db import DB
from server.local import postgres
from server.pair_pool import SOURCE, TARGET


def test_abrupt_exit_after_committed_point(tmp_path):
    with postgres(tmp_path) as url:
        db = DB(url)
        adapter = Adapter(db)
        native = ActivityPoint(db, adapter)
        primary = multiprocessing.get_context("spawn").Process(target=source, args=(url, 2))
        stages = {}

        def publish(stage, report):
            stages[stage] = copy.deepcopy(report)
            if stage == "ready":
                primary.start()
            elif stage == "armed":
                assert primary.is_alive()
                assert report["source"]["state"]["progress"] == 2
                assert "restore" not in adapter.calls
                primary.kill()
                primary.join(timeout=5)
                assert primary.exitcode == -signal.SIGKILL
                adapter.failed = True
            elif stage == "complete":
                assert not primary.is_alive()
                assert report["nodes"] == {SOURCE: "dead", TARGET: "alive"}
                adapter.failed = False

        try:
            run_trial(db, native, publish, seconds=2)
        finally:
            if primary.is_alive():
                primary.kill()
                primary.join(timeout=5)
        assert list(stages) == ["ready", "armed", "complete", "released"]
        result = stages["complete"]
        assert result["selected_point"] == stages["armed"]["selected_point"]
        assert result["source"]["state"] == result["restored"]["state"]
        assert result["final"]["state"]["progress"] == 3
        assert result["final"]["state"]["passed"] == 8
        assert result["final"]["state"]["marker"] == result["source"]["state"]["marker"]
        assert result["status"] == "succeeded"
        assert result["stale_writes_rejected"] == 2
        assert adapter.calls.count("start") == adapter.calls.count("restore") == 1
        assert not any(stages["released"]["inventory"].values())
