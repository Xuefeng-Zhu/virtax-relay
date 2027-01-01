"""Offline checks against synthetic and published transcripts. No provider or sockets."""

import json
import subprocess
import sys
from copy import deepcopy

import pytest

from scripts import move
from scripts import verify_egress as probe

EXISTING, NEW = probe.EXISTING, probe.NEW


def fixture():
    def listener(address):
        return dict(trial="trial", listener=address, events=[], rejected=[])

    def placement(worker, timestamp):
        return dict(
            worker=worker,
            utc_ns=timestamp,
            phase="running",
            moving=None,
            arriving=False,
            called_off=None,
        )

    def snapshot(tick):
        return dict(
            tick=tick,
            marker="marker",
            file_sha256="a" * 64,
            file_bytes=65536,
            progress={},
            witness_events=[],
        )

    before, after = snapshot(10), snapshot(20)
    local, remote, witness = [listener(address) for address in ("a", "b", "c")]
    ids = {key: key for key in ("network", "disk", "peer_disk", "machine", "peer")}
    data = dict(
        trial="trial",
        labels={"relay-move": "trial"},
        ids=ids,
        removed=list(ids.values()),
        source="worker-1",
        target="worker-0",
        passed=True,
        continuity=True,
        safe_to_drain=False,
        move_pending=False,
        public_ports_created=0,
        placement=[placement("worker-1", 1), placement("worker-0", 3), placement("worker-0", 5)],
        move_requested_ns=2,
        move_observed_ns=4,
        observation_ms=11000,
        local=local,
        remote=remote,
        witness=witness,
        witness_address="c",
        witness_started=True,
        before=before,
        after=after,
    )

    def add(side, name, seq, stage, ms):
        new = not name.endswith("existing")
        conn = name + (str(seq) if new else "")
        peer = "target" if new and stage == "after" else "source"
        side["events"].append(
            dict(
                stream=name,
                seq=seq,
                previous_ack=seq - 1,
                marker="marker",
                connection=conn,
                peer=peer,
                peer_port=30000 + (seq if new else 0),
                stage=stage,
                ms=ms,
            )
        )
        event = dict(
            seq=seq,
            ack=seq,
            marker="marker",
            connection=conn,
            ms=ms + 5,
            ack_stage=stage,
            peer=side["listener"],
            peer_port=28741,
            local_port=40000 + (seq if new else 0),
            socket_state="established",
            tcp_state=1,
        )
        for snapshot in [before, after] if stage == "before" else [after]:
            snapshot["progress"][name] = event.copy()
            if side is witness:
                snapshot["witness_events"].append(dict(stream=name, **event))

    add(local, "out_existing", 1, "before", 1)
    add(local, "out_new_source", 1, "before", 2)
    add(remote, "out_new_target", 1, "after", 3)
    before["progress"]["out_new_target"] = dict(seq=0, ack=0, error="TimeoutError")
    for seq, (stage, ms) in enumerate(
        [("before", 1), ("moving", 50), ("after", 1000), ("after", 5500), ("after", 10000)], 1
    ):
        add(witness, EXISTING, seq, stage, ms)
        add(witness, NEW, seq, stage, ms + 1)
    data["streams"] = move.summarize(
        local["events"] + remote["events"] + witness["events"], "marker", True
    )
    assert move.verify_witness(data)
    return data


def verify(data):
    return probe.verify(data, deepcopy(data["remote"]), deepcopy(data["witness"]))


def test_synthetic_control_is_separate():
    result = verify(fixture())
    assert result["existing"]["post_move_guest_acks"] == 3
    assert result["fresh"]["first_peer"] != result["fresh"]["last_peer"]
    assert result["control"]["out_existing"]["post_move_ack"] is False
    assert result["safe_to_drain"] is False


@pytest.mark.parametrize("flags", [[], ["-I", "-S"]])
def test_recorded_trial_cli(flags):
    result = json.loads(subprocess.check_output([sys.executable, "-B", *flags, probe.__file__]))
    existing, fresh = result["existing"], result["fresh"]
    assert existing["receiver_samples"] == 393
    assert existing["last_ack"] == existing["guest_acks"] == 390
    assert existing["post_move_guest_acks"] == 295
    assert fresh["receiver_samples"] == 100
    assert fresh["last_ack"] == fresh["guest_acks"] == 99
    assert fresh["post_move_guest_acks"] == 75
    assert existing["first_peer"] == existing["last_peer"] == fresh["first_peer"] == "host-1-ip-2"
    assert fresh["last_peer"] == "host-0-ip-3"
    for stream in (existing, fresh):
        assert min(stream["post_move_ack_span_ms"], stream["matched_receiver_span_ms"]) > 8000
    assert result["safe_to_drain"] is False


@pytest.mark.parametrize(
    "scenario", ["no_switch", "reverted", "wrong_source", "wrong_target", "changed_old"]
)
def test_origins_even_when_receiver_summaries_are_recomputed(scenario):
    data = fixture()
    witness = data["witness"]["events"]
    fresh = probe.rows(witness, NEW)
    if scenario == "no_switch":
        for row in fresh:
            row["peer"] = "source"
    elif scenario == "reverted":
        fresh[-2]["peer"] = "source"
    elif scenario == "wrong_source":
        data["local"]["events"][0]["peer"] = "another"
    elif scenario == "wrong_target":
        data["remote"]["events"][0]["peer"] = "another"
    else:
        for row in probe.rows(witness, EXISTING):
            row["peer"] = "other"
    data["streams"] = move.summarize(
        data["local"]["events"] + data["remote"]["events"] + witness, "marker", True
    )
    with pytest.raises(ValueError, match="(?i)origin"):
        verify(data)


@pytest.mark.parametrize("name", [EXISTING, NEW])
def test_receiver_packets_without_guest_post_move_ack(name):
    data = fixture()
    after = data["after"]
    after["witness_events"] = [
        row for row in after["witness_events"] if row["stream"] != name or row["ack_stage"] != "after"
    ]
    latest = probe.rows(after["witness_events"], name)[-1]
    after["progress"][name] = {k: v for k, v in latest.items() if k != "stream"}
    data["witness_acknowledged"][name]["after"] = 0
    with pytest.raises(ValueError, match="missing post-move guest ACK"):
        verify(data)


@pytest.mark.parametrize(
    "name,field,value",
    [
        (EXISTING, "peer_port", 32123),
        (EXISTING, "connection", "reopened"),
        (EXISTING, "peer", "target"),
        (EXISTING, "previous_ack", 0),
        (NEW, "previous_ack", 0),
        (NEW, "connection", NEW + "1"),
        (NEW, "seq", 123),
        (NEW, "ms", 0),
        (EXISTING, "stage", "before"),
    ],
)
def test_receiver_mismatch(name, field, value):
    data = fixture()
    probe.rows(data["witness"]["events"], name)[-1][field] = value
    with pytest.raises(ValueError):
        verify(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("local_port", 43210),
        ("peer", "other"),
        ("seq", 77),
        ("ack", 1),
        ("ack_stage", "moving"),
        ("ms", 5),
        ("socket_state", "closed"),
        ("tcp_state", 7),
        ("marker", "different"),
    ],
)
def test_guest_mismatch(field, value):
    data = fixture()
    probe.rows(data["after"]["witness_events"], EXISTING)[2][field] = value
    with pytest.raises(ValueError):
        verify(data)


def test_independent_transcript_disagrees():
    data = fixture()
    witness = deepcopy(data["witness"])
    witness["events"][-1]["connection"] = "different"
    with pytest.raises(ValueError, match="transcript"):
        probe.verify(data, data["remote"], witness)


def test_control_timeout_and_failed_fresh_attempt_are_separate_from_continuity():
    data = fixture()
    after = data["after"]
    after["progress"]["out_existing"] = dict(seq=2, ack=1, error="TimeoutError", socket_state="closed")
    after["witness_events"].insert(
        2,
        dict(
            stream=NEW,
            seq=1,
            ack=1,
            ms=30,
            peer="c",
            peer_port=28741,
            error="TimeoutError",
            socket_state="closed",
        ),
    )
    assert move.verify_witness(data)
    result = verify(data)
    assert result["fresh"]["guest_acks"] == 5
    assert not result["control"]["out_existing"]["post_move_ack"]


def test_both_recorders_must_cover_the_timeout():
    data = fixture()
    # Shorten just the guest ACK span without changing the observer's series.
    after = data["after"]
    probe.rows(after["witness_events"], EXISTING)[-1]["ms"] = 9005
    after["progress"][EXISTING]["ms"] = 9005
    with pytest.raises(ValueError, match="ACK window"):
        verify(data)


def test_listener_tail_cannot_extend_confirmed_window():
    data = fixture()
    events = data["witness"]["events"]
    last = probe.rows(events, EXISTING)[-1]
    last["ms"] = 9000
    events.append(dict(last, seq=6, previous_ack=5, ms=11000))
    data["streams"] = move.summarize(
        data["local"]["events"] + data["remote"]["events"] + events, "marker", True
    )
    with pytest.raises(ValueError, match="ACK window"):
        verify(data)
