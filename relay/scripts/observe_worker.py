"""Read a Relay machine's placement and worker health. Never authorize recovery or drain."""

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import virtax

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.resident_native import deadline  # noqa: E402
from server.native import NativeProvider, _boot, _owned  # noqa: E402
from server.provider import ReviewRequired  # noqa: E402

VERSION = "0.1.25"


class Inconclusive(Exception):
    """Only locally defined reason codes belong in the public report."""


def require(ok, reason):
    if not ok:
        raise Inconclusive(reason)


def exact(objects, expected, run, owner):
    require(len(objects) == 1 and objects[0].id == expected, "ambiguous_inventory")
    return _owned(objects[0], run, owner)


def point_evidence(client, target):
    if target.point_id is None:
        return None, None
    labels = {"relay-run": target.run_id, "relay-op": target.point_op_id}
    listed = exact(client.point.list(labels=labels), target.point_id, target.run_id, target.point_op_id)
    point = client.point.get(target.point_id)
    exact([point], target.point_id, target.run_id, target.point_op_id)
    require(point.of == listed.of == target.machine_id, "different_point_origin")
    require(
        point.disks == listed.disks
        and len(point.disks) == 1
        and point.disks[0].name == "boot"
        and point.disks[0].disk
        and point.disks[0].disk != target.disk_id,
        "different_point_layout",
    )
    require(
        (point.ready, point.failed, point.doubtful) == (listed.ready, listed.failed, listed.doubtful),
        "point_changed_during_read",
    )
    return point.disks[0].disk, dict(
        ready=point.ready is True,
        failed=bool(point.failed),
        doubtful=bool(point.doubtful),
    )


def sample(client, target):
    run, owner = target.run_id, target.owner_op_id
    labels = {"relay-run": run, "relay-op": owner}
    vm = exact([client.machine.get(target.machine_id)], target.machine_id, run, owner)
    listed = exact(client.machine.list(labels=labels), target.machine_id, run, owner)
    for machine in (vm, listed):
        require(_boot(machine) == target.disk_id, "boot_disk_mismatch")
        require(machine.on == target.worker_id, "placement_changed_or_absent")
        require(
            machine.phase == machine.wanted == "running"
            and not machine.moving
            and not machine.arriving
            and not machine.called_off
            and not machine.waiting,
            "machine_not_settled",
        )
    # Frozen copies can inherit the same labels. Only the writable disk counts.
    disks = client.disk.list(labels=labels, frozen=False)
    disk = exact(disks, target.disk_id, run, owner)
    require(
        disk.frozen is False and disk.ready is True and not (disk.failed or disk.doubtful or disk.lost),
        "boot_disk_unconfirmed",
    )
    nodes = client.cluster.nodes()
    require(
        nodes.leader and sum(c.name == nodes.leader for c in nodes.controls) == 1,
        "leader_unconfirmed",
    )
    found = [m for m in nodes.members if m.name == target.worker_id]
    require(len(found) == 1 and found[0].kind == "worker", "worker_unconfirmed")
    worker = found[0]
    require(
        worker.health in ("alive", "dead")
        and worker.membership in ("serving", "draining", "drained")
        and worker.placement in ("included", "excluded"),
        "unknown_worker_state",
    )
    frozen_disk, point = point_evidence(client, target)
    evidence = dict(
        worker_health=worker.health,
        membership=worker.membership,
        placement=worker.placement,
        worker_held=bool(worker.held),
        machine_phase="running",
        point=point,
    )
    return nodes.leader, frozen_disk, evidence


def observe(target):
    report = dict(
        started_at=datetime.now(UTC).isoformat(),
        mode="native_read_only",
        assessment="inconclusive",
        decision="manual_review",
        worker_loss_proven=False,
        automatic_recovery="blocked",
        safe_to_drain=False,
        next_step="Check the original ledger, exact inventory and control health before repeating this read.",
    )
    try:
        require(virtax.__version__ == VERSION, "unsupported_sdk")
        with deadline(20):
            provider = NativeProvider()
            try:
                if provider.endpoint.startswith(("one-server:", "cluster:")):
                    provider._verify_topology("inspect", {})
                first = sample(provider.client, target)
                second = sample(provider.client, target)
            finally:
                provider.close()
        require(first == second, "observations_changed")
        _, _, evidence = second
        # Proof is deliberately narrow. Even two consistent reports of "dead"
        # prove neither that a host stopped nor that the old generation is fenced.
        report.update(
            assessment="proven_control_report",
            sdk=VERSION,
            matching_reads=2,
            target=vars(target),
            evidence=evidence,
        )
        point = evidence["point"]
        if evidence["worker_health"] == "dead":
            report.update(
                reason="control_reports_dead",
                next_step="Independently confirm the outage and fence old effects before reviewing any restore.",
            )
        elif (
            evidence["membership"] != "serving"
            or evidence["placement"] != "included"
            or evidence["worker_held"]
        ):
            report.update(
                reason="worker_restricted",
                next_step="Check operator placement policy and ongoing worker maintenance.",
            )
        elif point and (not point["ready"] or point["failed"] or point["doubtful"]):
            report.update(
                reason="point_unconfirmed",
                next_step="Review storage health and Point lineage. Do not restore from this observation.",
            )
        else:
            report.update(
                decision="observe_only",
                reason="control_reports_alive",
                next_step="Confirm guest progress and reconcile outstanding effects separately.",
            )
    except Inconclusive as error:
        report["reason"] = str(error)
    except ReviewRequired:
        report["reason"] = "ownership_or_topology_mismatch"
    except virtax.Missing:
        report["reason"] = "resource_not_found"
    except TimeoutError:
        report["reason"] = "deadline_exceeded"
    except Exception:
        # Never include provider text, addresses, credentials or arbitrary labels.
        report["reason"] = "configuration_or_read_failed"
    report["finished_at"] = datetime.now(UTC).isoformat()
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid observation target. Supply only the ledger identifiers shown above.\n")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    for name in (
        "run-id",
        "owner-op-id",
        "machine-id",
        "disk-id",
        "worker-id",
        "point-id",
        "point-op-id",
    ):
        parser.add_argument("--" + name, required=not name.startswith("point-"))
    target = parser.parse_args(argv)
    proof = os.environ.get("VIRTAX_API_KEY")
    if (
        (target.point_id is None) != (target.point_op_id is None)
        or target.owner_op_id == target.point_op_id
        or any(
            not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", value) or (proof and proof in value)
            for value in vars(target).values()
            if value is not None
        )
    ):
        parser.error("Invalid identifiers")
    report = observe(target)
    raw = json.dumps(report, indent=2)
    if proof and proof in raw:
        parser.exit(2, "Refusing unsafe observation output.\n")
    print(raw)
    if report["assessment"] == "inconclusive":
        return 2
    return int(report["decision"] == "manual_review")


if __name__ == "__main__":
    sys.exit(main())
