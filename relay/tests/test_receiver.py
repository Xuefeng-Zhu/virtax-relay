"""Real Unix HTTP requests and independent SQLite commits. Only the gate is a double."""

import hashlib
import http.client
import json
import os
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from server import publish, receiver
from server.actions import Denied
from server.receiver import BASE, audit, request, running


def message(simulate="normal"):
    rid = "run_" + uuid4().hex
    return dict(
        effect_id=hashlib.sha256(("ci/publish/" + rid).encode()).hexdigest(),
        run_id=rid,
        approval_id="op_" + uuid4().hex,
        operation_id="op_" + uuid4().hex,
        branch_id="br_" + uuid4().hex,
        generation=1,
        policy_version=2,
        base_revision=BASE,
        artifact_sha256="a" * 64,
        simulate=simulate,
    )


@contextmanager
def controlled(folder, monkeypatch, gate):
    """Run the production handler in a thread for a deterministic commit boundary."""
    monkeypatch.setattr(publish, "commit_gate", gate)
    ready, stop = threading.Event(), threading.Event()

    def serve():
        with receiver._listening(folder) as server:
            server.timeout = 0.02
            ready.set()
            while not stop.is_set():
                server.handle_request()

    with ThreadPoolExecutor(1) as workers:
        task = workers.submit(serve)
        try:
            assert ready.wait(3)
            yield
        finally:
            stop.set()
            task.result(timeout=4)


@pytest.mark.parametrize("simulate", ["normal", "lost_ack", "unknown"])
def test_first_commit_and_restart(tmp_path, monkeypatch, simulate):
    folder = tmp_path / "state"
    payload = message(simulate)
    head = "/head/" + payload["run_id"]
    effect = "/effects/" + payload["effect_id"]
    observations = []

    @contextmanager
    def gate(body):
        observations.append((body, audit(folder)))
        yield
        observations.append((body, audit(folder)))

    with controlled(folder, monkeypatch, gate):
        assert request(folder, "GET", head) == (200, {"revision": BASE})
        assert request(folder, "GET", effect) == (404, {})
        if simulate == "normal":
            status, receipt = request(folder, "POST", "/publish", payload)
            assert status == 201
        else:
            with pytest.raises(http.client.RemoteDisconnected):
                request(folder, "POST", "/publish", payload)
            [receipt] = audit(folder)
        assert observations == [(payload, []), (payload, [receipt])]
        assert receipt["payload"] == payload
        assert receipt["receipt_id"] and receipt["revision"] != BASE
        assert datetime.fromisoformat(receipt["accepted_at"]).tzinfo == UTC
        assert request(folder, "POST", "/publish", payload) == (200, receipt)
        assert request(folder, "POST", "/publish", dict(payload, generation=2)) == (409, {})
        assert len(observations) == 2

    # A real fresh process has no access to the test double or a controller.
    with running(folder, "unused") as process:
        assert process.pid != os.getpid() and process.poll() is None
        assert request(folder, "GET", head) == (200, {"revision": receipt["revision"]})
        assert request(folder, "GET", effect) == ((501, {}) if simulate == "unknown" else (200, receipt))
        assert request(folder, "POST", "/publish", payload) == (200, receipt)
    assert process.poll() == 0 and not (folder / "ci.sock").exists()
    assert audit(folder) == [receipt]
    with closing(sqlite3.connect(folder / "ci.sqlite")) as db:
        for sql in (
            "DELETE FROM effects",
            "UPDATE effects SET receipt='{}'",
            "INSERT OR REPLACE INTO effects SELECT * FROM effects",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
                db.execute(sql)


def test_denial_and_invalid_messages_never_commit(tmp_path, monkeypatch):
    calls = []

    @contextmanager
    def gate(body):
        calls.append(body)
        raise Denied("internal reason")
        yield

    payload = message("lost_ack")
    with controlled(tmp_path, monkeypatch, gate):
        for change in (
            dict(unexpected="x"),
            dict(approval_id="wrong"),
            dict(generation=True),
            dict(policy_version=0),
            dict(effect_id="0" * 64),
            dict(simulate="other"),
        ):
            assert request(tmp_path, "POST", "/publish", payload | change) == (400, {})
        assert request(tmp_path, "POST", "/publish", dict(payload, base_revision="0" * 64)) == (409, {})
        assert request(tmp_path, "POST", "/publish", payload) == (403, {})
        assert request(tmp_path, "GET", "/effects/" + payload["effect_id"]) == (404, {})
        assert calls == [payload] and audit(tmp_path) == []


def test_concurrent_publish_once_per_run(tmp_path, monkeypatch):
    calls = []

    @contextmanager
    def gate(payload):
        calls.append(payload)
        yield

    a, b = message(), message()
    with controlled(tmp_path, monkeypatch, gate), ThreadPoolExecutor(4) as pool:
        replies = list(
            pool.map(lambda body: request(tmp_path, "POST", "/publish", body), [a, b, a, b, a, b])
        )
        assert sorted(status for status, _ in replies) == [200] * 4 + [201] * 2
        assert len({body["receipt_id"] for _, body in replies}) == 2
    assert len(calls) == len(audit(tmp_path)) == 2


def writer(base=BASE):
    return dict(base_revision=base, artifact_sha256="b" * 64)


def revision(data):
    return hashlib.sha256(
        (data["base_revision"] + data.get("effect_id", "") + data["artifact_sha256"]).encode()
    ).hexdigest()


def test_independent_writers_compete_for_one_parent_without_relay(tmp_path):
    path = "/head/" + message()["run_id"]
    other = "/head/" + message()["run_id"]
    with running(tmp_path, "unused"), ThreadPoolExecutor(2) as pool:
        for invalid in (
            {"base_revision": BASE},
            dict(writer(), effect_id="f" * 64),
            dict(writer(), artifact_sha256="not-a-digest"),
            dict(writer(), base_revision=1),
        ):
            assert request(tmp_path, "POST", path, invalid) == (400, {})
        replies = list(pool.map(lambda _: request(tmp_path, "POST", path, writer()), range(2)))
        assert sorted(replies) == [(201, {"revision": revision(writer())}), (409, {})]
        assert request(tmp_path, "GET", other) == (200, {"revision": BASE})
        assert audit(tmp_path) == []
    with running(tmp_path, "unused"):
        assert request(tmp_path, "GET", path) == (200, {"revision": revision(writer())})
        assert request(tmp_path, "POST", path, writer()) == (409, {})
    with closing(sqlite3.connect(tmp_path / "ci.sqlite")) as db:
        for sql in (
            "DELETE FROM revisions",
            "UPDATE revisions SET parent='x'",
            "INSERT OR REPLACE INTO revisions SELECT * FROM revisions",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="Immutable revision"):
                db.execute(sql)


def test_publish_checks_current_head_and_replay_never_rewinds(tmp_path, monkeypatch):
    calls = []

    @contextmanager
    def gate(body):
        calls.append(body)
        yield

    original = message()
    path = "/head/" + original["run_id"]
    payload = dict(original, base_revision=revision(writer()))
    with controlled(tmp_path, monkeypatch, gate):
        assert request(tmp_path, "POST", path, writer()) == (201, {"revision": payload["base_revision"]})
        assert request(tmp_path, "POST", "/publish", original) == (409, {})
        assert audit(tmp_path) == [] and calls == []
        status, receipt = request(tmp_path, "POST", "/publish", payload)
        assert status == 201 and receipt["revision"] == revision(payload)
        assert request(tmp_path, "GET", path) == (200, {"revision": revision(payload)})
        next_write = writer(revision(payload))
        assert request(tmp_path, "POST", path, next_write) == (201, {"revision": revision(next_write)})
        assert request(tmp_path, "POST", "/publish", payload) == (200, receipt)
        assert request(tmp_path, "GET", path) == (200, {"revision": revision(next_write)})
    assert calls == [payload] and audit(tmp_path) == [receipt]


def test_head_is_rechecked_inside_the_gate(tmp_path, monkeypatch):
    payload = message()
    path = "/head/" + payload["run_id"]

    @contextmanager
    def gate(body):
        # Simulate a second SQLite writer committing as the gate is acquired.
        with closing(sqlite3.connect(tmp_path / "ci.sqlite")) as db:
            receiver._write(db, body["run_id"], writer())
        yield

    with controlled(tmp_path, monkeypatch, gate):
        assert request(tmp_path, "POST", "/publish", payload) == (409, {})
        assert request(tmp_path, "GET", path) == (200, {"revision": revision(writer())})
        assert audit(tmp_path) == []


def test_effect_insert_failure_rolls_back_head(tmp_path, monkeypatch):
    @contextmanager
    def gate(body):
        yield

    payload = message()
    path = "/head/" + payload["run_id"]
    with controlled(tmp_path, monkeypatch, gate):
        with closing(sqlite3.connect(tmp_path / "ci.sqlite")) as db:
            db.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON effects
                          BEGIN SELECT RAISE(ABORT,'Injected failure'); END""")
        with pytest.raises(http.client.RemoteDisconnected):
            request(tmp_path, "POST", "/publish", payload)
        assert request(tmp_path, "GET", path) == (200, {"revision": BASE})
        assert audit(tmp_path) == []
    with running(tmp_path, "unused"):
        assert request(tmp_path, "GET", path) == (200, {"revision": BASE})
        assert audit(tmp_path) == []


def test_legacy_receipt_backfills_once_and_keeps_advanced_head(tmp_path):
    payload = message()
    path = "/head/" + payload["run_id"]
    receipt = dict(
        payload=payload,
        receipt_id="ci_" + uuid4().hex,
        revision=revision(payload),
        accepted_at=datetime.now(UTC).isoformat(),
    )
    ledger = tmp_path / "ci.sqlite"
    ledger.touch(mode=0o600)
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("""CREATE TABLE effects(
            effect_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL)""")
        db.execute(
            "INSERT INTO effects VALUES(?,?,?)",
            (payload["effect_id"], payload["run_id"], json.dumps(receipt)),
        )
    followup = writer(receipt["revision"])
    with running(tmp_path, "unused"):
        assert request(tmp_path, "GET", path) == (200, {"revision": receipt["revision"]})
        assert request(tmp_path, "POST", path, followup) == (201, {"revision": revision(followup)})
    with running(tmp_path, "unused"):
        assert request(tmp_path, "POST", "/publish", payload) == (200, receipt)
        assert request(tmp_path, "GET", path) == (200, {"revision": revision(followup)})
        assert audit(tmp_path) == [receipt]


def test_only_one_process_and_restart_after_crash(tmp_path):
    folder = tmp_path / ("long" * 30)
    with running(folder, "unused") as first:
        for name in ("ci.sock", "ci.sqlite", "ci.lock"):
            assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
        with pytest.raises(RuntimeError), running(folder, "unused"):
            pytest.fail("Second service bound the same socket")
        assert request(folder, "GET", "/head/" + message()["run_id"])[0] == 200
        first.kill()
        first.wait(timeout=3)
        with running(folder, "unused") as second:
            assert first.pid != second.pid
            assert request(folder, "GET", "/head/" + message()["run_id"])[0] == 200
    assert not (folder / "ci.sock").exists()


@pytest.mark.parametrize("unsafe", ["folder", "ci.lock", "ci.sock", "ci.sqlite", "ci.sqlite-journal"])
def test_refuse_unsafe_storage(tmp_path, unsafe):
    target = tmp_path / "existing"
    target.write_text("untouched")
    if unsafe == "folder":
        tmp_path.chmod(0o755)
    else:
        (tmp_path / unsafe).symlink_to(target)
    with pytest.raises(RuntimeError), running(tmp_path, "unused"):
        pytest.fail("Unsafe directory or symlink accepted")
    assert target.read_text() == "untouched"
