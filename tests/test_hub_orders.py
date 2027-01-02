"""C02 observer failure controls. No Docker daemon or external endpoint required."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from scripts import hub_orders as lab


def test_checkout_info_distinguishes_a_source_download_from_its_parent(tmp_path):
    root = tmp_path / "api"
    head = lab.source_repo("api", tmp_path)
    assert lab.checkout_info(root) == {"head": head, "changes": []}
    download = root / "download"
    download.mkdir()
    (download / "README.md").write_text("source copy")
    assert lab.checkout_info(download) == {"head": None, "changes": None}
    assert lab.checkout_info(root)["changes"] == ["?? download/README.md"]


def receipts(n):
    payload = json.dumps({"id": n, "key": f"ship-{n}"}, sort_keys=True).encode()
    return [
        {
            "id": n,
            "key": f"ship-{n}",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "code": code,
            "at_ns": start,
        }
        for code, start in ((503, n * 10 + 2), (200, n * 10 + 3))
    ]


def observed(rows, events, tick, version):
    return {
        "observed": {"ticks": tick, "version": version, "orders": rows, "end_ns": 20_000},
        "receipts": events,
        "html": "".join(f"<td>{i}</td><td>{state}</td>" for i, state in rows),
    }


def example(version=41):
    ids = [order["id"] for order in lab.ORDERS]
    state = "shipped" if version == 41 else "incompatible"
    rows = [[i, state] for i in ids]
    events = [event for i in ids for event in receipts(i)] if version == 41 else []
    prior = observed([], [], 0, version)
    batch = []
    for tick in (1, 2, 3):
        if tick == 3:
            ids = [lab.CONTROL["id"]]
            rows = rows + [[ids[0], "shipped"]]
            events = events + receipts(ids[0])
        attempts = [
            {"id": i, "code": 200, "created": tick != 2, "start_ns": i * 10, "end_ns": i * 10 + 1}
            for i in ids
        ]
        after = observed(rows, events, tick, version)
        batch.append(
            {"initial": copy.deepcopy(prior), "submissions": attempts, "final": copy.deepcopy(after)}
        )
        prior = after
    return batch


@pytest.mark.parametrize("version, count", [(41, 17), (42, 1)])
def test_independent_dispatch_and_latency(version, count):
    metrics = lab.verify(*example(version), version)
    assert sum(row["accepted"] for row in metrics) == count
    assert sum(row["retries"] for row in metrics) == count
    assert metrics[-1]["delivery_ms"] == 3 / 1e6
    assert all(row["http_ms"] == 1 / 1e6 for row in metrics)


@pytest.mark.parametrize(
    "damage,reason",
    [
        ("self_report", "dispatch IDs/count"),
        ("extra", "dispatch IDs/count"),
        ("wrong_order", "dispatch IDs/count"),
        ("payload", "changed retry payload"),
        ("out_of_order", "retry sequence"),
        ("negative_latency", "invalid latency"),
        ("replayed", "idempotent seed"),
        ("late", "state changed between probes"),
        ("prior_data", "dirty start"),
        ("cron_stopped", "version or cron"),
    ],
)
def test_no_false_success(damage, reason):
    batch = example()
    seed, replay, _ = batch
    events = seed["final"]["receipts"]
    if damage == "self_report":
        events.clear()  # API and HTML both say shipped, but the carrier never saw an order.
    elif damage == "extra":
        events.append(events[0])
    elif damage == "wrong_order":
        events[0]["id"] = 22
    elif damage == "payload":
        events[1]["sha256"] = "0" * 64
    elif damage == "out_of_order":
        events.reverse()
    elif damage == "negative_latency":
        seed["submissions"][0]["end_ns"] = 0
    elif damage == "replayed":
        replay["submissions"][0]["created"] = True
    elif damage == "late":
        replay["initial"]["receipts"].append(events[0])
    elif damage == "prior_data":
        seed["initial"]["observed"]["orders"].append([4, "shipped"])
    elif damage == "cron_stopped":
        replay["final"]["observed"]["ticks"] = 1
    with pytest.raises(ValueError, match=reason):
        lab.verify(*batch, 41)


def test_repositories_are_separate_and_reproducible(tmp_path):
    copies = []
    for suffix in ("one", "two"):
        dest = tmp_path / suffix
        dest.mkdir()
        commits = {name: lab.source_repo(name, dest) for name in ("web", "api")}
        assert commits["web"] != commits["api"]
        for name in commits:
            repo = dest / name
            assert (
                Path(lab.run("git", "rev-parse", "--show-toplevel", cwd=repo)).resolve()
                == repo.resolve()
            )
            assert lab.run("git", "branch", "--show-current", cwd=repo) == "main"
            assert not lab.run("git", "remote", cwd=repo)
        copies.append(commits)
    assert copies[0] == copies[1]
