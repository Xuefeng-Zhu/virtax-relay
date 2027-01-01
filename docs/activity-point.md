# Recover a Durable Activity from a Virtax Point

Use a Point when a replacement worker needs a running guest's memory and boot disk. For steps that can recompute from inputs, keep the ordinary [JSON checkpoints](durable-workflows.md#handle-retries-and-uncertain-results). The task creation form and local Relay workers need no Virtax settings.

## Opt in on both sides

Run `engine.migrate()` against the writable PostgreSQL ledger before deploying workers. Use a new queue served only by upgraded workers. An older worker matching by name alone cannot enforce the new dispatch rule.

```python
from durable import Engine, PointActivity

engine = Engine(dsn, queue="guest-edits.v1", lease_seconds=15)
engine.migrate()
definition = {
    "steps": {
        "compute": {
            "kind": "activity",
            "name": "duration.virtax.v1",
            "checkpoint": "virtax-point",
        }
    },
    "output": {"$ref": "steps.compute"},
}
workflow_id = engine.start("atlas", "edit-42", definition)
```

Register the same activity name on eligible workers. Use trusted Python functions for the installation. The SDK has no Virtax dependency.

```python
handlers = {"duration.virtax.v1": PointActivity(prepare, restore, resume)}
engine.serve(worker_id, handlers, stop_event)
```

- `prepare(ctx)` creates the original guest and returns a JSON receipt after checking shared storage, ownership and Point readiness. Bind it to `ctx.lease.tenant`, `ctx.lease.run_id` as `workflow_id`, and `ctx.lease.path`. Include `ready=True`, `point_id`, `branch_id`, positive integer `generation`, `worker_id`, `machine_id`, `disk_id` and `state` with the guest's memory `marker` and file `sha256`. Application-specific evidence can travel with the receipt.
- `restore(ctx, point)` must confirm loss of the source, fence the previous generation and restore that exact Point on an eligible peer. Return the same branch, the next generation, a different worker, VM and disk, and the independently observed guest state. The wrapper compares the full JSON state before invoking the continuation.
- `resume(ctx, inputs, point, guest)` continues on the original guest on delivery one and the verified replacement on delivery two. Make all post-Point changes safe to repeat or protect them with durable operation keys and receipts. The Python handler starts again on takeover. The captured guest process resumes from the Point.

A plain function and a `PointActivity` cannot claim each other's steps, even with matching names. A Point step defaults to exactly two allowed deliveries. If specified, `attempts` must equal 2. Ordinary retry backoff applies to lease expiry. A provider exception, incomplete capture, failed verification or exhausted lease budget leaves the workflow `held` for investigation. Never cold-start over an uncertain result.

Inspect `engine.describe(tenant, workflow_id)["steps"]` for the committed receipt at `compute/@virtax-point` and the verified replacement at `compute/@virtax-restore`. The prefix `@virtax-` is reserved. The engine stores these small receipts in PostgreSQL. Virtax retains the actual Point on shared storage.

## Relay's two-host implementation

[ActivityPoint](../server/activity_point.py) supplies a concrete `handler()` for one dedicated `duration` workload. It uses the existing Relay command ledger, the [pinned pair adapter](../server/pair_pool.py) and the native SDK. It starts on worker-1, applies the quick edit, captures revision 2 and continues with the robust edit. After loss, it waits up to 125 seconds for Virtax to report worker-1 dead and worker-0 alive. It rechecks lineage, issues one restore intent using a copy of the Point's boot disk, and validates the resident before making the next edit. Policy denies external publication and the effect budget is zero.

Use a dedicated empty native installation, isolated database and a trusted application on the control host. The bundled adapter expects exactly these two placements and one native run. Call `cleanup(point)` explicitly with the committed receipt after the activity ends and both hosts are healthy. Inspect the remaining machine, Point and disk counts. A held run may still have unresolved native commands that require operator reconciliation.

The adapter protects writes through the lease and the branch generation. A lost heartbeat alone cannot establish a host failure. A network partition may still leave a guest alive. Keep effects fenced at their destination. Recovery assumes that the Virtax control, the shared pool and PostgreSQL survive. This pair covers one worker loss. To tolerate loss of a control host, use the [three-host deployment](control-ha.md). External connections still need their own recovery protocol.

## Two-host result

On December 31, 2026 (Pacific time), a drill with Virtax 0.1.25 and two EC2 c7i.xlarge instances forced worker-1's host off after it committed revision 2. The standby on worker-0 claimed the same workflow after lease expiry. It waited for confirmed host loss, recovered the original resident marker and file digest on a different VM and boot disk, and continued from 6/8 to 8/8 passing checks. The old lease could neither renew nor submit a result.

The external observer verified completion with the source still stopped 31.94 seconds after requesting the stop. This single observation includes detection, recovery and independent EC2 and SDK checks. The source was restarted for cleanup only. The control, PostgreSQL and shared storage stayed online throughout. The earlier [browser trial](byoc-pair.md) measured a separate workflow.

## Reproduce the fault

For an offline test, run the following commands from the repository root with local dependencies installed. The first test kills the real primary Python worker and leaves PostgreSQL running. The tests substitute the Virtax provider. The second command measures a real disk-only restart.

```sh
python -m pytest -q tests/test_point_failover.py tests/test_activity_point.py tests/test_durable_points.py
python -m scripts.restart --samples 3
```

For a native drill use the [dedicated shared-storage prerequisites](byoc-pair.md#reproduction-on-an-authorized-disposable-cluster). Use only disposable hosts with a teardown deadline. The [drill](../scripts/point_failover.py) does not provision infrastructure or send power commands.

1. On A (worker-0), run `python -m scripts.point_failover --confirm-installation "$RELAY_CLUSTER_ID"` with the local control environment. A hosts the private PostgreSQL socket, control client, shared pool and standby. Start from a fresh `.local/point-failover` path. Monitor its atomic `report.json` file.
2. At `ready`, privately forward A's `.local/point-failover/db.sock` to B's `/tmp/relaypg/.s.PGSQL.5432` with a private Unix socket tunnel. Use a new mode-0700 directory on B. The dedicated temporary database trusts local socket clients. Restrict this tunnel to the two trusted workers. B needs the durable package, psycopg and the drill script. Keep SDK credentials on A.
3. On B (worker-1), run `python -m scripts.point_failover --source`. It owns and renews the first lease. A performs native preparation under that lease. B commits the receipt, signals it reached the continuation and waits for interruption. The standby polls before `armed`.
4. Verify the source process, placement, shared Point, original VM and disk against the installation. Only then hard-stop B. Leave B off. Send no restore command and do not change the database. At `complete`, require a second claim on A, a reused receipt, identical marker, progress and file hash at revision 2, a distinct VM and disk, and revision 3 passing 8/8 checks. Verify B remains stopped independently.
5. Restart the same B solely for cleanup. At `released`, verify the empty inventory independently, remove the tunnel and tear down the dedicated infrastructure. If a stage fails, preserve the ledger for investigation before removing the disposable environment. Never reuse the trial path for another installation.
