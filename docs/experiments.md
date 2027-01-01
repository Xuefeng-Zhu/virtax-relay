# Reproduce the run

With Relay running locally, open another terminal in the repository root. Keep the new run
free of concurrent edits while the experiment is in progress.

```sh
python3 scripts/evidence.py --output results/replay.json
```

This creates a fresh run through the same FastAPI endpoints as the browser.
The script connects only to `127.0.0.1` on port 8741, configurable with
`--port`. It checks `GET /api/runs` before writing and supplies the expected
provider to `POST /api/runs`. The default requires `emulator`. The parser tests
execute in Python. The emulator copies state as JSON in PostgreSQL. All
report deliveries go to the local mock service in either mode.

Use a fresh filename for each `--output` trial. Existing files are refused before dispatch. Each new request key is saved before the POST. The client replaces the JSON atomically on acknowledgement, changed operation status, allocation and completion. If the client disappears, the last snapshot can lag PostgreSQL. Inspect the run and use the saved key and payload to resolve an ambiguous submission. Without `--output`, the JSON only reaches stdout when the process finishes. A caught failure returns exit code 1 and retains completed observations. A successful run remains available in the UI
with an intentional manual review for the unresolved delivery.

## What to look for

Each command to `POST /api/runs/{run_id}/operations` has a unique
`Idempotency-Key`. Branch commands also carry the current branch ID and
generation. The script polls `GET /api/runs/{run_id}` until the operation
reaches a terminal state. It never reissues a timed-out POST.

| Step | Evidence expected |
| --- | --- |
| Start and capture | The original parser passes 3 of 8 tests. The first Point records revision 1, its marker and the SHA-256 of `duration.py`. |
| Fork twice | Main and both descendants have distinct machine IDs. Both inherit the captured state. |
| Edit independently | The quick fix passes 6 tests. Capture it at revision 2. The complete fix passes all 8. |
| Lose a mock acknowledgement | The first delivery needs multiple reconciliation attempts. Submitting the same effect key from the other branch returns the same receipt. One unit has been spent. |
| Hibernate and wake | Put the winning branch to sleep and try a blocked report. Revoke reporting during sleep. Wake the same machine, reread the file and memory state, and check that another report is denied under the new policy. |
| Rewind | Restoring the first Point replaces the quick branch machine and increments its generation. The current policy still denies a new report. The receipt and charge remain. |
| Resume the second Point | A separate replacement recovers the quick edit, marker and revision 2 without submitting a new mutation. |
| Allow and inject uncertainty | The mock service cannot confirm the outcome. Relay holds one unit for review. The other branch cannot spend it even though permission is enabled. |
| Select | The download from `GET /api/runs/{run_id}/artifact` hashes to the independently observed complete fix. |

The four isolation checks call `inspect` to read provider state. They check the
untouched sibling after each edit, the winning sibling after the first restore,
and the original parent after resuming the second Point. Every inspection
also checks the branch projection, rehashes the returned source, and recomputes
the pass count from expected and actual values. The JSON stores source and test
observations under `artifacts` keyed by SHA-256.

## Timing and scope

Each step includes UTC timestamps, operation ID, request body and two durations.
`elapsed_ms` covers database creation through terminal status, including queue
and retry delays. `observed_ms` uses the client's monotonic clock from POST to
observed completion, including HTTP, local evidence writes and polling overhead. The start and restore
steps both wait for the workload to respond. A single pair cannot establish a
speedup. Keep raw trials, failed attempts, host configuration and cache
conditions together when repeating this on hardware. The [disk-only restart
control](restart.md) measures a separate local process experiment.

## Native trial

Only after a dedicated host and resource usage have been authorized, complete
the [native setup](native.md) and run against a local `virtax` controller.
This creates up to five machine generations with boot disks and two Points.
Allow capacity for superseded machines as well as the three active branches.

```sh
python3 scripts/evidence.py --native --cleanup --output results/native-trial.json
```

`--cleanup` is optional in both modes. After all checks succeed it verifies
that no other operation has intervened, checks resource ownership against the recorded creation operation IDs and requests
destruction of those machines, then their Points. The run ledger survives.
On failure, inspect the recorded run and operation IDs before removing
anything. A provider operation may still be in progress. This experiment
does not attempt a live move, a source drain, or a host failure.
