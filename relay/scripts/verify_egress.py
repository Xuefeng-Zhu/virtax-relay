"""Check a third endpoint's TCP observations against guest ACKs offline.

Times are monotonic within each recorder. The phase echoed by the listener
links the clocks without assuming synchronization. No source-drain test.
"""

import argparse
import json
import math
import sys
from pathlib import Path

if __package__:
    from .verify_pair import STAGES, Mismatch, check, expect, read
else:
    # -I omits the script directory. Resolve our sibling, never the data directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_pair import STAGES, Mismatch, check, expect, read

DEFAULT = Path(__file__).resolve().parents[1] / "results" / "egress"
EXISTING, NEW = "witness_existing", "witness_new"


def rows(events, name):
    return [event for event in events if event["stream"] == name]


def port(value):
    return type(value) is int and 0 < value <= 65535


def ordered(events):
    last = -1
    for event in events:
        now = event["ms"]
        check(
            type(now) in (float, int) and math.isfinite(now) and now >= 0 and now > last,
            "Non-monotonic event time",
        )
        last = now


def observer(record, side, saved, names):
    # The stop reply and independent file describe the same frozen snapshot.
    # Both may contain samples that came after the guest's last status read.
    embedded = record[side]
    expect(embedded, side, trial=record["trial"])
    expect(saved, "Observer transcript", **embedded)
    check(all(row["stream"] in names for row in saved["events"]), "Stream on wrong listener")


def move(record):
    source, target = record["source"], record["target"]
    check(source != target and record["trial"], "Move identity")
    expect(
        record,
        "Move",
        passed=True,
        safe_to_drain=False,
        move_pending=False,
        continuity=True,
        public_ports_created=0,
        labels={"relay-move": record["trial"]},
    )
    check(not any(k in ("pending", "error") or k.endswith("_error") for k in record), "Incomplete run")
    check(set(record["ids"]) == {"network", "disk", "machine", "peer", "peer_disk"}, "Trial resources")
    ids = list(record["ids"].values())
    check(
        len(set(ids)) == len(ids) == 5 and sorted(record["removed"]) == sorted(ids), "Incomplete cleanup"
    )
    start, end = record["move_requested_ns"], record["move_observed_ns"]
    check(start < end and 8000 < record["observation_ms"] < math.inf, "Move or observation window")
    history = record["placement"]
    times = [event["utc_ns"] for event in history]
    check(
        times == sorted(times) and not any(event["called_off"] for event in history), "Placement history"
    )
    for worker, events in (
        (source, [row for row in history if row["utc_ns"] < start]),
        (target, [row for row in history if start <= row["utc_ns"] <= end]),
        (target, [row for row in history if row["utc_ns"] > end]),
    ):
        check(events, "Missing placement")
        expect(events[-1], "Placement", worker=worker, phase="running", moving=None, arriving=False)
    before, after = record["before"], record["after"]
    check(
        before["marker"] and before["tick"] < after["tick"] and len(before["file_sha256"]) == 64,
        "Guest marker, tick or file",
    )
    expect(before, "Initial guest", file_bytes=65536)
    expect(
        after,
        "Moved guest",
        marker=before["marker"],
        file_bytes=65536,
        file_sha256=before["file_sha256"],
    )


def receiver(record, side, name):
    """A receiver records sends. Only the guest can confirm receipt."""
    events = rows(record[side]["events"], name)
    check(events, "Missing receiver samples")
    ordered(events)
    stages = [event["stage"] for event in events]
    check(stages == sorted(stages, key=STAGES.index), "Reversed stages")
    marker = record["before"]["marker"]
    connections = set()
    prior = prior_ack = 0
    seen = {0}
    for event in events:
        seq = event["seq"]
        check(type(seq) is int and seq > prior and "error" not in event, "Invalid receiver sequence")
        ack = event["previous_ack"]
        check(type(ack) is int and ack in seen and ack >= prior_ack, "Invalid receiver ACK")
        check(event["peer"] and port(event["peer_port"]) and event["connection"], "Invalid endpoint")
        expect(event, name, marker=marker)
        if name.endswith("existing"):
            expect(
                event,
                name,
                seq=prior + 1,
                previous_ack=prior,
                **{k: events[0][k] for k in ("connection", "peer", "peer_port")},
            )
        else:
            check(event["connection"] not in connections, "Reused new connection")
        connections.add(event["connection"])
        seen.add(seq)
        prior, prior_ack = seq, ack
    gaps = [round(b["ms"] - a["ms"], 3) for a, b in zip(events, events[1:])]
    expect(
        record["streams"][name],
        name,
        samples={stage: stages.count(stage) for stage in STAGES},
        peers=sorted({r["peer"] for r in events}),
        connections=len(connections),
        sequence_breaks=sum(b["seq"] != a["seq"] + 1 for a, b in zip(events, events[1:])),
        ack_mismatches=sum(r["previous_ack"] != r["seq"] - 1 for r in events),
        errors=0,
        max_gap_ms=max(gaps, default=None),
    )
    return {event["seq"]: event for event in events}


def witness_stream(record, name):
    received = receiver(record, "witness", name)
    events = rows(record["after"]["witness_events"], name)
    baseline = rows(record["before"]["witness_events"], name)
    check(
        baseline
        and any(row.get("ack_stage") == "before" for row in baseline)
        and all(row.get("ack_stage", "before") == "before" for row in baseline),
        f"{name} missing baseline ACK",
    )
    for snapshot, history in (("before", baseline), ("after", events)):
        check(
            history[-1] == dict(stream=name, **record[snapshot]["progress"][name]),
            "Guest progress differs from history",
        )
    seq = ack = 0
    confirmed = []
    for event in events:
        expect(event, "Guest endpoint", peer=record["witness"]["listener"], peer_port=28741)
        failed = "error" in event
        if failed:
            check(name == NEW and event["seq"] in (seq, seq + 1), "Existing connection failed")
            expect(event, "Failed fresh attempt", socket_state="closed", ack=ack)
            if event["seq"] == seq:
                continue
        seq += 1
        expect(event, "Guest sequence", seq=seq)
        if seq in received:
            expect(received[seq], "Previous ACK", previous_ack=ack)
        if failed:
            continue
        check(seq in received and port(event["local_port"]), "Unobserved ACK or missing local port")
        sent = received[seq]
        expect(
            event,
            "Witness ACK",
            socket_state="established",
            tcp_state=1,  # Linux TCP_INFO sampled immediately after this ACK.
            ack=seq,
            ack_stage=sent["stage"],
            connection=sent["connection"],
            marker=sent["marker"],
        )
        if name == EXISTING:
            expect(event, "Guest socket", local_port=events[0]["local_port"])
        confirmed.append(event)
        ack = seq
    post = [row for row in confirmed if row["ack_stage"] == "after"]
    check(post, f"{name} missing post-move guest ACK")
    expect(
        record["witness_acknowledged"],
        "Guest ACK counts",
        **{name: {s: sum(row["ack_stage"] == s for row in confirmed) for s in STAGES}},
    )
    first, last = received[post[0]["seq"]], received[post[-1]["seq"]]
    guest_span = post[-1]["ms"] - post[0]["ms"]
    listener_span = last["ms"] - first["ms"]
    check(min(guest_span, listener_span) > 8000, f"Insufficient {name} post-move ACK window")
    return dict(
        receiver_samples=len(received),
        post_move_receiver_samples=record["streams"][name]["samples"]["after"],
        guest_acks=len(confirmed),
        post_move_guest_acks=len(post),
        last_ack=ack,
        first_peer=received[confirmed[0]["seq"]]["peer"],
        last_peer=last["peer"],
        post_move_ack_span_ms=round(guest_span, 3),
        matched_receiver_span_ms=round(listener_span, 3),
        max_receiver_gap_ms=record["streams"][name]["max_gap_ms"],
    )


def origins(record, source, target):
    """Use control traffic to identify the workers' NAT addresses, not their listener aliases."""
    check(source != target and record["witness_address"] not in (source, target), "Origins not distinct")
    local = record["local"]["events"]
    remote = record["remote"]["events"]
    check({e["peer"] for e in local if e["stage"] == "before"} == {source}, "Source control origin")
    check({e["peer"] for e in remote if e["stage"] == "after"} == {target}, "Target control origin")

    # A new flow can switch during the move itself. No fresh flow may switch back.
    switched = False
    for event in rows(record["witness"]["events"], NEW):
        if event["peer"] == target:
            switched = True
        check(event["peer"] == (target if switched else source), "Unexpected fresh origin")
        if event["stage"] != "moving":
            check(switched == (event["stage"] == "after"), "Fresh origin contradicts placement")


def verify(record, remote, witness):
    move(record)
    expect(record, "Independent listener", witness_address=witness["listener"], witness_started=True)
    expect(record["local"], "Control listener", trial=record["trial"])
    observer(record, "remote", remote, {"out_new_target"})
    observer(record, "witness", witness, {EXISTING, NEW})
    check(
        len({record[side]["listener"] for side in ("local", "remote", "witness")}) == 3,
        "Repeated observer endpoint",
    )
    before = record["before"]["witness_events"]
    events = record["after"]["witness_events"]
    check(
        events[: len(before)] == before and all(e["stream"] in (EXISTING, NEW) for e in events),
        "Guest history changed",
    )
    ordered(events)
    existing = witness_stream(record, EXISTING)
    fresh = witness_stream(record, NEW)
    origins(record, existing["first_peer"], fresh["last_peer"])
    ids = {r["connection"] for r in witness["events"]}
    check(len(ids) == len(rows(witness["events"], NEW)) + 1, "Overlapping sockets")

    # Old worker-local path is a control, including when it fails after motion.
    control = {}
    for name in ("out_existing", "out_new_source", "out_new_target"):
        data = receiver(record, "remote" if name == "out_new_target" else "local", name)
        ack = 0
        for phase in ("before", "after"):
            snapshot = record[phase]["progress"][name]
            check(type(snapshot["ack"]) is int and snapshot["ack"] >= ack, "Control ACK reversed")
            ack = snapshot["ack"]
            check(ack == 0 or ack in data, "Unknown control ACK")
            if "error" not in snapshot:
                check(ack in data, "Missing control ACK")
                expect(
                    snapshot,
                    "Control ACK",
                    seq=ack,
                    marker=data[ack]["marker"],
                    connection=data[ack]["connection"],
                    ack_stage=data[ack]["stage"],
                )
            if phase == "before" and name != "out_new_target":
                check(ack and data[ack]["stage"] == "before", "Missing control baseline")
        control[name] = dict(
            after_samples=sum(row["stage"] == "after" for row in data.values()),
            last_ack=ack,
            post_move_ack=bool(ack and data[ack]["stage"] == "after"),
        )
    check(control["out_new_target"]["post_move_ack"], "No target control ACK")
    checks = (
        "trial_identity",
        "guest_history",
        "observation_window",
        "same_socket",
        "ack_chain",
        "post_move_ack",
        "new_connections",
        "new_post_move_ack",
    )
    expect(record, "Witness checks", witness_verified=True, witness_checks=dict.fromkeys(checks, True))
    return dict(
        consistent=True,
        source=record["source"],
        target=record["target"],
        observation_ms=record["observation_ms"],
        existing=existing,
        fresh=fresh,
        control=control,
        safe_to_drain=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=DEFAULT)
    directory = parser.parse_args().directory
    try:
        result = verify(*(read(directory, name) for name in ("network", "observer", "witness")))
    except Mismatch as error:
        sys.exit(f"FAIL  {error}")
    except (OSError, TypeError, ValueError, KeyError, IndexError, OverflowError):
        sys.exit("FAIL  Missing or inconsistent egress evidence")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
