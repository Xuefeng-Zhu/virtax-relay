# Evidence index

## Northwind in the Software Hub

Run `python3 -I -B -S scripts/verify_hub_trial.py` from the repository root with
Python 3.12+. The [Azure trial](hub-repair.md#cross-host-repair-result) used a
Virtax Point to preserve the disagreement about order 1105 across two workers.
The [verifier](../scripts/verify_hub_trial.py) follows the [unsigned record](../results/hub-handoff/trial.json)
through reproduction and independent QA and Preview builds. The run stopped
when the candidate was ready for human review.

The [local browser walkthrough](hub-repair.md#run-the-browser-walkthrough)
shows the [six services](ui/northwind-services.png), [16 affected orders](ui/northwind-incident.png)
and [candidate checks](ui/northwind-repair.png). It simulates Virtax and GitHub.
The 18 confirmed shipments include two controls. See the [acceptance matrix](hub-acceptance.md)
for the scope of each experiment.

## Original Relay archive checks

From the project root run `./relay verify` or `./relay verify --json`. The [runner](../scripts/archive_checks.py) checks the nine sets of saved records below. To isolate one result, run `python3 -I -S scripts/verify_agent_point.py` or substitute the linked verifier. No cloud, model or running controller is needed. The checks compare unsigned records. They cannot certify their origin, billing or the state of a live cluster.

## Workspace preview

The [BYOC walkthrough](cloud.md) exercises two local workspaces, scoped node selection, disconnect, reconnect, revocation and one invoice receipt. See the [HTTP and database tests](../tests/test_cloud.py), [Chrome and CLI test](../scripts/browser-cloud.cjs) and [read-only compatibility checks](compute-check.md). Separate AWS experiments below exercise real enrollment and scheduling.

## Native BYOC scheduling

[Open the Fleet guide](fleet-links.md) to inspect these records in the original task detail layout. The integrated transport has local browser coverage with private socket doubles. The historical AWS records predate this integration.

[Two-worker recovery](byoc-pair.md) used a forced EC2 stop. Relay restored revision 2 on the survivor and replayed one edit to reach revision 3 before the source restarted. The control plane, PostgreSQL and shared storage remained available. [Fault timestamps](../results/byoc-pair/interruption.json) · [Controller](../results/byoc-pair/report.json) · [Browser](../results/byoc-pair/browser.json) · [Teardown](../results/byoc-pair/recheck.json). Run `python3 -I -B -S scripts/verify_pair_web.py` offline.

[The browser trial](byoc-web.md) used a dedicated private link from local Chrome to AWS. The tunnel was down for 52.35 s while the host scheduler stayed alive. The dispatch count stayed at one until the owner renewed the grant. [Client](../results/byoc-web/browser.json) · [Transport](../results/byoc-web/tunnel.json) · [Host](../results/byoc-web/web.json) · [During loss](../results/byoc-web/during-loss.json) · [Cleanup](../results/byoc-web/recheck.json). Run `python3 -I -B -S scripts/verify_byoc_web.py` offline.

[The single-host trial](byoc-native.md) used the Fleet queue with a real SDK session. A 50.79 s heartbeat gap stopped new work until explicit reconnect. The original guest was inspected again, paused, woken and forked. [Inspect both stages](../results/byoc-native/finish.json) or run `python3 -I -B -S scripts/verify_byoc_native.py` separately.

## Four original native Virtax trials on AWS

These are separate experiments. The coding agent, the duration fixture and the network probe did **not** run through one combined migration and recovery.

| Question | Observation | Inspect |
| --- | --- | --- |
| [Did a process continue?](agent-point.md) | A Python agent paused at sequence 3 with no request outstanding. Wake and a second VM from the Point produced new sequence 4 responses using the original 32 pipe bytes. A fresh boot of the same workspace matched the file, session and PID but failed the original pipe check. Only the restored branch continued to sequence 7 and passed 9/9 test groups. | [Host](../results/agent-point/host.jsonl) · [Controller](../results/agent-point/trial.json) · [Diff](../results/agent-point/fee.diff) · [Verifier](../scripts/verify_agent_point.py) |
| [Can a rewind revive permission?](aws-trial.md) | 30/30 checks over 40 operations, including four branch isolation checks. Wake and restore retained revocation. Five machines and two Points were released. Reporting was synthetic. | [Measurements](../results/aws/trial.json) · [Ledger](../results/aws/run.json) · [Verifier](../scripts/verify_native.py) |
| [What survived failure?](aws-pair.md) | A controller restarted during creation and responded after 524 ms with one allocation. Separately, after an abrupt worker stop, detection took about 24.20 s. A test supervisor restored the last ready shared Point in another 643.55 ms. One edit was lost. Control and storage survived. | [Controller](../results/pair/controller.json) · [Worker](../results/pair/hard.json) · [Verifier](../scripts/verify_pair.py) |
| [Did the existing connection survive?](egress.md) | A move settled in 310.909 ms including polling. This measures placement only. The independent socket saw 295 more guest-confirmed replies. The destination-local control stalled at ACK 92. Fresh connections switched address. The old socket retained its source address. | [Guest](../results/egress/network.json) · [Receiver](../results/egress/witness.json) · [Verifier](../scripts/verify_egress.py) |

**Boundaries.** The [agent trial](agent-point.md#single-run-observations) used OpenCode on the Mac to broker two DeepSeek calls. The guest contained the bounded Python process. The local-pool Point reported ready after 417.310 ms. From disk copy intent to fresh proof took 530.778 ms with `FromPoint` and 1,808.882 ms with a cold OCI boot. One observation per path cannot establish speed, cost or token savings. Local readiness does not demonstrate shared durability. [Existing outbound TCP](https://docs.virtax.dev/build/move) can depend on the source for up to one hour. Keep `safe_to_drain=false`. Neither automatic native failover nor zero interruption was established.

For a separately authorized cluster see [native setup](native.md) and the [agent procedure](resident.md#native-procedure). The [single-server topology](https://docs.virtax.dev/setup/install/one-server) uses local storage. A move requires a [multi-server installation](https://docs.virtax.dev/setup/install/servers) with shared storage. Use supported Linux workers with KVM, matching kernel headers and the Virtax host module.

## Five local trials

| Experiment | Observation | Inspect |
| --- | --- | --- |
| [Invoice review](invoice-proof.md) | R1 denied before any exception POST. R2 accepted once per job. A dropped reply plus lookup yielded one receipt and one charge. Without lookup the receiver still committed, but Relay retained one hold after cancellation. | [Cases](../results/invoice/trial.json) · [Verifier](../scripts/verify_invoice.py) |
| [Synthetic CI](ci.md) | A separate SQLite receiver committed before disconnect. After process restart and branch rewind a matching receipt settled the one charge. | [Trace](../results/ci/trial.json) · [Verifier](../scripts/verify_ci.py) |
| [Concurrent writes](ci.md#race-a-repository-writer-and-a-delayed-publication) | An independent write invalidated the approved base. A delayed request arrived after an empty lookup. No redispatch or refund followed that lookup. | [Races](../results/ci/races.json) · [Verifier](../scripts/verify_races.py) |
| [Fleet](fleet-benchmark.md) | Four emulated jobs completed candidate tests with one and two dispatch slots. One ordered sample each. | [Runs](../results/fleet/trial.json) · [Verifier](../scripts/verify_fleet.py) |
| [Resident agent](resident.md) | Two recorded model calls, local process continuity and a cold session control. No VM capture in this trial. | [Journal](../results/resident/trial.json) · [Verifier](../scripts/verify_resident.py) |

## Intermission · sixteen additional recordings

**Did both jobs finish sooner?** The [84 MiB comparison](intermission-window.md) held the progress marker, guest and polling schedule constant. The early Point met the 500 ms first-result target and finished both jobs sooner in 12/12 pairs. The difference in median total time was −60.0 ms. The 82 MiB variant had a lower median total and won 11/12 pairs against the same control. Run `python3 -I -S scripts/verify_intermission_native.py --series results/intermission-window` to verify all 48 runs. [Batch 1](../results/intermission-window/batch1/trial.jsonl) · [Batch 2](../results/intermission-window/batch2/trial.jsonl) · [Batch 3](../results/intermission-window/batch3/trial.jsonl) · [AWS cleanup](../results/intermission-window/batch1/recheck.json)

**When to request a Point.** The [progress-triggered comparison](intermission-paced.md) includes 48 runs on one worker. Both triggers met 500 ms in all 24 attempts. The 72 MiB path finished both jobs 252 ms sooner than the original filesystem control and 42 ms later than the updated control at the median. Run `python3 -I -S scripts/verify_intermission_native.py --series results/intermission-paced` for all three batches. [Batch 1](../results/intermission-paced/batch1/trial.jsonl) · [Batch 2](../results/intermission-paced/batch2/trial.jsonl) · [Batch 3](../results/intermission-paced/batch3/trial.jsonl) · [AWS cleanup](../results/intermission-paced/batch1/recheck.json)

**First result and total work.** The [48-run comparison](intermission-balanced.md) crosses background communication and early Point capture on one worker. The combination met 500 ms in 12/12 attempts. It finished both jobs sooner than either helper path but later than the filesystem path without a Point. Run `python3 -I -S scripts/verify_intermission_native.py --series results/intermission-balanced` to verify all three batches and paired totals. [Batch 1](../results/intermission-balanced/batch1/trial.jsonl) · [Batch 2](../results/intermission-balanced/batch2/trial.jsonl) · [Batch 3](../results/intermission-balanced/batch3/trial.jsonl) · [AWS cleanup](../results/intermission-balanced/batch1/recheck.json)

**An early Point on the second host.** The [matched comparison](intermission-overlap.md) includes all 24 runs. Both groups met the 2 s verified-result deadline. Median latency fell by 332 ms with the early Point, while total completion time rose by 795 ms. [Control](../results/intermission-throughput-repeat/trial.jsonl) · [Early Point](../results/intermission-overlap/trial.jsonl) · [Shared cleanup record](../results/intermission-overlap/recheck.json)

**Hibernation and storage.** Run `python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-throughput` for the [12-round 2 s test](intermission-throughput.md). The median verified result took 777 ms on 500 MiB/s gp3. [Raw events](../results/intermission-throughput/trial.jsonl) · [AWS cleanup](../results/intermission-throughput/recheck.json) · [Separate incomplete Point attempt](../results/intermission-overlap-incomplete/summary.json)

**Time to verified result.** Run `python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-stability` for the [repeated single-worker test](intermission-stability.md). The filesystem path met the 2.5 s result deadline in 12/12 attempts. Interleaved exec controls met it in 2/3. [Journal](../results/intermission-stability/trial.jsonl) · [Timings](../results/intermission-stability/summary.json) · [Cleanup](../results/intermission-stability/recheck.json)

**Prepared versus cold urgent VM.** Run `python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-standby` for the [six-arm native retest](intermission-standby.md). With a pre-parked VM, hibernation admitted urgent work in 2.064 s. The first verified result took 2.712 s. [Journal](../results/intermission-standby/trial.jsonl) · [Timings](../results/intermission-standby/summary.json) · [Cleanup](../results/intermission-standby/recheck.json)

**Native Virtax on one AWS worker.** Run `python3 -I -S scripts/verify_intermission_native.py` for the [compression trial](intermission-native.md). Hibernation and wake retained 96 MiB of completed work. The urgent result arrived sooner than FIFO and later than restart. None met the placement target. Physical memory release was inconclusive. [210 events](../results/intermission-native/trial.jsonl) · [Independent verifier](../scripts/verify_intermission_native.py) · [Cleanup](../results/intermission-native/ec2.json)


**Local Fleet emulator.** Run `python3 -I -S scripts/verify_intermission.py` for the [three-policy trial](intermission-trial.md). This separate [verifier](../scripts/verify_intermission.py) checks the [timed records](../results/intermission/trial.json), including allocation, suspension, authority, test digests and cleanup. [Browser checks](../results/intermission/browser.json) cover the UI handoff. The nine original verifiers stay unchanged.

## Reproduction and tests

[Start fresh](../README.md#run-locally) · [Compare the CLI and browser](cli.md) · [More local experiments](lab.md). The earlier CLI build passed [676 backend tests](../results/cli/suite.txt), [50 web tests](../results/cli/web.txt) and 124 Chrome checks across the [operator suites](ui.md#local-acceptance) and [CLI workflow](../results/cli/browser.json). The UI withholds the obsolete action. The separate API trial above actually submitted the stale binding and checked the denial.
