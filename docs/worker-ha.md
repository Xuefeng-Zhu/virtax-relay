# Running workers on separate hosts

Run two workers against a dedicated PostgreSQL database. Each worker polls independently. The current owner renews a lease using database time. When that host disappears, the next eligible worker claims the unfinished activity. An old delivery cannot renew, write checkpoints, release the new owner's slot or commit results.

For an API endpoint that survives a controller failure and an automatically elected database writer, see the [three-host deployment](control-ha.md).

## Relay tasks

Use one controller and at least two trusted worker hosts. Install the same Relay revision, Python dependencies, Git, Node.js 24, fixtures and recorded proposals on every host. The orders example also requires the browser dependencies. See the [local prerequisites](../README.md#run-locally). The **Project** and **Requirement** form stays the same.

1. Use a dedicated, initially empty PostgreSQL database for this deployment. Keep the DSNs in the service environment. Set `RELAY_CONTROLLER_DSN` on the controller and `RELAY_WORKER_DSN` on each worker to reach the same writable ledger. The controller initializes the schema. Workers read and update existing records. Keep the database private and use verified TLS for remote database connections.
2. From the repository root, with the Python environment activated and the web app built, run the controller command below. Open [the local UI](http://127.0.0.1:8744/) on that host. The controller uses sample profiles and listens on loopback. Leave `RELAY_DATABASE_URL`, `RELAY_OPERATORS_FILE` and `RELAY_CI_TEST_DIR` unset. The ordinary `./demo --cloud` launcher continues to use a private local database.

```sh
python -m server --cloud --task-controller --port 8744
```

3. Once the controller has started, run this same command from the repository root on **both** worker hosts.

```sh
python -m scripts.relay_worker --slot 1
```

4. Follow the [parser example](workstreams.md#two-reviews), approve the exact plan and click **Run candidates** once. The first eligible worker claims it. A passing result waits for owner selection. There is no failover button.

Workers sharing a slot compete for one placement. A hostname and random process ID distinguish the owners. The controller sets total and per-tenant capacity. To add throughput, run worker processes for additional configured slots. A peer on a different slot may also reclaim a dead worker's placement. Use a service supervisor to restart exited processes. A normal termination request lets the active handler finish.

The controller-only launcher leaves background execution to external workers. These peers handle approved, replayable local task evaluations. Keep native provider jobs, live model workflows and other Fleet jobs on their existing launchers. The profile and simulated compute grants used by this controller are for trusted environments.

### What happens during a fault

- The default task lease lasts 15 seconds. A worker renews before entering the activity and every five seconds while it executes. A peer polls about every 200 milliseconds. PostgreSQL serializes placement during a short transaction. The worker holds no session lock on its slot during the assessment.
- On expiry, a peer checks the current role, grant generation, policy, deadline, pinned version and remaining delivery budget. It reconstructs the local work area, reuses matching completed checks and verifies reservations in order. A local task allows three deliveries in total. A transient database interruption can leave the lease to expire. Report validation remains independent of checkpoint reuse.
- The final check, budget settlement and slot release commit together. In the single-controller setup, the controller can be offline during recovery. Restart it against the same ledger to inspect results or select a file. The three-controller setup routes new requests to a healthy replica.
- Loss of authorization, an exhausted retry limit or an uncertain external action requires review. A lease protects database writes. Use stable operation keys and verified receipts for effects outside the database. A missing heartbeat cannot prove that an external request failed.

Inspect a run using a read-only database connection. Copy its run ID from the task and bind it as the psql variable `run_id`.

```sql
SELECT seq, at, kind, path, detail
FROM dw_events
WHERE run_id = :'run_id'
ORDER BY seq;

SELECT path, status, worker, attempt, due_at
FROM dw_steps
WHERE run_id = :'run_id'
ORDER BY path;
```

Expect two distinct `claimed` entries for a successful takeover. A `reused` entry identifies a previously committed assessment. To test on a disposable deployment, stop the active worker host during evaluation and leave the peer running. Do not edit deadlines, resubmit the task or restart the standby. Confirm that the same run reaches review, select the passing file and verify its draft.

## Independent SDK workers

Install the [Python SDK](durable-workflows.md) and the same versioned activity handlers on every host. Initialize the schema once with `Engine(dsn, queue="reports").migrate()` before starting workers. Provide a trusted Python module such as `reports.py` in the application's import path.

```python
def total(ctx, numbers):
    return sum(numbers)

ACTIVITIES = {"sum.v1": total}
```

Set `DURABLE_DATABASE_URL` in each worker environment. Run this command on both hosts.

```sh
python -m durable.worker --queue reports --handlers reports --lease-seconds 30
```

Submit the following workflow from the application using the same queue. Retry the submission with the same key and inputs to retrieve the original run ID.

```python
from durable import Engine

engine = Engine(dsn, queue="reports")
flow = {"steps": {"total": {"kind": "activity", "name": "sum.v1", "attempts": 2}}}
run = engine.start("studio", "report-42", flow, [3, 4])
```

An activity defaults to one delivery. Enable retries only for replayable operations. Both command-line workers request a writable PostgreSQL session and limit idle transactions to five seconds and lock waits to three seconds. Database failover, durable storage and fencing of old primaries are responsibilities of the database deployment.

## How Virtax fits

Relay persists the logical history, lease, approval, budget and result. A replacement process can reconstruct a local assessment from pinned sources. A machine checkpoint is optional for this path.

For guest memory and disk, use the [optional Durable Activity integration](activity-point.md). It requires a registered Point handler and dedicated native infrastructure. The task worker launched by `scripts.relay_worker` continues to replay local checks.

The earlier [native two-host exercise](byoc-pair.md) used a separate browser-driven supervisor. The [cold-boot comparison](agent-point.md) shows what the filesystem alone loses.
