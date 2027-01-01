"""Opt-in three-host Relay controller for a dedicated Virtax installation.

Every replica talks only to its own Virtax control. The SDK forwards through
that local endpoint. The installation binding covers the entire topology, so
a change of Raft leader or PostgreSQL writer does not rebind the ledger.
"""

import json
import time
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network

import virtax

from durable import PointActivity
from scripts.compute_check import CLUSTER_BUILD, CLUSTER_RULES, cluster_report

from .activity_point import ActivityPoint
from .controller import Conflict as PlacementConflict
from .ha_writer import WriterReplica
from .pair_pool import PairAdapter
from .provider import ReviewRequired

QUEUE = "relay.ha.duration.v1"
ACTIVITY = "duration.virtax.v1"
STEP = "compute"
CAPTURE = STEP + "/@virtax-point"
RESTORE = STEP + "/@virtax-restore"
FLOW = {
    "steps": {STEP: dict(kind="activity", name=ACTIVITY, checkpoint="virtax-point", backoff=0)},
    "output": {"$ref": "steps.compute"},
}
PRIVATE = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


@dataclass(frozen=True)
class Placement:
    controls: tuple[str, ...]
    workers: tuple[str, ...]
    origin: int

    def __post_init__(self):
        addresses = self.controls + self.workers
        if (
            type(self.origin) is not int
            or self.origin not in range(3)
            or len(self.controls) != 3
            or len(self.workers) != 3
            or len(set(addresses)) != 6
            or any(
                type(x) is not str or not any(IPv4Address(x) in net for net in PRIVATE)
                for x in addresses
            )
        ):
            raise ValueError("Expected three distinct private control and worker address pairs")

    @property
    def control_map(self):
        return {f"ctl-{i}": ip for i, ip in enumerate(self.controls)}

    @property
    def worker_map(self):
        return {f"worker-{i}": ip for i, ip in enumerate(self.workers)}

    def match(self, nodes):
        members = [m for m in nodes.members if m.kind == "worker"]
        if (
            len(nodes.controls) != 3
            or len(members) != 3
            or {n.name: n.at for n in nodes.controls} != self.control_map
            or {n.name: n.at for n in members} != self.worker_map
            or nodes.leader not in self.control_map
            or any(n.held for n in nodes.controls if n.name == nodes.leader)
        ):
            raise ReviewRequired("Unexpected Virtax membership or election in progress")
        return nodes.leader


class QuorumAdapter(PairAdapter):
    def __init__(self, layout):
        self.layout = layout
        self.source = f"worker-{layout.origin}"
        self.target = f"worker-{(layout.origin + 1) % 3}"
        self.workers = tuple(layout.worker_map)
        super().__init__()
        if self._local not in layout.controls:
            self.close()
            raise ValueError("Local control is outside the installation")
        # Include the fixed placement, never the address of the caller or the
        # current leader. Reconfiguration requires an explicit ledger migration.
        self.endpoint = (
            self.endpoint.partition("@")[0]
            + "@"
            + json.dumps([layout.controls, layout.workers, layout.origin], separators=(",", ":"))
        )

    def _report(self):
        # Keep the signed single-control checker intact. Validate its two
        # control-specific conditions against all voters in the same snapshot.
        checks, version, nodes, pool = cluster_report(self.client.cluster, False)
        self.layout.match(nodes)
        for check in checks:
            if check["label"] == "Control":
                check.update(
                    ok=all(not member.held for member in nodes.controls),
                    detail="Three pinned controls, elected leader, no holds",
                )
            elif check["label"] == "Version":
                check["ok"] = (
                    not version.differing
                    and version.build == CLUSTER_BUILD
                    and version.rules in CLUSTER_RULES
                    and all(member.build == version.build for member in nodes.controls)
                )
        return checks, version, nodes, pool

    def _verify_topology(self, kind, args):
        nodes = self.client.cluster.nodes()
        leader = self.layout.match(nodes)
        if kind == "restore" and leader == f"ctl-{self.layout.origin}":
            raise ReviewRequired("Original control still has authority")
        return leader

    def health(self):
        nodes = self.client.cluster.nodes()
        self.layout.match(nodes)
        return self._health(nodes)

    def eligible(self):
        nodes = self.client.cluster.nodes()
        leader = self.layout.match(nodes)
        health = self._health(nodes)
        origin = self.layout.origin
        if self.layout.controls[origin] == self._local:
            return leader == f"ctl-{origin}" and all(status == "alive" for status in health.values())
        return leader != f"ctl-{origin}" and health == {
            name: "dead" if name == self.source else "alive" for name in self.workers
        }


def submit(engine, tenant, key, *, drill=False):
    return engine.start(tenant, key, FLOW, {"drill": drill})


def handlers(point):
    activity = point.handler()

    def resume(ctx, inputs, receipt, guest):
        if ctx.attempt == 1 and inputs == {"drill": True}:
            # Give the independent operator a bounded fault window. This signal
            # only records readiness. The standby never reads it to cause a retry.
            with ctx.engine.database.connect() as db, db.transaction():
                ctx.engine.fence(db, ctx.lease)
                ctx.engine.signal(
                    ctx.lease.tenant, ctx.lease.run_id, "armed", "armed", receipt["point_id"], db=db
                )
            time.sleep(300)
            raise TimeoutError("No fault injected")
        return activity.resume(ctx, inputs, receipt, guest)

    return {ACTIVITY: PointActivity(activity.prepare, activity.restore, resume)}


class Replica(WriterReplica):
    """Gate a Point delivery on both elections and confirmed worker placement."""

    def __init__(self, database, adapter, worker, *, lease_seconds=15):
        self.adapter = adapter

        def eligible():
            try:
                return adapter.eligible()
            except (virtax.Unavailable, ReviewRequired, PlacementConflict):
                return False

        super().__init__(
            database,
            worker,
            QUEUE,
            eligible,
            lambda: handlers(ActivityPoint(database, adapter)),
            lease_seconds=lease_seconds,
        )
