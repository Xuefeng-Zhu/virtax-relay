# Q02 · Performance and isolation evidence

## Protect the running writer

The [worker sampler](../scripts/hub_capture_health.py) combines Virtax resource observations
with a trusted, independent feed of first attempts and storage-engine segment availability.
Construct the worker with the same database, project owner, registered production placement
and platform used by the capture driver.

```python
from scripts.hub_capture_health import SnapshotHealth
from server.hub.orchestrator import Controller

reader = SnapshotHealth(
    database, actor_id, platform, read_window,
    reserve_bytes=reserve, capture_bound_bytes=bound,
)
controller = Controller(
    database, actor_id, project_id, drivers,
    worker_id=worker_id, telemetry=telemetry, health_reader=reader,
)
```

Call `tick()` regularly. The first tick starts an asynchronous read. A subsequent tick
consumes the result. Only one read runs at a time and starts at most once per second.
Use timeouts on the SDK and observer. The pressure worker holds no database transaction
during those calls. A blocked reader cannot delay the next recovery tick. Call
`controller.close()` to drain worker threads.

The operator supplies `read_window(project_id)`. Return a single consistent observation
with the following fields. See the [integration tests](../tests/test_hub_capture_health.py).

| Field | Source |
| --- | --- |
| `scope` | Recorded `project_id`, `environment_id`, `generation`, `revision_id`, `worker`, `host` and `vm`. Capture this at observation time. |
| `observed_at` | UTC Unix seconds when the measurements were taken. A cached window must keep its original timestamp. |
| `segment_available` | Independent storage engine confirmation for the writer. Only literal true qualifies. Free bytes alone cannot establish writable log capacity. |
| `duration_ms`, `timeout_ms`, `planned_first` | Shared positive integers for the reference and live request windows. |
| `baseline`, `current` | Raw arrays in the request format below, each with its own zero-based relative clock. Preserve missing replies as null and retries under their original IDs. |

The single-volume adapter checks the production VM, three disks, worker placement and
ownership against the ledger. It uses the smaller of the pool and worker headroom.
Set the byte reserve and conservative per-capture upper bound from the target system.
Keep the allocation-time reservation in place. A change to the grant, feature epoch,
writer or deployment during the read invalidates the measurement. Capture pauses
if headroom is missing, the observer cannot confirm a writable segment, the sample
is older than ten seconds or the per-route arrival mix changes. The latency and
timeout checks take precedence over a mix mismatch.

The worker checks admission on dispatch and again just before issuing the SDK capture.
An expired scheduled slot remains a gap. An incident attempt refused before dispatch
can be scheduled again after recovery. A lost provider reply requires reconciliation.
The checks leave an already issued capture eligible for receipt verification.

## Separate HTTP and tunnel timing

For a dedicated, authorized EFI trial only, `--peer-http` on
[`scripts.hub_virtax_rolling`](../scripts/hub_virtax_rolling.py) adds a direct HTTP
observer inside the existing isolated peer. It uses the bound private source and
`GET /orders`. Each channel sends the configured rate, doubling the total request
rate. The trial uses a separate diagnostic directory and is excluded from Q02.

Compare the tunnel `http.jsonl` and direct `peer-http.jsonl` by request ID and scheduled
time. The direct path records connect, send, time to first byte and receive intervals
in microseconds. `peer-summary.json` includes stage-specific counts and P99, timeout
and error counts, clock round trips, estimated first-send skew and the change in clock
offset. Degraded runs prefix these files with the mode. Review missing rows and
clock uncertainty before comparing events. The extra load, observer scheduling and
shared hardware can affect both paths. These timings alone cannot identify guest
pause duration or establish a physical cause.

## Retained incident diagnostics

On January 1 the resumed Docker writer still showed 1105 incompatible and 1106 queued.
Two comparisons ran with `--retained-incident`. Each comparison used a 60-second baseline
and a 60-second rolling period at five GETs per second per channel. The paired comparison
also used `--peer-http`. P99 below uses nearest rank on the raw per-request timings.

| Channel | Baseline P99 | Rolling P99 | First attempts across both periods |
| --- | ---: | ---: | ---: |
| Single tunnel | 25.137 ms | 25.231 ms | 600 |
| Paired tunnel | 29.119 ms | 25.581 ms | 600 |
| Paired direct HTTP | 18.719 ms | 18.442 ms | 600 |

All 1,800 replies matched the dataset with zero timeouts. All **12 scheduled captures
were skipped**. Each recorded 13,086,228,480 bytes used against the worker limit of
12,500,000,000 for this sampler. Both original Points and all six frozen disks stayed in
place. These observations validate pressure reporting and give no estimate of capture
overhead. The earlier degraded miss still stands. The paired comparison doubles the load
and is excluded from Q02. The single-channel run also lacks healthy-load evidence.

The retained mode locks both original journals and records a new run separately. It
retires only a confirmed, disjoint Point allocated by that run. Review any missing
provider receipt before retrying. The initial `--incident-only` procedure retains a new
cut and must not be repeated against the two existing Points.

## Evaluate a complete trial

[The offline evaluator](../scripts/hub_performance.py) reads a trial and a separate placement and
power-loss receipt. It uses the Python standard library and never contacts a provider, service
or payment endpoint. Run it on evidence already collected from an authorized lab.

```sh
evidence=$(mktemp -d "$PWD/output/hub-q02-XXXXXX")
python3 scripts/hub_performance.py trial.json --receipts receipts.json \
  --revision "$CANDIDATE_REVISION" --min-first 10000 --min-seconds 3600 --repeats 2 \
  > "$evidence/result.json"
```

Use the full 40-character candidate Git revision. Record any local differences, the agreed
sampling plan, host inventory, collector versions, audit streams and the original input files.
The options shown are configurable analysis defaults. Set them from the sampling plan before
collecting evidence. The defaults give one hour of slots, resolution of one hundredth of a
percentage point per timeout, and repeated observations. They carry no statistical guarantee.

An exit code of `0` means the supplied observations meet all six checks. Code `1` means an
observed limit was breached. Code `2` means the evidence is insufficient. A measured breach takes
precedence over other missing data. The report preserves both. A local match between a digest
and a receipt cannot authenticate a provider or prove placement. An independent reviewer must
check the original receipt, collector provenance and physical host identities before using a
passing report to accept a trial. Unit-test documents use invented host labels.

## Trial JSON

The test builder [trial()](../tests/test_hub_performance.py) shows the full input format,
including bounded negative examples. All times are integer milliseconds. Run starts are relative
to a common epoch. Times inside each run are relative to its start. Failover uses its own common
origin. Preserve null replies, empty event arrays, omitted captures and unsuccessful attempts.

| Top-level field | Meaning |
| --- | --- |
| `trial_id`, `revision` | Unique batch and measured build |
| `spec` | Fixed `hardware`, `dataset`, `mix`, `sync_policy` identifiers, `timeout_ms`, `point_deadline_ms`, `disks`, `critical_routes`, predeclared `normal_requests` and optional `peak_requests` per run |
| `runs` | Ordered, nonoverlapping trials. Each normal round alternates `baseline`, `rolling`, `alert`, `fork`. Repeat the same order for separate peak comparisons. |
| `failover` | A separately instrumented physical fault and takeover trial |

A run contains `id`, `load` (`normal` or `peak`), `mode`, `start_ms`, `duration_ms`,
`spec_digest`, physical `source` and `observer` IDs, and the `fork_host` for an investigation
or concurrent Fork. Include `storage_start_bytes` and `storage_end_bytes` measured before
expiry cleanup. Record the following raw arrays and map.

| Field | Required observations |
| --- | --- |
| `requests` | External client rows with `id`, one-based `attempt`, `route`, `sent_ms`, `reply_ms` or null. Retries reuse the ID. Per-route first-attempt arrival counts in each second and measurement duration must match the reference for the same load. |
| `snapshots` | Each row has `kind` (`scheduled` or `alert`) and `status` (`ready`, `pending`, `failed`, `skipped`). Ready rows carry unique `point_id`, zero-based `slot` for scheduled captures, `source`, full `disks`, `storage_ok`, `start_ms`, `capture_from_ms`, `capture_to_ms`, `ready_ms`. |
| `alarms` | Link a valid extra capture by `point_id`. Supply `trigger_ms`, `restore_start_ms`, `restored_ms`, `diagnostic_ms`, `memory_challenge`, `channel_ready`. |
| `forks` | Per-copy `id`, `start_ms`, `ready_ms`. Concurrent runs require overlapping intervals with distinct IDs. |
| `observation` | Each independent collector supplies sorted continuous ranges such as `[[-100,202000]]`. Start before launch and cover the final response, deadline, acquisition and restore. Required channels are `requests`, `snapshots`, `postgres`, `redis`, `storage`, `queue`, `control`, `receiver`, `egress`, `copy`. |
| `writes` | Production-side observations attributed to copies. Each `target` is postgres, redis, storage, queue or control. Distinguish `blocked` and `committed` results in `result`. |
| `probes` | Correlate synthetic requests from inside each investigation with external egress and the controlled receiver. Record `scenario` as startup, connection, schedule, retry or replay_miss, `inside` as synthetic, `egress` as blocked, test_sink or external, and `receiver` as none, test_sink or effect. Exercise all five paths with owned sinks only. |

## Fault and provenance

In `failover`, record `cut_ms`, `takeover_ms`, `service_restored_ms`, `power_removed`, `fenced`,
`powered_off_host`, `new_primary_host`, `sync_peer_host`, continuous external `observer`
ranges and `audit_complete`. Supply independent `confirmed` rows containing `id`, `ack_ms`
and content `digest`, recovered rows with the same ID and digest fields, a separate
`timed_out` inventory and the measured asynchronous `redis_gap`. Include the complete
`new_commits` stream with `id`, `ack_ms`, `host`, `sync_host`, `cross_host_sync`, `digest`,
`peer_digest`. Tied earliest acknowledgements require independent reconciliation.

The receipt contains `scope` equal to `physical`, `trial_id`, `revision`, a reference to
the original evidence in `source_ref`, and `sha256` covering the entire trial. Its `runs`
map is keyed by run ID and records independently observed `source`, `observer`, and
`fork_host` when applicable. Its `failover` map repeats the three physical host identities.
Both digests use SHA-256 of the UTF-8 Python JSON representation with sorted keys,
compact separators, ASCII escaping and finite numeric values. `spec_digest` covers only
the shared spec. Compare with the independent receipt before reviewing the raw results.

## Reading the report

- For each normal comparison, first-response nearest-rank P99 may increase by at most 5%.
  A missing reply is censored at the deadline. If the two bounds disagree, P99 is unverified.
  Per-route deltas and maximum gaps across each recorded capture window are reported separately.
- The first-attempt timeout increase is at most 0.01 percentage points. Replies arriving
  at or after the deadline count as timeouts. A successful retry cannot erase them.
- Scheduled coverage must reach 95% of the original ten-second slots. A normal hour contains
  360 slots and requires 342 valid scheduled captures. Each slot counts once. An extra capture,
  a late start from a prior slot or an incomplete disk set contributes zero. Peak runs can
  record reduced frequency with `cadence_ms`. Inspect their variation separately.
- Effective production writes from copies and real external effects must both be zero.
  Unknown outcomes and observation gaps prevent acceptance.
- No confirmed synchronous PostgreSQL transaction may disappear or change. The first
  acknowledged new transaction must match the new synchronous peer on another host.

The output also reports per-run storage deltas, longest gaps, queue and diagnostic times,
fault recovery, and min/max variation by mode and load. A skipped or missing observation
remains visible. Run the offline counterexamples with
`.venv-sqlite/bin/python -m pytest -q tests/test_hub_performance.py`.
