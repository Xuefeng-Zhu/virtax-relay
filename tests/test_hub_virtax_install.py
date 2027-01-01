# Assumes committed_producer(source: str) -> str; these four lines are the required anchors.
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from scripts.hub_virtax_install import committed_producer

SOURCE = """while True:
    with db.transaction():
        rows = [1]
        with cache.pipeline() as queue:
            queue.append(rows)
    time.sleep(0.25)
"""

ANCHORS = (
    "while True:\n",
    "    with db.transaction():\n",
    "        with cache.pipeline() as queue:\n",
    "    time.sleep(0.25)\n",
)


def run(source, fail_commit=False):
    events, delivered = [], []

    @contextmanager
    def transaction():
        yield
        if fail_commit:
            raise RuntimeError("commit failed")
        events.append("commit")

    @contextmanager
    def pipeline():
        queue = []
        yield queue
        delivered.extend(queue)
        events.append("publish")

    def sleep(seconds):
        assert seconds == 0.25
        raise StopIteration

    env = {
        "db": SimpleNamespace(transaction=transaction),
        "cache": SimpleNamespace(pipeline=pipeline),
        "time": SimpleNamespace(sleep=sleep),
    }
    with pytest.raises(RuntimeError if fail_commit else StopIteration):
        exec(source, env)  # Trusted constant or its transformation only.
    return events, delivered


def test_original_publishes_before_commit():
    assert run(SOURCE) == (["publish", "commit"], [[1]])


def test_transformed_publishes_after_commit():
    assert run(committed_producer(SOURCE)) == (["commit", "publish"], [[1]])


def test_failed_commit_delivers_nothing():
    assert run(committed_producer(SOURCE), fail_commit=True) == ([], [])


@pytest.mark.parametrize("anchor", ANCHORS)
@pytest.mark.parametrize("copies", (0, 2))
def test_rejects_missing_or_duplicate_anchor(anchor, copies):
    with pytest.raises(ValueError):
        committed_producer(SOURCE.replace(anchor, anchor * copies))
