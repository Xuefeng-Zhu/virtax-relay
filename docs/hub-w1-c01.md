# C01 · Relay compatibility baseline

The reference commit is `38bd93e5e093e8f52340e64aabb2e54b004593c8`. This gate exercises the local cloud
controller before a change to storage, routing or permissions. It needs Python 3.13 with the project
dependencies and SQLite, the bundled PostgreSQL installed under `web/node_modules`, Git and Node 24.
It never takes a database URL, starts a public listener, calls GitHub, dispatches a model or uses Virtax.

## Run and compare

From the repository root, use the same Python and Node versions on both revisions.

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
"$PYTHON" -m scripts.hub_w1_c01
```

The first line of output names a fresh `output/hub-w1-c01-*` directory. Keep its `pytest.xml` for the next
comparison. Supply a prior full run to another full run, or compare two runs using `--quick` for just the
two replays. Replace the sample directory with the one printed by the first command.

```sh
"$PYTHON" -m scripts.hub_w1_c01 --compare output/hub-w1-c01-EXAMPLE/pytest.xml
"$PYTHON" -m scripts.hub_w1_c01 --quick
```

`summary.json` includes HEAD, tracked diff statistics, changed and untracked paths before and after the
run, per-case status changes, non-passing tests, and a snapshot from each database. `pytest.xml` keeps
the PostgreSQL versions, outcomes and diagnostics. `pytest.log` preserves the console report. A missing
prior test, skip, error, failure, changed prior snapshot or mismatch with the checked-in
[reference](../tests/fixtures/hub_w1_c01/reference.json) fails the gate. A newly added passing test
appears in the comparison. Review intentional compatibility changes explicitly before changing the
reference. The runner never updates it.

The initial focused suite at the reference commit had **172 passed, 0 failed, 0 errors and 0 skipped**
with a clean worktree, Python 3.13.5 and Node 24.14.1. The default Homebrew Python on this machine had
four collection errors from a missing SQLite library. The sandbox also denied PostgreSQL shared memory,
producing 3 failures, 93 errors and 76 passes. The successful rerun used the existing `.venv-sqlite`
environment with permission to create local PostgreSQL shared memory. These counts cover the explicit
[legacy test list](../scripts/hub_w1_c01.py) only. C01 adds two independent replays.

## Evidence under test

The [replay](../tests/test_hub_w1_c01.py) uses two fresh PostgreSQL data directories with private Unix
sockets. For each, the ordinary application startup runs twice against the same data. The first starts
empty. The second starts from a [reconstructed older schema](../tests/fixtures/hub_w1_c01/legacy.sql)
with a closed Fleet Run, its completed operation, a revoked Cedar operator and a selected v2 Task from
the [archived review](../examples/workstream/draft.zip). That fixture represents selected historical
table shapes. It does not cover every past schema or contain production data.

| Contract | Baseline and assertion |
| --- | --- |
| Ledger | There is no global schema number. Pin the source revision, cloud mode, representative PostgreSQL column types, `relay.workstreams.v1`, workflow version 1 and blueprint version 1. Startup adds missing fields and preserves the closed Run, attempts, historical review and revocation. An archived `wr_` reference grants no execution rights. |
| Identity | The local `X-Relay-Profile` selects a test account. Atlas Operator creates and runs the Task, Owner approves and selects the passing patch, Viewer reads the selected draft. Another workspace gets 404. Missing identity returns 401, denied approval 403 and stale digest or premature export 409. |
| Task | Replay `POST /api/workstreams`, `/{id}/approve`, `/{id}/run`, `/{id}/select` and `GET /api/workstreams/{id}/draft?version=1`. Reusing the creation key returns the same Task. Bind version, digest and exact winning SHA. The generated `wr_` Run is visible through the Task. A direct Fleet job lookup returns 404. |
| Run | A separate recorded fee example enters through `POST /api/jobs`. Check `GET /api/jobs/{id}` and `GET /api/runs/{id}`, the emulator operation sequence, no Viewer actions and foreign access denial. |
| Draft | Verify all five archive members and the proof, replay three patches against the pinned sources and perform 20 further probes. A1 and B1 each pass 48 of 56 checks. B2 passes all 56. The selected ZIP remains byte-identical after controller restart. `draft_ready` means local export only. |

New Task and Run IDs, process IDs and timestamps vary across independent executions. The gate checks
identity relationships within each run, then compares stable output fields. A fresh database and the
older database must match the same reference. The two old browser links `#/tasks/{ws_id}?v=2` and
`#/projects/workstreams/{ws_id}` remain compatibility entry points. The browser starts at
`/?profile=atlas-owner#/fleet` in the simulator. Browser navigation is covered separately in U00.

## Proposed Hub API examples

These examples define the handoff for future endpoints. They do not introduce an HTTP handler or
alter the old `{"detail":"..."}` errors. Resolve workspace membership and the project on the server.
Treat IDs as opaque strings. Keep historical `ws_`, `wr_` and `run_` identifiers unchanged. Generate
new object IDs with an object prefix and 32 lowercase hexadecimal digits. A display number such as
`#142` is scoped to a project. The sample workspace retains its legacy tenant key.

```json
{
  "workspace_id": "atlas",
  "project_id": "prj_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "task_id": "ws_4dae9414817e428a8c61f9bed060855a",
  "run_id": "wr_4a27ffe5734b4cf0a6d9ca30b48d2cd4",
  "version": 2,
  "digest": "58a2775cec79418b10528ca5dc8cfbb8e8c796a3ab5edeef9b4984c0c569e6d3",
  "state": "selected",
  "delivery": "draft_ready"
}
```

Use separate fields for Task state, Run status and delivery. The current sample progresses through
`review → approved → queued → tested → selected`. A successful workflow can still have only a local
draft. New delivery states such as `pr_open` and `merged` require their own GitHub evidence. Approval
must identify the specific candidate. A stale version yields HTTP 409 and no mutation.

```json
{"error":{"code":"stale_version","message":"This version changed. Open the current review."}}
```

Other examples are HTTP 401 `unauthenticated`, 403 `forbidden`, 404 `not_found` for unavailable or
foreign objects, and 422 `invalid_input`. Clients branch on the code and display the message. The
original request key remains bound to its actor, scope, operation and payload across retries.
