"""Checks on the application ledger, independent of the Relay controller ledger."""

import re
from collections import Counter


class ProtectionError(ValueError):
    """Do not admit the proposed recovery or claim durability on this evidence."""


def require(condition, detail):
    if not condition:
        raise ProtectionError(detail)


def lsn(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[0-9A-F]{1,8}/[0-9A-F]{1,8}", value), "Invalid LSN"
    )
    high, low = value.split("/")
    return (int(high, 16) << 32) + int(low, 16)


def recovery_segments(manifest, *, system_id, timeline, target, segment_bytes):
    """Conservative single-timeline recovery. Never infer a history branch from filenames."""
    require(str(manifest.get("System-Identifier")) == str(system_id), "Wrong PostgreSQL cluster")
    ranges = manifest.get("WAL-Ranges", [])
    require(len(ranges) == 1 and ranges[0]["Timeline"] == timeline, "Unexpected WAL timeline")
    require(
        type(segment_bytes) is int
        and 2**20 <= segment_bytes <= 2**30
        and segment_bytes & (segment_bytes - 1) == 0,
        "Invalid WAL segment size",
    )
    start, end = lsn(ranges[0]["Start-LSN"]), lsn(ranges[0]["End-LSN"])
    stop = lsn(target)
    require(0 < start <= end <= stop, "Target precedes base backup")
    first, last = start // segment_bytes, (stop - 1) // segment_bytes
    require(last - first < 65536, "Archive window too large for one verification")
    per_log = 2**32 // segment_bytes
    return [f"{timeline:08X}{i // per_log:08X}{i % per_log:08X}" for i in range(first, last + 1)]


def verify_archive(required, expected, observed):
    require(required and len(required) == len(set(required)), "Empty or duplicate WAL plan")
    for name in required:
        require(name in expected and name in observed, f"Missing WAL segment {name}")
        require(
            re.fullmatch("[a-f0-9]{64}", expected[name]) and observed[name] == expected[name],
            f"Damaged WAL segment {name}",
        )


def require_sync(evidence, *, receiver, system_id, timeline, through):
    """A named standby must cover the WAL fence, not merely have a working connection."""
    require(evidence.get("fsync") == "on" and evidence.get("receiver_fsync") == "on", "fsync disabled")
    require(evidence.get("synchronous_commit") == "on", "Commit is not waiting for remote flush")
    require(evidence.get("standby_names") == f"FIRST 1 ({receiver})", "Unexpected standby policy")
    require(evidence.get("receiver") == receiver, "Wrong receiver")
    require(evidence.get("state") == "streaming" and evidence.get("sync_state") == "sync", "No sync")
    for key in ("system_id", "receiver_system_id"):
        require(str(evidence.get(key)) == str(system_id), "Wrong replication cluster")
    require(evidence.get("receiver_in_recovery") is True, "Receiver is not a standby")
    require(evidence.get("timeline") == evidence.get("received_tli") == timeline, "Wrong timeline")
    for key in ("flush_lsn", "received_lsn", "replay_lsn"):
        require(lsn(evidence.get(key)) >= lsn(through), f"Standby behind at {key}")


def reconcile_orders(receipts, recovered, *, confirmed, unknown=()):
    """Join external successful responses to exact row contents, including the original xid."""
    ids = [row["id"] for row in receipts]
    require(ids == list(confirmed) and len(set(ids)) == len(ids), "Incomplete receipt sequence")
    require(len({row["xid"] for row in receipts}) == len(ids), "Repeated transaction ID")
    fences = [lsn(row["lsn"]) for row in receipts]
    require(all(a < b for a, b in zip(fences, fences[1:])), "Unordered receipt LSNs")
    rows = {row["id"]: row for row in recovered}
    require(len(rows) == len(recovered), "Duplicate order after recovery")
    require(not set(ids).intersection(unknown), "Ambiguous success receipt")
    require(set(rows) <= set(ids).union(unknown), "Unexpected recovered order")
    for item in receipts:
        expected = {k: item[k] for k in ("id", "xid", "format", "state")}
        require(rows.get(item["id"]) == expected, f"Missing or changed confirmed order {item['id']}")
    return {
        "confirmed": len(ids),
        "lost": 0,
        "unacknowledged": {str(key): "present" if key in rows else "absent" for key in unknown},
    }


def redis_gap(source, replica, *, before, after, consumed, uncertain):
    """Report only observed differences. An unobserved write cannot be charged as an ACK loss."""
    require(source["id"] == replica["id"] and bool(source["id"]), "Divergent Redis history")
    start, stop = replica["offset"], source["offset"]
    require(type(start) is int and type(stop) is int and 0 <= start <= stop, "Invalid Redis offsets")
    require(not set(uncertain).intersection(before["keys"]), "Unknown operation also marked successful")
    queued = Counter(before["queue"])
    restored = Counter(after["queue"])
    return {
        "mode": "persistent",
        "warning": "Asynchronous replication can lose recently acknowledged writes.",
        "last_replica_offset": start,
        "last_sampled_source_offset": stop,
        "observed_gap_bytes": stop - start,
        "unobserved_tail": {"after_offset": stop, "end_offset": None},
        "uncertain": {key: after["keys"].get(key) for key in uncertain},
        "missing_keys": sorted(before["keys"].keys() - after["keys"].keys()),
        "stale_keys": sorted(
            k
            for k in before["keys"].keys() & after["keys"].keys()
            if before["keys"][k] != after["keys"][k]
        ),
        "missing_queue_items": sorted((queued - restored).elements()),
        "redeliverable": sorted(((restored - queued) & Counter(consumed)).elements()),
    }
