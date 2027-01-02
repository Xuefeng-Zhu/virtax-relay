"""Worker-side pressure sampler. SDK observations never run in a Hub request."""

from collections import Counter

from scripts.hub_performance import compare, integer, latency, name, requests
from server.hub.catalog import environment
from server.hub.identity import grant, require
from server.hub.monitor import _seconds
from server.hub.runtime import check_allocation


def request_pressure(window):
    """Compare complete first-attempt populations using the same timing rules as Q02."""
    duration = integer(window["duration_ms"], 1)
    deadline = integer(window["timeout_ms"], 1)
    count = integer(window["planned_first"], 1)
    mixes = []
    measurements = []
    for group in ("baseline", "current"):
        rows, _ = requests(window[group], duration, deadline)
        if len(rows) != count or any(r.get("dataset_ok", True) is not True for r in rows):
            raise ValueError("Missing first attempts")
        mixes.append(Counter((name(row["route"]), row["sent_ms"] // 1000) for row in rows))
        measurements.append(latency(rows, deadline))
    base, current = measurements
    compare(current, base)
    return dict(
        baseline_p99_ms=base["p99_ms"],
        current_p99_ms=current["p99_ms"],
        timeout_delta_pp=current["timeout_delta_pp"],
        mix_matched=mixes[0] == mixes[1],
    )


def _storage(pool, worker):
    """Admit only a complete single-volume inventory for this writer."""
    try:
        (volume,) = pool.volumes
        size, reserve = integer(volume.size, 1), integer(pool.reserve)
        handed, used = integer(volume.handed), integer(volume.used)
        if reserve > size or not used <= handed <= size:
            raise ValueError("Invalid pool capacity")
        free = {}
        counted_handed = counted_used = 0
        for share in volume.by:
            node = name(share.node)
            limit, held = integer(share.handed), integer(share.used)
            if node in free or held > limit:
                raise ValueError("Invalid worker share")
            free[node] = limit - held
            counted_handed += limit
            counted_used += held
        if worker not in free or (counted_handed, counted_used) != (handed, used):
            raise ValueError("Incomplete pool inventory")
    except (AttributeError, TypeError) as exc:
        raise ValueError("Unknown pool inventory") from exc
    return min(size - used, free[worker]), reserve


class SnapshotHealth:
    """Combine the actual writer's pool share and an independent observer's latest window."""

    def __init__(self, database, actor_id, platform, read_window, *, reserve_bytes, capture_bound_bytes):
        self.database, self.actor_id = database, actor_id
        self.platform, self.read_window = platform, read_window
        self.reserve = integer(reserve_bytes, 1)
        self.bound = integer(capture_bound_bytes, 1)

    def _binding(self, db, pid):
        access = grant(db, self.actor_id, pid, "owner")
        gate = db.execute(
            """SELECT epoch FROM hub_feature WHERE project_id=%s AND feature='investigation'
            AND enabled FOR SHARE""",
            (pid,),
        ).fetchone()
        env = environment(db, pid)
        allocation = env["observed"].get("allocation")
        if not gate or env["status"] != "ready" or not env["revision_id"] or not allocation:
            return None
        op = dict(kind="capture", project_id=pid, environment_id=env["id"], generation=env["generation"])
        check_allocation(db, op, allocation, fresh=False)
        return access, gate["epoch"], env["revision_id"], op, allocation

    def __call__(self, pid):
        with self.database.connect() as db, db.transaction():
            binding = self._binding(db, pid)
            if not binding:
                return {}
            started = _seconds(db)
        _, epoch, revision, op, allocation = binding
        observed = self.platform.hosting_inventory(dict(op), allocation["vm"])
        require(observed == allocation, 409, "ownership", "Snapshot writer changed")
        # A pool's free bytes do not establish local availability or a free log segment.
        available, sdk_reserve = _storage(self.platform.client.cluster.pool(), allocation["worker"])
        window = self.read_window(pid)
        scope = dict(
            project_id=pid,
            environment_id=op["environment_id"],
            generation=op["generation"],
            revision_id=revision,
            worker=allocation["worker"],
            host=allocation["host"],
            vm=allocation["vm"],
        )
        require(
            window["scope"] == scope and type(window["scope"]["generation"]) is int,
            409,
            "identity",
            "Observer scope changed",
        )
        at = integer(window["observed_at"])
        with self.database.connect() as db, db.transaction():
            require(
                self._binding(db, pid) == binding and at <= _seconds(db),
                409,
                "changed",
                "Observation no longer current",
            )
        return dict(
            environment_id=op["environment_id"],
            generation=op["generation"],
            revision_id=revision,
            feature_epoch=epoch,
            observed_at=min(started, at),
            segment_available=window.get("segment_available") is True,
            available_bytes=available,
            # The writer can run out of segments while peers still have room.
            reserve_bytes=max(self.reserve, sdk_reserve),
            capture_bound_bytes=self.bound,
            **request_pressure(window),
        )
