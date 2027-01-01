# Relay HTTP contract

For `./demo --fleet`, use the [job API](fleet.md#operator-api). It replaces both generic mutation routes with manifest admission and operator actions. The remaining contract below describes the single-run console.

The default base URL is `http://127.0.0.1:8741`. [Interactive schemas](http://127.0.0.1:8741/docs) are available while the app is running. Send JSON and an `Idempotency-Key` of 8–128 letters, digits or `._:-` on every POST. Generate a new key for a new intent. After an ambiguous HTTP response, reuse the same key and JSON. The default UI saves the key and payload before dispatch in tab session storage. Scoped mode keeps retries in memory only. **Retry** resubmits that exact intent. **Dismiss retry** forgets the browser record without cancelling server work. A new action gets a fresh key even if its parameters match. Check Activity before repeating an expensive action.

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/runs` | Current provider and summaries of its runs |
| POST | `/api/runs` | A start operation. Supply `{"provider":"emulator"}` or explicitly match a native controller with `{"provider":"virtax"}`. |
| GET | `/api/runs/{id}` | Consistent snapshot of branches, checkpoint history, operations, budget, policy versions, reservations, receipts, resources and selection |
| POST | `/api/runs/{id}/operations` | One requested operation |
| GET | `/api/runs/{id}/artifact` | Verified `duration.py` or `fee.py` as an attachment, or 404 until selected |

For [scoped synthetic operators](agent.md), pass a bearer token and add `"task":"fee"` to the start body. Fee mutations accept `expression` in place of `strategy`. A valid expression is 1–160 ASCII characters using integer arithmetic over `minutes`, limited min/max calls and conditional expressions. Unsupported syntax, unknown operations and extra fields fail validation. The controller never runs a shell command supplied by a caller. The list response includes the caller's role and tenant in scoped mode. `GET /api/controller` returns the serving PID, PostgreSQL start time, provider and single-server flag.

A 202 response includes the operation ID and run ID. Poll the run and match by operation ID. The active statuses are `queued`, `running` and `pending`. Terminal statuses are `succeeded`, `denied`, `review` and `failed`. Inspect `error` and the result before continuing. HTTP 422 indicates invalid input. A stale generation is a recorded denial. HTTP 409 indicates a provider, run or request-key conflict.

Native operations can include an `allocation` object before completion. Review its disk, machine and Point IDs together with the resource ledger. A resource marked `removing` is unavailable while deletion is unresolved. Successful cleanup sets `destroyed` and clears `removing`.

All operations below take `kind`. Include the current `branch_id` and integer `generation` except for policy and destroy. A receipt lookup uses the original publication’s branch and generation, even after a rewind.

| Kind | Additional fields | Behavior |
| --- | --- | --- |
| checkpoint | None | Verify state, capture one Point, wait for readiness |
| fork | `checkpoint_id`, unique `name` | Specify the Point's source branch. Create an independent generation 1 branch. |
| mutate | `strategy` | Run `quick`, `robust` or `baseline` and record all test observations |
| restore | `checkpoint_id` | Replace the target branch using a Point from this run |
| hibernate | None | Verify the running guest, then observe the same machine hibernated without a worker. |
| wake | None | Verify the same machine and workload after placement. Return current run authority and unchanged branch generation in the run projection. |
| inspect | None | Read the provider again and check continuity |
| effect | `effect_key`, optional `simulate` | Mock build report. Scenarios are `normal`, `lost_ack` or `unknown`. |
| approve | `base_revision`, `artifact_sha256`, `policy_version` | CI lab operator only. Review the selected tested revision. Supersedes previous approval. |
| publish | Same as approve plus `approval_id`, optional `simulate` | Same binding and current permission required. One logical publication per run. Modes are `normal`, `lost_ack`, `unknown`. |
| reconcile_ci | `publication_id` | CI lab operator only. Read the original reviewed publication by effect ID. A matching receipt settles the original reservation. Any uncertain result stays held. |
| worker_loss | None | Emulator operator only. Fence the exact branch generation and schedule verified recovery. Return the gap, lost edits and placement, or require review. |
| policy | `allowed` boolean | Append a new run-wide version synchronously |
| select | None | Recheck all tests and pin a single source artifact |
| move | `worker_id` | Change placement, inspect the guest and return `safe_to_drain: false`. A dedicated one-server run has `single_server: true` and rejects moves with HTTP 409 before enqueueing. |
| destroy | `resource_id` | Explicit cleanup of an exact tracked machine with its boot disk, or an exact Point |

Each branch has a `phase` of `running`, `hibernated` or `uncertain`. Only a running branch accepts patches, inspection, moves, selection, reporting or new checkpoint capture. A hibernated branch can wake. Both hibernated and uncertain branches can still be replaced by a restore or serve as the source of a fork from an existing Point. A destroyed resource remains unavailable regardless of its last phase. A missing placement has a null `worker_id`.

Hibernate and wake results record `machine_id`, `phase`, `worker_id`, `branch_id`, `policy_version`, `allowed`, `budget` and `receipt_count`. Wake includes the verified guest state. The UI uses the latest restore attempt for each branch. An unsuccessful attempt supersedes any previous green status while the earlier evidence stays in Activity.

The [executable API example](../scripts/evidence.py) supplies complete request bodies. Test a fresh emulator from a second terminal with the following command.

```sh
curl -fsS http://127.0.0.1:8741/api/runs \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: example-start-0001' \
  -d '{"provider":"emulator"}'
```

Use a trusted, single-user machine. This loopback API has no user authentication. Never expose it on a public interface or forward it to a shared network.


The [CI lab](ci.md) returns `ci.base_revision` on the run projection. This is the observed HEAD of a disposable per-run repository. It is read after the PostgreSQL snapshot and may already be stale. A missing or malformed observation returns null and blocks UI approval. The receiver compares HEAD again inside its commit transaction. Both hashes must be 64 lowercase hexadecimal characters, `policy_version` must equal the latest grant and `approval_id` is the successful approval operation ID. Use distinct HTTP request keys for approval and publication. A successful lookup can reconcile a prior acceptance after reporting is revoked. Use the original publish operation ID, branch ID and generation with a fresh command key. The lookup cannot dispatch, refund or override the receiver. A stale HEAD refusal on the original send releases its reservation and requires fresh approval. A new send always requires current authority. Publication and the default mock reports consume the same budget. The private receiver has no public API.
