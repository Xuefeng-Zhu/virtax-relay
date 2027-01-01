"""SDK doubles, local process witnesses, and previously recorded public source fixtures.

No live agent requests, cloud access, credentials or hardware are used here.
"""

import json
import subprocess
import sys
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from test_resident_native import lab as lab

from scripts import line_native, resident_native, verify_live
from scripts.verify_code_repair import members
from server import code_repair, line_driver, line_runtime
from server import live_proof as proof


def sample_job():
    sources = line_runtime._load_sources()
    # Synthetic metadata is confined to this test. No remote calls.
    usage = dict(input_tokens=100, output_tokens=20, total_tokens=120, cached_input_tokens=50)
    agent = dict(
        model=proof.SPEC["model"], version="3.2.9", elapsed_ms=50, steps=2, usage=usage, cost_usd=0
    )
    candidates = {}
    for name, fixture in (("A", "A1"), ("B", "B2")):
        assessed = code_repair.assess(proof.body(name), sources[fixture])
        candidates[name] = dict(assessed, agent=deepcopy(agent))
    return dict(run_id="wr_" + "a" * 32, digest=proof.DIGEST, candidates=candidates)


def simulated_trial(monkeypatch, lab, job):
    """Run the real SDK adapter against autospecs and the real mailbox against local processes."""
    monkeypatch.setattr(line_native, "check_host", lambda: None)
    monkeypatch.setattr(line_native, "_require_local_address", lambda _: None)
    monkeypatch.setattr(line_native, "host_counters", lambda: dict(MemAvailable=6 * line_native.GIB))
    client = lab.client
    for api in (client.machine, client.point, client.disk):
        api.list.side_effect = lambda query=api.list.side_effect, **kw: query(**({"labels": {}} | kw))
    worker = client.cluster.nodes.return_value.members[0]
    vars(worker).update(
        at="test-only",
        health="alive",
        membership="serving",
        placement="included",
        held=False,
        cpus=4,
        memory_total=8 * line_native.GIB,
        memory_in_use=line_native.GIB,
        disk=20 * line_native.GIB,
        disk_used=0,
    )
    client.cluster.pool.return_value = NS(volumes=[NS(size=10 * line_native.GIB, used=0)], reserve=0)
    driver = line_native.PointDriver(lab.journal.append)
    local = line_driver.LocalDriver()
    local.trial = driver.trial
    try:
        options = {k + "1": item["source"] for k, item in job["candidates"].items()}
        text = line_driver.guest_text(line_runtime.repo_patch.base(), options)
        start, cold = local._prepare(text)
        state = {"A": dict(start, branch=""), "cold": dict(cold, branch=""), "B": dict(start, branch="")}

        def read(vm):
            return state[proof._ROLES[vm.active["role"]]]

        def deliver(vm, msg):
            name = proof._ROLES[vm.active["role"]]
            assert msg["branch"] == name and len(json.dumps(msg).encode()) <= 4096
            state.update(local._exchange({name: msg}))

        monkeypatch.setattr(resident_native.Native, "read", read)
        monkeypatch.setattr(resident_native.Native, "deliver", deliver)
        report = proof.execute(job, driver)
        assert client.machine.create.call_args_list[0].kwargs["args"][2] == text
        assert not (lab.disks or lab.machines or lab.points)
        return dict(report, events=lab.journal)
    finally:
        local.close()


def test_live_contract_and_offline_cli(monkeypatch, lab, tmp_path):
    job = sample_job()
    assert proof.body("A")["examples"] == proof.body("B")["examples"] == proof.SPEC["examples"]
    assert "ftn" in proof.body("B")["request"] and "ftn" not in proof.body("A")["request"]
    report = simulated_trial(monkeypatch, lab, job)
    assert proof.validate(job, report) == report
    assert [b["attempts"][0]["passed"] for b in report["branches"]] == [False, True]
    with pytest.raises(ValueError, match="passing"):
        proof.bundle(job, report, "A")
    data = proof.bundle(job, report, "B")
    assert data == proof.bundle(job, report, "B")
    files = members(data)
    assert files["index.js"] == job["candidates"]["B"]["source"].encode()
    assert json.loads(files["evidence.json"])["report"] == report
    path = tmp_path / "test-only.zip"
    path.write_bytes(data)
    cmd = [sys.executable, "-BS", "-m", "scripts.verify_live", str(path)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "A 48/56" in result.stdout and "B 56/56" in result.stdout
    assert "20 additional probes" in result.stdout and "selected B" in result.stdout
    path.write_bytes(line_runtime._zip(dict(files, **{"change.patch": b"wrong"}).items()))
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "FAIL" in result.stderr
    path.write_bytes(b"not a ZIP")
    with pytest.raises(ValueError):
        verify_live.verify(path)


def test_recomputed_receipt_cannot_reuse_evidence(monkeypatch, lab):
    job = sample_job()
    report = simulated_trial(monkeypatch, lab, job)
    for path, value in (
        (("run_id",), "wr_" + "f" * 32),
        (("job_sha256",), "a" * 64),
        (("machines", "A"), report["machines"]["B"]),
        (("proof", "observations", 1, "nonce"), report["proof"]["branches"][0]["nonce"]),
        (("proof", "branches", 2, "marker"), report["proof"]["marker"]),
        (("proof", "branches", 0, "seq"), 2),
        (("branches", 0, "attempts", 0, "passed"), True),
    ):
        bad = deepcopy(report)
        part = bad
        for key in path[:-1]:
            part = part[key]
        part[path[-1]] = value
        with pytest.raises(ValueError):
            proof._check_result(job, bad)
    for kind, field, value in (
        ("point_ready", "ready", False),
        ("copy_intent", "frozen_boot", "dsk_forged"),
        ("restore_intent", "point_id", "pnt_other"),
        ("hibernate_intent", "machine_id", report["machines"]["B"]),
        ("awake", "worker_id", "another-worker"),
        ("cleanup", "remaining", {"disk": [], "point": [], "machine": ["mch_leaked"]}),
        ("cleanup", "verified", False),
        ("released", "operation_id", "op_" + "b" * 32),
        ("observed", "elapsed_ms", -1),
        ("observed", "extra", "unexpected field"),
    ):
        bad = deepcopy(report)
        next(e for e in bad["events"] if e["kind"] == kind)[field] = value
        with pytest.raises(ValueError):
            proof._check_journal(bad)
    for events in (report["events"][:-1], report["events"] + [False]):
        with pytest.raises(ValueError):
            proof.validate(job, dict(report, events=events))


def test_untrusted_envelope_or_unconfirmed_write_stops_before_export():
    job = sample_job()
    driver = Mock(mode="virtax")
    driver.apply.return_value = {"A": "not the generated file"}
    with pytest.raises(ValueError, match="Readback"):
        proof.execute(job, driver)
    driver.close.assert_called_once()
    driver.finish.assert_not_called()
    bad = deepcopy(job)
    bad["candidates"]["A"]["source"] += " // forbidden"
    for value in (bad, dict(job, digest="old"), dict(job, command="unexpected")):
        driver = Mock(mode="virtax")
        with pytest.raises(ValueError):
            proof.execute(value, driver)
        driver.prepare.assert_not_called()
        driver.close.assert_called_once()
    repeated = dict(job, candidates=dict.fromkeys("AB", job["candidates"]["A"]))
    with pytest.raises(ValueError, match="Identical"):
        proof.check_job(repeated)
    for key, value in (("model", "wrong"), ("cost_usd", 0.1), ("usage", {})):
        item = deepcopy(job["candidates"]["B"])
        item["agent"][key] = value
        with pytest.raises(ValueError):
            proof.proposal("B", item)
    with pytest.raises(ValueError, match="Native"):
        proof.execute(job, line_driver.LocalDriver())
