import hashlib
import io
import json
import os
import subprocess
from contextlib import closing
from types import SimpleNamespace

import pytest

from server import invoice


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize(
    "version,po_total,sku,reason,gap",
    [(1, 15500, "CARTON-24", "quantity", 2500), (2, 17400, "TAPE-6", "unit_price", 600)],
)
def test_two_line_math_and_canonical_revision(version, po_total, sku, reason, gap):
    doc = invoice.document(version)
    assert doc["currency"] == "USD" and len(doc["lines"]) == 2
    assert sum(r["invoiced_qty"] * r["invoice_cents"] for r in doc["lines"]) == 18000
    assert sum(r["ordered_qty"] * r["po_cents"] for r in doc["lines"]) == po_total
    result = invoice.calculate(doc)
    assert result == dict(
        invoice_total=18000,
        po_total=po_total,
        variance=gap,
        exceptions=[dict(sku=sku, reason=reason, variance=gap)],
        decision="review",
    )
    assert invoice.revision(dict(reversed(list(doc.items())))) == digest(doc)
    assert invoice.revision(dict(result=result, document=doc)) == digest(
        dict(document=doc, result=result)
    )


def test_only_exact_synthetic_documents_and_initial_revision():
    for invalid in [True, 1.0, 0, 3, "1", None]:
        with pytest.raises(ValueError):
            invoice.document(invalid)
    wrong_qty = invoice.document()
    wrong_qty["lines"][0]["invoiced_qty"] = 10
    float_qty = invoice.document()
    float_qty["lines"][1]["ordered_qty"] = 6.0
    doc = invoice.document()
    with closing(invoice.Resident()) as worker:
        for bad in [wrong_qty, float_qty, {}, None, {**doc, "extra": 1}, {**doc, "version": True}]:
            for method in [invoice.calculate, worker.inspect, worker.resume]:
                with pytest.raises(ValueError):
                    method(bad)
        with pytest.raises(ValueError):
            worker.inspect(invoice.document(2))
        assert worker.inspect(doc)["seq"] == 1


def test_real_child_keeps_match_table_but_checks_current_po():
    r1, r2 = invoice.document(), invoice.document(2)
    with closing(invoice.Resident()) as worker:
        previous = worker.commitment
        reports = [
            worker.inspect(r1),
            worker.pause(),
            worker.resume(r2),
            worker.pause(),
            worker.resume(r2),
        ]
        assert worker.alive()
        assert reports[0]["pid"] == worker._process.pid != os.getpid()
        assert reports[0]["revision"] != reports[2]["revision"]
        for seq, report in enumerate(reports, 1):
            doc = r1 if seq <= 2 else r2
            proof = report["proof"]
            assert hashlib.sha256(bytes.fromhex(proof)).hexdigest() == previous
            assert report == dict(
                pid=worker._process.pid,
                seq=seq,
                context_sha256=invoice.context_sha256(r1),
                previous=previous,
                proof=proof,
                revision=digest(doc),
                result=invoice.calculate(doc),
            )
            previous = proof
    assert not worker.alive()
    worker.close()
    with pytest.raises(RuntimeError):
        worker.pause()


def test_worker_loop_reuses_original_index_for_every_revision(monkeypatch, capsys):
    compare = invoice._compare
    contexts = []

    def observe(context, doc):
        contexts.append(context)
        return compare(context, doc)

    # Drive just the worker loop here to check object identity across turns.
    monkeypatch.setattr(invoice, "_compare", observe)
    monkeypatch.setattr(invoice, "resource", SimpleNamespace(RLIMIT_CORE=0, setrlimit=lambda *_: None))
    monkeypatch.setattr(
        invoice, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(b"ip2")))
    )
    invoice._serve()
    _, inspect, pause, resume = capsys.readouterr().out.splitlines()
    assert contexts[0] is contexts[1] is contexts[2]
    assert [json.loads(r)["result"]["variance"] for r in [inspect, pause, resume]] == [2500, 2500, 600]


def test_isolated_launch_and_bad_startup_reaped(monkeypatch):
    launch = subprocess.Popen
    workers = []

    def checked(argv, **options):
        assert argv[1:-1] == ["-I", "-S", "-B", "-u"]
        assert options["close_fds"] and options["env"] == {}
        assert options["stdin"] == options["stdout"] == subprocess.PIPE
        assert options["stderr"] == subprocess.DEVNULL
        workers.append(launch(argv, **options))
        return workers[-1]

    monkeypatch.setattr(invoice.subprocess, "Popen", checked)
    monkeypatch.setattr(invoice, "_line", lambda _: "bad commitment")
    with pytest.raises(RuntimeError, match="initialize"):
        invoice.Resident()
    assert len(workers) == 1 and workers[0].returncode is not None


def test_pause_order_and_fresh_process_cannot_resume_previous_chain():
    r1, r2 = invoice.document(), invoice.document(2)
    with closing(invoice.Resident()) as original, closing(invoice.Resident()) as fresh:
        with pytest.raises(RuntimeError):
            original.pause()
        record = original.inspect(r1)
        record["result"].clear()
        with pytest.raises(RuntimeError):
            original.resume(r2)
        paused = original.pause()
        assert paused["result"] == invoice.calculate(r1)
        with pytest.raises(RuntimeError):
            original.pause()
        with pytest.raises(RuntimeError):
            original.inspect(r1)
        with pytest.raises(RuntimeError):
            fresh.resume(r2)
        restarted = fresh.inspect(r1)
        assert restarted["pid"] != paused["pid"]
        assert restarted["context_sha256"] == paused["context_sha256"]
        assert hashlib.sha256(bytes.fromhex(restarted["proof"])).hexdigest() != paused["proof"]
        assert original.resume(r2)["previous"] == paused["proof"]
        original.pause()
        with pytest.raises(RuntimeError):
            original.resume(r1)


def test_inspection_once_and_bounded_complete_pairs():
    with closing(invoice.Resident()) as worker:
        doc = invoice.document()
        worker.inspect(doc)
        for n in range(256):
            before = worker.pause()
            after = worker.resume(doc)
            assert after["seq"] == 3 + n * 2 and after["previous"] == before["proof"]
        with pytest.raises(RuntimeError, match="limit"):
            worker.pause()


@pytest.mark.parametrize(
    "field", ["proof", "previous", "context_sha256", "revision", "pid", "seq", "result"]
)
def test_unverified_answer_fences_the_worker(monkeypatch, field):
    read = invoice._line

    def corrupt(stream):
        response = json.loads(read(stream))
        response[field] = "0" * 64 if type(response[field]) is str else 0
        return json.dumps(response)

    with closing(invoice.Resident()) as worker:
        worker.inspect(invoice.document())
        monkeypatch.setattr(invoice, "_line", corrupt)
        with pytest.raises(RuntimeError, match="witness"):
            worker.pause()
        assert not worker.alive()


def test_parent_pipe_disappearance_ends_paused_worker():
    with closing(invoice.Resident()) as worker:
        worker.inspect(invoice.document())
        worker.pause()
        worker._process.stdin.close()
        assert worker._process.wait(timeout=3) == 0
        with pytest.raises(RuntimeError):
            worker.resume(invoice.document(2))


@pytest.mark.parametrize("partial", [b'{"seq":', b"x" * 2048])
def test_partial_or_oversized_reply_is_bounded_and_fails_closed(monkeypatch, partial):
    read_fd, write_fd = os.pipe()
    read = invoice._line
    with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
        with closing(invoice.Resident()) as worker:
            writer.write(partial)
            writer.flush()
            monkeypatch.setattr(invoice, "_TIMEOUT", 0.05)
            monkeypatch.setattr(invoice, "_line", lambda stream: read(reader))
            with pytest.raises(RuntimeError):
                worker.inspect(invoice.document())
            assert not worker.alive()
