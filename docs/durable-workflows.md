# Durable workflows in Python

Use the [durable package](../durable/) to run a JSON workflow against PostgreSQL. The engine persists the definition, inputs, step results, leases, messages and events. Workers run functions you register in Python.

For a standalone installation, use Python 3.12 or newer. Run this command from the repository root in your application's virtual environment.

```sh
python -m pip install ./durable
```

The package includes [schema.sql](../durable/schema.sql) and depends on psycopg 3. With your own PostgreSQL database you can [start a workflow](#start-a-workflow) without installing the web app, Fleet, Node.js or Virtax.

## Run the release example

From the repository root, with the [local dependencies](../README.md#run-locally) installed and the Python environment active, run

```sh
unset DURABLE_EXAMPLE_DSN
python -m scripts.durable_example
```

The [example](../scripts/durable_example.py) starts PostgreSQL in a temporary directory using the embedded binaries installed by `npm ci` in `web/`. Use a non-root macOS or Linux account. The example shuts down its private database and removes the directory on normal exit.

To retain the records, explicitly set `DURABLE_EXAMPLE_DSN` to a **dedicated test database** before running the module. This mode skips the embedded server. It creates the `dw_*` tables and writes one run to a unique queue on each invocation. The script prints the queue and run ID. It never reads `RELAY_DATABASE_URL`.

1. The packaging worker sorts a manifest, saves a checkpoint and simulates an interruption. A retry reuses the sorted list. A second worker independently counts passing suites inside a child workflow.
2. Both branches join at a short timer. The QA message sent at startup stays in the inbox until the signal step consumes it.
3. Matching versions and passing suites open an approval at `decision/then/review`. The script supplies a sample owner decision. The other branch would return a request for changes.
4. The archive handler simulates a lost reply. The workflow pauses. The example checks a fixed local receipt against the operation key and bundle, reconciles the result and verifies that the archive ran once. No real archive or external request is made.

Expected final lines

```text
Checkpoint reused. Simulated receipt reconciled after one archive attempt.
Succeeded {'files': ['app', 'readme'], 'version': 'v7'}
```

## Start a workflow

This small example uses an explicit DSN and a new queue. Run it from the same directory, with `DURABLE_EXAMPLE_DSN` set to a dedicated database.

```python
import os
from uuid import uuid4
from durable import Engine

engine = Engine(os.environ["DURABLE_EXAMPLE_DSN"], queue="reports-" + uuid4().hex)
engine.migrate()
definition = {
    "steps": {
        "total": {"kind": "activity", "name": "sum.v1", "attempts": 2},
        "review": {"kind": "approval", "name": "owner", "after": ["total"]},
    },
    "output": {"$ref": "steps.total"},
}
run = engine.start("studio", "report-42", definition, [3, 4])
engine.tick("worker-1", {"sum.v1": lambda ctx, numbers: sum(numbers)})
print(engine.describe("studio", run)["steps"]["total"]["output"])  # 7
engine.approve("studio", run, "review", "decision-42", "sample-owner", True)
print(engine.describe("studio", run)["status"])  # succeeded
```

Use a stable queue name in an application. Retrying `start` with the same queue, tenant, request key, definition and inputs returns the original run ID. Changed data under that key raises `durable.Conflict`. Pin handler versions in activity names, since the stored graph references code by name. Keep the old handlers available while existing runs drain.

## Define the graph

Each scope contains a `steps` object and an optional `output` expression. By default the output maps every step ID to its result. Independent steps can execute concurrently. Use `"after": ["a", "b"]` to wait for both committed results. A node inherits its scope's input unless you supply `input`.

| Kind | Fields and behavior |
| --- | --- |
| `activity` | `name` selects a registered handler. Optional `attempts` includes the first delivery. `backoff` sets the initial retry delay in seconds. Set `"checkpoint": "virtax-point"` for a [Point-capable handler](activity-point.md). |
| `if` | `condition` must resolve to a boolean. Exactly one of the `then` and `else` scopes runs. |
| `repeat` | Runs `body` sequentially `times` times. Each iteration receives `{"index": 0, "value": ...}` with a zero-based index and the previous result. The initial value is the node input. Zero iterations return it unchanged. |
| `child` | `workflow` embeds a named scope in the same run. Its own output becomes the parent node's result. |
| `sleep` | `seconds` sets a database deadline. The result is JSON null. |
| `signal` | `name` consumes one matching inbox payload in arrival order. |
| `approval` | `name` labels the decision. Approve by full step path. Rejection fails the run. |

Use `{"$ref": "input.version"}` for input data and `{"$ref": "steps.build.files.0"}` for the first file from a dependency. A step can read direct or transitive dependencies in its scope. Pass values explicitly into children. Use `{"$eq": [{"$ref": "steps.qa"}, true]}` for a JSON equality check. The planner treats referenced input as data. It never executes expressions supplied in that data.

The [validator](../durable/graph.py) checks both arms, cycles and reference visibility before admission. Limits include 256 KiB per definition, 1 MiB per JSON value, eight nested scopes, 512 expanded steps, 100 iterations per repeat, 100 attempts per activity and 192 characters per step path. Keep large files outside the database and pass stable identifiers.

## Operate workers and waits

For a command-line worker on each host, follow the [multi-host guide](worker-ha.md#independent-sdk-workers). Each process uses a separate identity. The worker loop skips locked runs so another host can process unrelated work. A worker rechecks the lease before entering the handler, even if its first claim succeeded.

Run `engine.serve(worker_id, handlers, stop_event)` on each worker with the same database and queue. A handler receives `(ctx, input)` and returns JSON. Each loop processes one activity at a time. Add worker loops for concurrency. Use `tick(worker_id, handlers)` for a single pass. An idle tick can mean the workflow is waiting for a message, future deadline or different handler.

- A claim gets a new lease token. The default lease is 30 seconds. The managed worker renews it in the background. For a custom worker, use `claim`, `maintain` or `heartbeat`, and `complete` or `fail`. An expired worker loses authority to record the result. A worker must poll to process overdue timers and expired leases.
- `engine.signal(tenant, run, name, key, payload)` can buffer a message before the wait. `engine.approve(tenant, run, path, key, actor, approved)` requires an existing pending approval. A decision can target a path such as `tests/scan/0/review`. Reuse the same message key on redelivery. Conflicting payloads under a used key are rejected.
- `engine.describe(tenant, run)` returns status, output and steps keyed by path. Use `engine.history(tenant, run, after=last_seq)` for events since a cursor. A waiting run remains `running` while the individual wait step shows `waiting`. On restart, reconnect to the same database and queue and continue polling.

## Handle retries and uncertain results

Ordinary activities default to one attempt. Opt into retries only when replay is safe. Ordinary failures and expired leases with attempts remaining use exponential backoff starting at one second by default, capped at one day. An exhausted ordinary failure fails the run. An exhausted lease expiry leaves an uncertain result `held`.

Use `ctx.checkpoint("sorted", files, lambda: sorted(files))` for deterministic substeps. A committed result with the same checkpoint name and inputs is reused on the next attempt. Changing the inputs raises a conflict. A crash before committing that result can execute the function again.

For an opt-in [Virtax Point](activity-point.md), register `durable.PointActivity` on a separate queue. The engine allows one original delivery and one recovery after lease expiry. Missing receipts, unexpected placement and provider errors hold the run. The application verifies guest state and owns resource cleanup. Ordinary `claim()` calls skip these activities.

For external effects, send the stable `ctx.key` to a destination that deduplicates requests. A lease fences database writes only. If the outcome is uncertain, raise `durable.UnknownOutcome` to hold the run even with attempts remaining. The application must independently verify the destination, operation key, original request and receipt before calling `engine.reconcile(tenant, run, path, key, actor, output)`. Leave unresolved effects held. A checkpoint cannot guarantee exactly-once delivery to another system.

`engine.stop(tenant, run, reason)` terminates the workflow. A receipt for an outstanding effect can still be recorded without starting downstream work. With `held=True`, the application places an administrative hold that blocks receipt reconciliation as well. Either operation fences workers but cannot cancel requests already sent to another service.

**Trust boundary.** The SDK accepts trusted callers. Authenticate users and authorize tenant access, decisions and receipt verification in your application. Store only data that your database and worker operators may read. The internal `relay.workstreams.v1` queue belongs to Relay. Use a separate queue for SDK workflows and keep Relay tasks on their existing authenticated application paths.

## How Relay uses the engine

The [Relay adapter](../server/task_workflow.py) binds the approved task version, digest and Fleet run ID to a workflow. Creating a task still requires only a project and a requirement. **Run candidates** commits admission to Fleet and the workflow in the same PostgreSQL transaction. Fleet chooses the slot and checks the current grant. The engine issues a 15-second lease and renews it every five seconds while the worker is active.

- **Local evaluations.** The parser and order examples checkpoint individual assessments under `evaluate`. If the worker disappears, Fleet polls for an expired lease, checks the current plan, permission, compute generation, policy and deadline, then allows up to three deliveries in total. The worker reconstructs local processes from pinned sources, reuses matching committed results and verifies prior budget reservations in order. Independent report verification still runs. No VM memory is restored.
- **Manual review.** A changed grant, an exhausted lease budget or an evaluation error holds the task. Live agent workflows have one delivery. An interruption after a possible external action requires investigation. Relay keeps the reservations and never automatically repeats the external action. Existing queued tasks can enter the engine on their first claim. An old running task without a durable lease goes to review.
- **Selection.** With a passing candidate, Fleet releases compute while the workflow waits at `review/then/select`. An owner selects a specific branch and file hash. The decision and selection commit together. Revising the task closes the previous pending decision. A run without a passing candidate ends with a blocked task. Selection permits local draft export only.

Use persistent PostgreSQL storage and keep a worker polling to make progress after restarts. The [multi-host setup](worker-ha.md) separates the coordinator and workers. Worker failover assumes a reachable writable database. API and PostgreSQL failover require separate infrastructure.
