"""Optional, one-recovery activity wrapper. No cloud SDK or credentials in the engine."""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable

from .graph import check_value


@dataclass(frozen=True)
class PointActivity:
    """Bind trusted machine operations to a versioned activity name.

    prepare(ctx) allocates and verifies the source and its shared Point.
    restore(ctx, point) fences the source, restores on the designated peer
    and verifies the running guest. The continuation receives the original
    input, committed Point and current guest (the source on delivery one).
    """

    prepare: Callable
    restore: Callable
    resume: Callable

    def __call__(self, ctx, inputs):
        lease = ctx.lease
        if ctx.attempt not in (1, 2):
            raise ValueError("unexpected Point delivery")

        def capture():
            if ctx.attempt != 1:
                # An incomplete capture can already have allocated resources.
                raise ValueError("no committed Point for recovery")
            return self._validated(ctx, self.prepare(ctx))

        point = ctx.engine._checkpoint(
            lease, "@virtax-point", {"activity": lease.name, "input": inputs}, capture
        )
        self._validated(ctx, point)
        guest = point
        if ctx.attempt == 2:

            def recover():
                target = self.restore(ctx, deepcopy(point))
                check_value(target)
                if not isinstance(target, dict) or any(
                    not isinstance(target.get(field), str)
                    or not target[field]
                    or target[field] == point[field]
                    for field in ("worker_id", "machine_id", "disk_id")
                ):
                    raise ValueError("restore must be on a different host and disk")
                if (
                    target.get("branch_id") != point["branch_id"]
                    or type(target.get("generation")) is not int
                    or target["generation"] != point["generation"] + 1
                ):
                    raise ValueError("restore changed Point lineage")
                if json.dumps(target.get("state"), sort_keys=True) != json.dumps(
                    point["state"], sort_keys=True
                ):
                    raise ValueError("restored memory or disk state changed")
                return target

            guest = ctx.engine._checkpoint(lease, "@virtax-restore", point, recover)
        ctx.heartbeat()
        return self.resume(ctx, inputs, point, guest)

    @staticmethod
    def _validated(ctx, point):
        lease = ctx.lease
        check_value(point)
        if (
            not isinstance(point, dict)
            or point.get("ready") is not True
            or point.get("workflow_id") != lease.run_id
            or point.get("path") != lease.path
            or point.get("tenant") != lease.tenant
            or not all(
                isinstance(point.get(field), str) and point[field]
                for field in ("branch_id", "point_id", "machine_id", "disk_id", "worker_id")
            )
            or type(point.get("generation")) is not int
            or point["generation"] < 1
            or not isinstance(point.get("state"), dict)
            or not all(
                isinstance(point["state"].get(k), str) and point["state"][k]
                for k in ("marker", "sha256")
            )
        ):
            raise ValueError("unverified or misbound Point")
        return point
