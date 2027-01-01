"""The local positive and negative controls run separate, real Python interpreters."""

import json
from pathlib import Path

import pytest

from scripts import resident, resident_guest, resident_link, verify_resident


def test_real_resident_and_disk_only_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRTAX_API_KEY", "operator-only-do-not-copy")
    monkeypatch.setattr(resident.sybil, "ask", lambda _: pytest.fail("Network call in fixture"))
    folder = tmp_path / "record"
    record = resident.run(folder)
    assert verify_resident.verify(record)["model"] == "fixture"
    samples = {e["label"]: e["status"] for e in record["events"] if e["kind"] == "sample"}
    assert [
        samples[k]["seq"] for k in ("initial", "boundary", "local_proof", "cap_request", "complete")
    ] == [1, 3, 4, 5, 7]
    assert samples["boundary"]["session_sha256"] == samples["restart"]["session_sha256"]
    assert samples["boundary"]["pipe_digest"] != samples["restart"]["pipe_digest"]
    assert samples["initial"]["pid"] == samples["complete"]["pid"] != samples["restart"]["pid"]
    assert "operator-only-do-not-copy" not in json.dumps(record) + resident.source()
    assert (folder / "fee.py").read_text() == record["artifact"]["source"]
    with pytest.raises(FileExistsError):
        resident.run(folder)


def test_live_route_failure_leaves_one_unresolved_request(tmp_path, monkeypatch):
    def unavailable(_):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(resident.sybil, "ask", unavailable)
    folder = tmp_path / "failure"
    with pytest.raises(RuntimeError, match="catalog unavailable"):
        resident.run(folder, live=True)
    record = json.loads((folder / "trial.json").read_bytes())
    assert [e["kind"] for e in record["events"]][-2:] == ["model_request", "cleanup"]
    assert not (folder / "fee.py").exists()
    with pytest.raises(ValueError):
        verify_resident.verify(record)


def test_invalid_edit_is_never_executed(tmp_path, monkeypatch):
    monkeypatch.setattr(resident, "fixture", lambda stage: ("print(minutes)", {"model": "fixture"}))
    with pytest.raises(ValueError):
        resident.run(tmp_path / "invalid")


def test_agent_retries_only_against_the_failed_patch(tmp_path, monkeypatch):
    real = resident.fixture
    calls = []

    def respond(stage):
        calls.append(stage)
        if len(calls) == 1:
            return ("minutes", {"model": "fixture"})
        return real(stage)

    monkeypatch.setattr(resident, "fixture", respond)
    record = resident.run(tmp_path / "retry")
    assert calls == ["base", "base", "cap"]
    assert verify_resident.verify(record)["model_calls"] == {"base": 2, "cap": 1}


def test_measured_guest_and_diff_match_current_source():
    root = Path(__file__).resolve().parents[1] / "results/resident"
    record = json.loads((root / "trial.json").read_bytes())
    assert record["guest_sha256"] == resident_guest.digest(resident.source().encode())
    assert verify_resident.verify(record)["live"]
    for name, key in [("fee.py", "source"), ("fee.diff", "diff")]:
        assert (root / name).read_text() == record["artifact"][key]


@pytest.mark.parametrize("alias", ["-F", "abc user", "ssh://host", "host;date"])
def test_link_refuses_ambiguous_alias(alias):
    with pytest.raises(ValueError):
        resident_link.Link(alias, "a" * 32, lambda _: None)
