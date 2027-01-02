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
ownership against the ledger. It rejects duplicate workers and incomplete totals
for handed and used bytes. The smaller of pool and writer free space must cover
the capture bound plus the larger of the operator and SDK reserves. The independent
segment check still applies. Set a conservative capture bound for this workload.
Keep the allocation-time reservation in place. A change to the grant, feature epoch,
writer or deployment during the read invalidates the measurement. Capture pauses
if headroom is missing, the observer cannot confirm a writable segment, the sample
is older than ten seconds or the per-route arrival mix changes. The latency and
timeout checks take precedence over a mix mismatch.

The worker checks admission on dispatch and again just before issuing the SDK capture.
An expired scheduled slot remains a gap. An incident attempt refused before dispatch
can be scheduled again after recovery. A lost provider reply requires reconciliation.
The checks leave an already issued capture eligible for receipt verification.

### Resuming scheduled snapshots

After a P99 or timeout veto, [the monitor](../server/hub/monitor.py) remembers the
observation by writer generation in PostgreSQL. The normal schedule stays off until
the observer supplies one minute of healthy measurements with no gap above ten
seconds. A duplicate timestamp cannot advance recovery. Overload, stale readings
and other pressure interrupt the healthy minute. Restarting the controller preserves
the veto. A different generation starts its own pressure checks.

The next eligible minute boundary permits a scheduled trial. Return to the ten-second
schedule only after verifying the on-time Point and seeing a healthy sample at least
ten seconds after capture. A new veto starts recovery again. Only scheduled work
waits for this extra recovery interval. Incident requests still need current admission
and a valid placement. The dispatch check also covers work queued before the veto.
Reconciliation of earlier receipts, incident pinning and the gap denominator continue.
This policy limits repeated impact. It cannot prevent an initial latency spike.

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

## Protected Northwind measurements

On January 1 a fresh source on worker-1 served Northwind v42. Orders 1105 and 1106
both reached the expected incompatible state. The guest preserved its memory proof,
three disk markers, stale cache and dead-letter queue across each period. A separate
controller received PostgreSQL WAL through the private observer. The guest reported
synchronous replication and an advancing flush position across the second order.
This verifies the test stream. It does not test failover or establish a complete backup.

Each row below compares 60 seconds without snapshots to 60 seconds with a ten-second
schedule. There were 300 first attempts per channel per period, with a three-second
deadline. Values use nearest rank on microseconds. The paired trial sends ten GETs per
second in total and serves only to diagnose the observer path.

| Trial and channel | Baseline P99 | Rolling P99 | Baseline / rolling timeouts |
| --- | ---: | ---: | ---: |
| Single tunnel | 25.535 ms | 853.989 ms | 0 / 0 |
| Paired tunnel | 34.721 ms | 2,089.417 ms | 0 / 3 |
| Paired direct HTTP | 25.767 ms | 2,077.079 ms | 0 / 3 |

In the single trial, every second had five sends and all six slots produced verified
three-disk Points. The longest gap between capture starts was 18.563 s. The first
Point took 18.532 s to become ready. Storage grew by 4,630,511,616 bytes before
cleanup. The largest gap between replies rose from 213 ms to 1,560 ms. The SDK capture
calls took 33–38 ms, but 110 requests started between a call returning and its Point
becoming ready. P99 for those requests was 1,221 ms at integer millisecond resolution.
The WAL tunnel closed before the receiver during teardown, after the final successful
replication check. The paired run verified a clean receiver exit after reversing that order.

The [timing analyzer](../scripts/hub_capture_timing.py) also reports
`after_first_ready` for a single channel. It selects first attempts sent strictly
after the first ready timestamp and matches their IDs against the baseline. Ties
are ambiguous at millisecond precision. In the single trial, 207 attempts followed
the first ready timestamp at 18,543 ms. The microsecond samples give 25.535 and
439.598 ms for their baseline and rolling P99. Prewarming the first Point alone cannot explain the
remaining latency. The gate retains all 300 attempts in both periods.

Both paired channels exceeded their own baseline P99 on 46 matching request IDs.
Both timed out on r3, r7 and r8. The direct requests stalled once waiting for the
first byte and twice connecting. The tunnel eventually received all three replies.
The direct measurements include 297 responses within the deadline, enough to locate
the 297th observation even when the three missing responses are censored. Shared
timing does not identify whether the guest, transport, or storage caused the delays.

**Q02 remains failed.** The single trial exceeded the 5% latency limit. These short
samples cannot establish repeated hourly coverage, alert and concurrent fork performance,
peak behavior, or the independent isolation and recovery gates. A local replay of all
600 single-channel requests through the Hub controller and PostgreSQL selected
`pause` with reason `latency_regression` and scheduled zero captures. The replay used
controlled platform inventory and segment availability.

### Worker timing comparison

Two additional January 1 runs used the same three Azure machines in one allocation.
The writer stayed on worker-1. Only the placement of the private observer changed.
It relays both HTTP and synchronous WAL. In `split` the observer ran on worker-0.
In `sample` it shared worker-1 with the source. Both used a fresh EFI fixture, five
requests per second, six scheduled three-disk Points and no retries. In each trial
the baseline preceded the rolling period. The order was fixed and the comparison
was not randomized.

| Observer | Baseline P99 | Rolling P99 | Matched P99 after first ready, baseline → rolling |
| --- | ---: | ---: | ---: |
| Separate worker | 35.841 ms | 1,066.415 ms | 34.086 → 477.149 ms (210 each) |
| Same worker | 26.204 ms | 1,073.697 ms | 27.630 → 493.423 ms (210 each) |

All 1,200 first attempts returned the expected orders within three seconds.
Both trials produced six verified Points and failed the 5% P99 limit. Moving
the observer did not remove the spikes. The paired channels in the earlier
diagnostic had twice the total request rate and are excluded from this table.

The [passive sampler](../scripts/hub_worker_sample.py) ran without privileges
on worker-1 at 20 Hz. Send five `clock` lines individually, waiting for each
response. Send `go`, read the stream, then send `stop` and repeat the five clock
exchanges after the stop acknowledgment. For each calibration select the exchange
with the shortest round trip. Use the mean of the two resulting offsets to map
the worker’s monotonic timestamps to the controller’s clock. Use the nearest
samples at each boundary. Small differences within one interval are unresolved.

- On the separate-worker run, the first capture call ran from 32 to 65 ms.
  From 82 to 1,080 ms, 20 consecutive intervals accounted for 3,990 core-ms
  of system CPU across four cores, zero idle ticks and zero guest tick growth.
  The same interval saw no new host page faults. The 250 ms background producer
  advanced twice in the first two seconds compared with eight times at baseline.
- Across the next five captures on that run, the first 600 ms had a median
  of 880 guest core-ms compared with 90 in matched baseline windows. System
  time rose from 20 to 290 core-ms and 950 core-ms remained idle. Host page
  fault counts rose from a median of 9 to 3,893. Only one major fault occurred
  across those five rolling windows. The later pattern differs from the first.
- The same-worker run also had 21 consecutive samples from 86 to 1,134 ms
  with at least 90% of CPU time in the kernel and no guest tick growth.
  Neither baseline had even one such interval. In the later rolling windows
  the median idle time was 930 core-ms and the median fault count was 3,747.

[Linux CPU counters](https://man7.org/linux/man-pages/man5/proc_stat.5.html)
aggregate all tasks and guests on the worker.
[Pressure totals](https://docs.kernel.org/accounting/psi.html) report time
with stalled tasks. Neither gives the pause duration of a specific VM.
These samples do not identify the expensive kernel path, attribute page faults
to a particular component or separate application queueing from guest-side I/O.
The next discriminating measurements are per-vCPU scheduling and guest-side
timings for Web, API, PostgreSQL and Redis. Preserve all first attempts and
the synchronous writer. The performance gate remains unchanged.

### Writer vCPU comparison

The January 1 follow-up used two fresh EFI guests in sequence on the same four-core
Azure worker. Each had 2 GiB memory, the same three disks and fixture configuration,
a dedicated observation VM on another worker and a synchronous WAL stream.
Run `solo` for a one-vCPU writer or `split` for two. The worker checks the requested
shape before each capture. The timing spec includes the shape and observer placement
so the two configurations cannot share a baseline.

| Writer | Baseline P99 | Rolling P99 | Matched P99 after first ready | First 1.5 s remote TLB flush counter increase |
| --- | ---: | ---: | ---: | ---: |
| 1 vCPU | 31.768 ms | 1,024.139 ms | 31.313 → 591.117 ms (210 each) | 492,135 |
| 2 vCPUs | 34.894 ms | 1,036.200 ms | 34.894 → 469.764 ms (204 each) | 498,404 |

Each completed run covered 6/6 slots with no timeouts in 600 first attempts. The
first two-vCPU start lost its SDK connection during guest setup. Cleanup reconciled
the original inventory before a fresh batch started. No measurement window had begun
in that interrupted attempt. Both completed comparisons failed the latency gate.
One trial per shape does not establish a ranking.

We sampled aggregate KVM counters on the dedicated writer host at roughly 50 ms
intervals. The `remote_tlb_flush` counter stayed flat throughout both baselines.
The first capture coincided with about 0.9 seconds of high system CPU and no
guest tick growth. During the first 600 ms of each subsequent capture, the counter
rose by 7,235–20,548. The [Linux counter](https://github.com/torvalds/linux/blob/v7.0/virt/kvm/kvm_main.c#L277-L295)
cannot establish cost per flush, pages copied or VM pause duration.

The installed Virtax 0.1.25 manifest identifies commit `b04059eb6d59`.
The [freeze implementation](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/kernel/zig/freeze.zig#L52-L102)
protects writable ranges in parallel. The [mapping functions](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/kernel/c/inode.c#L28-L64)
apply protection and clear dirty bits. The [fault path](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/kernel/zig/fault.zig#L17-L55)
can invalidate an individual mapping during a copy. Attribute time to these paths
with per-stage traces before changing the worker. The default writer remains at two vCPUs.

#### When slow requests began

We aligned the 300 rolling first attempts per run with the controller's capture and ready
timestamps. The table counts attempts over 100 ms divided by all attempts **sent** in each
interval. The 100 ms cutoff helps locate long requests. The acceptance gate still uses
the complete P99 and the 5% limit.

| Dispatch interval | 1 vCPU | 2 vCPUs |
|---|---:|---:|
| Start of run through first Point ready | 9/90 | 9/96 |
| During any subsequent capture call, including both endpoints | 1/1 | 0 attempts |
| After a subsequent call returned through its Point becoming ready | 12/14 | 12/18 |
| All other times after first ready | 4/195 | 2/186 |
| Entire run | 26/300 | 23/300 |

After first ready, 24 of 31 slow requests across the two runs began after a capture call
returned and before its Point was ready. Six others began outside those calls and readiness
intervals. Measuring call duration alone misses these delays. The counts cannot attribute
latency to a specific worker stage. The 200 ms request cadence also leaves few observations
inside short capture calls. Recompute from the checked recordings using
`output/hub-guestqa-NPyhcN32/tail_buckets.py`. It verifies both input manifests and uses
the original send times without trimming any request.

### Eight-vCPU host comparison

On January 1 the same Azure worker VM was temporarily resized from D4s v5
to D8s v5 (8 vCPUs and 32 GiB). The separate observer VM stayed on the
other worker. Both workers reported Xeon Platinum 8573C after reallocation.
The earlier four-vCPU runs used another CPU model on the writer host.
Compare the absolute results with the gate. A cross-allocation difference
cannot establish the effect of changing core count alone.

Three consecutive private trials used 2 GiB writer guests, synchronous
PostgreSQL WAL and a fixed five GETs per second. Each fresh fixture ran a
60-second baseline followed by a 60-second rolling period. The middle run
selected the optional `triple` profile. Both surrounding runs used `split`.

| Guest vCPUs | Baseline P99 | Rolling P99 | Matched P99 after first ready | Pool growth with three Points retained |
| --- | ---: | ---: | ---: | ---: |
| 2 | 33.527 ms | 1,073.475 ms | 32.523 → 456.011 ms | 4,416 MiB |
| 3 | 36.514 ms | 1,066.416 ms | 36.514 → 402.474 ms | 4,160 MiB |
| 2 | 31.651 ms | 1,025.021 ms | 31.231 → 460.630 ms | 4,160 MiB |

Each run had 300 first attempts per period, 207 matched requests after the
first Point became ready and six valid scheduled slots. All 1,800 requests
returned the expected data within three seconds. All three P99 comparisons
failed the 5% limit. Each baseline had zero net pool growth. The rolling
values are short-window allocation deltas before final cleanup. They cannot
predict an hourly storage bill.

In the first 900 ms from the first capture call the nearest worker samples
showed 98.9–99.2% of accounted CPU ticks in system time and no guest tick
growth. Over the full rolling minute there was substantial idle capacity
and no recorded memory pressure. These samples do not measure VM pause
duration directly. More cores did not bring this workload within the gate.
The default remains incident-only. These results leave Q02 failed.

### Latency protection trial

The separate `guarded` mode applies the Hub [latency decision](../server/hub/pressure.py)
before each subsequent capture. It also keeps the original storage and placement
checks. The synthetic trial starts with one capture, then compares matching prefixes
of the baseline and current first attempts. It leaves the latest two scheduled sends
out of each intermediate prefix to allow for collection lag. Missing data blocks the
next cut. Once paused, the trial records the remaining slots as skipped. All 300
requests per period remain in the final statistics. This only exercises the latency
veto. Production admission also needs independent segment, ownership and freshness checks.

On January 1 the first Point took 18.411 s to become ready. Before the second cut
the first 48 matched requests measured 25 ms baseline and 1,288 ms rolling P99.
The veto rejected the remaining five slots with reason `latency_regression`.
Coverage was 1/6. Full-period P99 went from 27.859 to 736.906 ms with zero timeouts.
The veto prevented additional cuts but could not protect the first affected requests.
This run is excluded from the fixed-cadence Q02 comparison.

### Reproducing the short comparison

Use [the protected drill](../scripts/hub_virtax_protected.py) only in the reserved,
stopped Docker EFI lab. Run `python -m scripts.hub_virtax_protected sample` for the
same-worker observer, `split` for a separate worker, or `paired` for an additional
direct HTTP channel. All modes require the original incident
journals and the pinned template. A temporary NIC-less helper configures only the new
detached boot copy for an unused subnet, then retires before the two test guests start.
The configuration is specific to the checked image and its 50-byte LAN file. A fresh
WAL directory is private to each batch. Preserve the journal if an allocation is
ambiguous. Only use `cleanup BATCH` for the corresponding verified open batch.

The [single-channel timing report](../scripts/hub_capture_timing.py) takes a batch
directory with `baseline/run.json` and `rolling/run.json`. Run
`python -m scripts.hub_capture_timing BATCH_DIRECTORY`. The report keeps the original
scheduled denominator and compares the same request IDs across phases. It cannot
certify Q02. Capture windows are observer times, not measurements of guest pause.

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
including bounded negative examples. Times use integer milliseconds except for the
optional microsecond request durations described below. Run starts are relative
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
| `requests` | External client rows with `id`, one-based `attempt`, `route`, `sent_ms`, `reply_ms` or null. Retries reuse the ID. Per-route first-attempt arrival counts in each second and measurement duration must match the reference for the same load. Optional integer `elapsed_us` must be nonnegative and round down to `reply_ms - sent_ms` for a reply. Completed first attempts must use the same precision within and across compared windows. Missing responses remain censored even with an elapsed time. |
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
