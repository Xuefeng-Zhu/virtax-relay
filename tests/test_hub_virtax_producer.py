"""Exercise the actual W1 producer and the copy mounted in the Docker EFI guest."""

import json
import shutil
import sys
from contextlib import contextmanager
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import hub_virtax_install as installer
from scripts.hub_orders import PROJECT


@pytest.fixture
def staged(tmp_path):
    for path in ("api/api.py", "api/cron.py", "worker/worker.py", "web/web.py", "observer/sink.py"):
        shutil.copyfile(PROJECT / path, tmp_path / path.split("/")[1])
    installer.stage_container_app(tmp_path)
    return tmp_path


def test_rebuild_only_changes_mounted_producer(staged):
    def snapshot():
        return {p.name: p.read_bytes() for p in (staged / "app").iterdir()}

    first = snapshot()
    installer.stage_container_app(staged)
    assert snapshot() == first
    assert {name for name, data in first.items() if data != (staged / name).read_bytes()} == {"cron.py"}
    assert (staged / "cron.py").read_bytes() == (PROJECT / "api/cron.py").read_bytes()
    digest = sha256(first["cron.py"]).hexdigest()
    assert digest == "034767c1614dd08f5834640fbaff67e4ba66fed09e5c001022bfb5ac88dfc619"
    assert (staged / "producer.sha256").read_text() == f"{digest}  app/cron.py\n"


def test_unreviewed_source_or_transform_is_rejected(staged, monkeypatch):
    monkeypatch.setattr(installer, "committed_producer", lambda source: source)
    with pytest.raises(ValueError, match="guest producer"):
        installer.stage_container_app(staged)
    shutil.copyfile(staged / "app/cron.py", staged / "cron.py")
    with pytest.raises(ValueError, match="frozen W1"):
        installer.stage_container_app(staged)


@pytest.mark.parametrize(
    "script,rollback,expected",
    [
        ("cron.py", False, ["publish", "commit"]),
        ("app/cron.py", False, ["commit", "publish"]),
        ("app/cron.py", True, ["rollback"]),
    ],
)
def test_publish_boundary(staged, monkeypatch, script, rollback, expected):
    events = []

    @contextmanager
    def transaction():
        yield
        if rollback:
            events.append("rollback")
            raise RuntimeError("commit rejected")
        events.append("commit")

    db = MagicMock(transaction=transaction)
    db.execute.return_value.fetchall.return_value = [(1106, 1), (1105, 2)]
    cache = MagicMock()
    queue = cache.pipeline.return_value.__enter__.return_value
    queue.execute.side_effect = lambda: events.append("publish")
    monkeypatch.setitem(sys.modules, "api", SimpleNamespace(db=db, cache=cache))
    monkeypatch.setitem(sys.modules, "time", SimpleNamespace(sleep=MagicMock(side_effect=StopIteration)))
    with pytest.raises(RuntimeError if rollback else StopIteration):
        exec((staged / script).read_bytes(), {})
    assert events == expected
    if rollback:
        cache.pipeline.assert_not_called()
    else:
        queue.incr.assert_called_once_with("ticks")
        assert [(key, json.loads(body)) for (key, body), _ in queue.rpush.call_args_list] == [
            ("dispatch", {"format": 2, "shipment_id": 1105}),
            ("dispatch", {"format": 1, "order_id": 1106}),
        ]
