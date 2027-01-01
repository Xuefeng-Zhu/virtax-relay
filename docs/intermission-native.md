# Intermission on one Virtax worker · original comparison

The [follow-up comparison](intermission-standby.md) removes the telemetry delay and measures the cost of preparing a standby. The original results below remain unchanged.

**The urgent task finished sooner than FIFO, with no replay of the first 96 MiB.** Force-stopping admitted it sooner still, but the restarted job had to repeat those 96 MiB. FIFO finished both jobs first. All three missed the 2.5-second placement target.

On 29 December 2026 UTC, one EC2 c7i.xlarge ran a synthetic streaming compression workload under Virtax 0.1.25. Each row is one observation in the order shown. The controller allowed **one placed VM at a time**. This was a configured limit. No physical placement denial was attempted.

| Policy | Urgent placed | Urgent result | Both results from first launch | Repeated input |
| --- | ---: | ---: | ---: | ---: |
| FIFO | 13.009 s | 13.502 s | **19.733 s** | 0 MiB |
| Stop and restart | **5.524 s** | **5.972 s** | 26.079 s | 96 MiB |
| Hibernate and wake | 7.471 s | 7.930 s | 23.171 s | 0 MiB |

Both urgent intervals begin at the same progress boundary, 96 MiB into a 384 MiB stream. The total starts with the first background VM request. It includes in-path telemetry and journal writes. Image import, copying the two disks and final cleanup are outside the interval. The host controller used a monotonic clock outside the guests.

## Verify the recorded run offline

From the project root with Python 3.11+ and the standard library, run

```sh
python3 -I -S scripts/verify_intermission_native.py
```

To check the original [source hashes](../results/intermission-native/sources.txt), restore the controller and guest in a disposable copy. Run these commands from the project root.

```sh
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-balanced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-overlap/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-throughput/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-stability/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-standby/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-native/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-native/sources.txt
)
```

The [verifier](../scripts/verify_intermission_native.py) recomputes the input and compressed streams, checks the process responses, placement order, operation IDs, timings and cleanup, then compares the summary and EC2 records. Two timing fields have only interval bounds in the journal. The checks establish consistency of unsigned lab records. They cannot authenticate a machine, prove billing settlement or guarantee the same zlib output on every implementation. Passing a JSONL path explicitly checks that journal alone.

[210 events](../results/intermission-native/trial.jsonl) · [Timing summary](../results/intermission-native/summary.json) · [Host](../results/intermission-native/host.txt) · [Readiness 1](../results/intermission-native/read1.json) · [Readiness 2](../results/intermission-native/read2.json) · [Uploaded file hashes](../results/intermission-native/sources.txt)

### Did the process continue?

The controller sent new random challenges through the Virtax guest execution API. The compression job had no guest network interface, provider credentials or external actions. The wake challenge requested **zero new work**. The response advanced the process-local commitment chain and rehashed the resident input while preserving progress and elapsed compression time. The subsequent response completed the remaining 288 MiB.

| Observation | PID | Incarnation | Sequence | Processed | Output SHA-256 prefix |
| --- | ---: | --- | ---: | ---: | --- |
| Before hibernation | 1 | `2aba2696` | 1 | 96 MiB | `69ed92a457` |
| Fresh challenge after wake | 1 | `2aba2696` | 2 | 96 MiB | `69ed92a457` |
| Completion | 1 | `2aba2696` | 3 | 384 MiB | `9fb4026ea6` |
| Before force-stop | 1 | `9c0e6cc3` | 1 | 96 MiB | `69ed92a457` |
| Cold restart | 1 | `2863be7f` | 0 | 0 MiB | `e3b0c44298` |

The wake pair retained exactly 2,416,264,052 ns of completed work. PID 1 also appeared in the cold control. The verifier compares full digests and all 11 challenge replies. All three policies produced identical background outputs and identical urgent outputs.

### What delayed urgent work?

The verified hibernation transition took 2.048 s and wake took 0.209 s. Each policy spent another 4.18 s observing release before dispatch. Virtax reported a drop of 1 GiB in assigned memory each time, with no VM placed before urgent admission. In the hibernation interval Linux `MemAvailable` rose by 278.14 MiB, while Virtax `memory_in_use` showed no change within the observation window. **Physical reclamation is inconclusive.** The 1 GiB assignment is not a measurement of resident memory freed. The controller waited out its telemetry grace period even after assignment cleared. No sampled OOM kill or swap-out growth was observed.

The [harness](../scripts/intermission_native.py) uses the same [admission rule](../server/intermission_policy.py) as [local Fleet](intermission-trial.md). This hardware trial called the native SDK directly. The Fleet UI still exercises the emulator. The native sample does not test automatic controller recovery, host loss, shared durability, migration, source drain or model performance.

### Teardown and estimate

[Final Virtax inventory](../results/intermission-native/inventory.json) · [EC2 record](../results/intermission-native/ec2.json) · [Second inventory check](../results/intermission-native/recheck.json) · [Interface counters](../results/intermission-native/transfer.json)

The trial removed six VMs and seven disks. An independent final query found zero machines, Points, writable disks or frozen disks. The instance was terminated and a second tag and ID check confirmed no retained volume, network interface or security group. Its temporary IPv4 was detached. The installer state was discarded.

Using regional rates through the first complete inventory check, 268.509 s of compute, IPv4 and encrypted 80 GiB gp3 cost an estimated **$0.014349 before credits**. A pre-teardown host sample counted 1,797,535 transmitted bytes. Interface counters do not determine billable transfer. Eligible credits were confirmed before and after. Tax, transfer and actual credit application are subject to final billing.

## Run the current harness on an authorized worker

Keep all three guest files at their repository-relative paths on the worker. The current harness loads them at startup for every profile.

- [`results/intermission-balanced/guest-v1.py`](../results/intermission-balanced/guest-v1.py) runs the original workload, the profiles through `--balanced` and the `direct` control in `--paced`.
- [`results/intermission-paced/guest-v2.py`](../results/intermission-paced/guest-v2.py) runs the other `--paced` conditions and the `meter` control in `--window`.
- [`scripts/intermission_native_guest.py`](../scripts/intermission_native_guest.py) contains v3, which runs the remaining `--window` conditions.

The current controller checks assigned capacity separately from physical memory telemetry. To recreate the original timing behavior, apply the [patch chain above](#verify-the-recorded-run-offline) in order in a separate copy. It starts with the [paced patch](../results/intermission-paced/tested-sources.patch). The verification subshell deletes its temporary copy on exit.

Run from the repository root in the Python environment with [the pinned dependencies](../requirements.txt). These commands require no new infrastructure.

```sh
python -B -m pytest -q -p no:cacheprovider tests/test_intermission_native.py
python -B -m scripts.intermission_native preflight
```

On macOS, preflight returns exit 2 with `requires_linux_one_server` before creating an SDK client. On an appropriately authorized Linux host it reads local facts and cluster inventory, with no provider writes. The command has no implicit run mode.

For a hardware attempt, first obtain explicit authorization for the dedicated installation, resource use, public image pull and cleanup. Follow the [one-server trust and configuration checks](native.md#optional-local-control-on-a-dedicated-one-server-host). Run on that Linux host with the existing controller proof supplied privately, the verified local private control IP in `VIRTAX_API` and the unique nonsecret installation label in `RELAY_ONE_SERVER_ID`. The proof never belongs in arguments or output. This path rejects remote endpoints, proxies and multi-server configurations. The local address checks cannot authenticate a listener. Verify it independently.

Use only an idle, disposable installation with exclusive access. Preflight checks Linux 6.17+, KVM device presence, the loaded host module, one serving worker on a locally assigned private address, an elected control and an empty machine, disk and Point inventory. It requires at least two reported CPUs, 6 GiB total RAM, 3 GiB available before placement, 2 GiB remaining during execution, and 3 GiB headroom in both worker disk and pool after reserve. These are experiment margins. Growth in Linux OOM kills or swap-out pages blocks further scheduling. Samples cannot exclude pressure between reads.

After a successful preflight on that approved installation, replace the example ID with the independently checked installation label. Use a new file in a private directory.

```sh
python -B -m scripts.intermission_native run \
  --confirm-installation trial-2026-12-28-a --output intermission-01.jsonl
```

For the [progress-triggered Point trial](intermission-paced.md), pass `--paced` on a dedicated 500 MiB/s gp3 worker. It uses the [v2 guest](../results/intermission-paced/guest-v2.py) alongside the [v1 reference](../results/intermission-balanced/guest-v1.py). Each invocation rotates two on-demand controls and two Point timings over 16 runs. Use `--window` in a separate invocation for the [v2 and v3 comparison](intermission-window.md).

For the [four-way comparison](intermission-balanced.md), pass `--balanced` on a dedicated 500 MiB/s gp3 worker. One invocation rotates the four variants over 16 runs and checks a 500 ms first-result target. The archive contains three complete invocations.

For the [same-host Point comparison](intermission-overlap.md), use `--throughput` and then `--overlap` as separate runs on a provisioned 500 MiB/s gp3 worker. Check for an empty inventory between runs.

For the [12-round throughput experiment](intermission-throughput.md), pass `--throughput` on a separately provisioned 500 MiB/s gp3 host. The placement policy remains unchanged. The result deadline is 2,000 ms.

For a [15-round first-result comparison](intermission-stability.md), pass `--stability`. It runs 30 guest VMs sequentially in pairs on the same one-slot installation and checks a separate 2,500 ms result target.

By default the three policies each start urgent work cold. The optional `--compare-standby` flag runs these three first and adds three with a dedicated, already hibernated urgent VM. It requires explicit approval for the larger experiment. Every warm arm boots its own urgent VM, reads a zero-work commitment, hibernates it and verifies an empty allocation **before** the background job. One MiB of deterministic input and its hash are already in memory. Only after a request, confirmed release and wake may the controller issue the first compression challenge. This measures readiness for a known fixture, with storage and preparation costs. It does not test arbitrary jobs or an always-on pool.

The command checks preflight again and takes a nonblocking lock on this copy of the harness. That lock does not coordinate other checkouts or operators. The execution alarm is 15 minutes, with additional bounded cleanup attempts. No credentials, NIC, services or external actions are passed to the guests.

## What the comparison measures

Each arm gets two fresh boot disks copied from one unused `docker.io/library/python:3.12-slim` disk. The tag can change across trials. Import and disk staging precede the measured interval. The default run creates six VMs over three arms (twelve VMs over six with standby), with at most one placed at a time. Each has one vCPU and 1 GiB. The slot is a **policy limit**. The experiment never fills the host to force a denial. Only a typed SDK `NoRoom` response produces a `provider_refusal` record.

The [low-priority Python process](../results/intermission-balanced/guest-v1.py) generates 192 MiB of deterministic resident bytes. One streaming zlib encoder processes two passes over the data. The urgent 1 MiB job arrives at a fixed barrier after the first 96 MiB of compression.

| Arm | Sequence |
| --- | --- |
| FIFO | Finish all 384 MiB, stop the low VM, run urgent. |
| Kill and restart | Force-stop low, run and stop urgent, start low on its original disk. Require a fresh process at zero, then redo 96 MiB and finish. |
| Hibernate and wake | When the policy chooses low, hibernate it, run and stop urgent, wake low, prove continuity at 96 MiB and finish the remaining 288 MiB. |

The policy extrapolates remaining work from guest elapsed time for the first 96 MiB. It assumes 1,500 ms each for hibernate and wake and a 2,500 ms urgent placement target. These are declared estimates. The two baselines record the policy recommendation but follow their assigned sequences. If the policy declines interruption, the third arm stops incomplete. This harness shares Fleet's decision function. It directly drives the SDK and has no Fleet database or crash-recovery worker.

A fresh 128-bit nonce accompanies each command. Each response reveals the next preimage of a process-local commitment and binds the nonce to hashes of retained input and compressed output. The controller checks PID, incarnation, sequence, RSS, progress, work time, byte counts and hashes. A zero-work challenge after wake must advance the proof while keeping work counters and both hashes unchanged. The cold control must lose that chain. Matching final input and output hashes are required across arms. These checks assume trusted code and an honest host. They cannot attest hardware or exclude a malicious guest.

## Reading a receipt

The exclusive, mode-0600 JSONL journal records monotonic and wall timestamps, intentions before writes, concrete IDs, power transitions, challenges, replies, raw samples, arm summaries and cleanup. Keep failed attempts alongside successes.

- `urgent_request_ns` begins the demand interval. `release_request_ms`, `release_confirmed_ms`, `urgent_dispatch_ms`, `urgent_placement_ms` and `urgent_result_ms` measure from there through the first validated urgent result. `both_after_request_ms` ends at the later result. `total_ms` starts at the first low VM create request. Polling, telemetry waits and in-path journal writes count. Final teardown is separate. For warm arms, `standby_prepare_ms` includes initial launch through confirmed parking. `total_including_standby_ms` starts at that earlier launch. Urgent dispatch and placement now refer to the requested wake and observed running phase in those arms.
- `release_observations.delta_bytes` reports **after minus before** for Virtax `memory_given`, Virtax `memory_in_use` and Linux `MemAvailable`. The first measures assigned capacity. The other two reflect whole-host activity. The FIFO interval includes its remaining work. Placement must clear, and assigned memory must reach zero before urgent dispatch. In the original run, the controller waited up to four seconds for changes in host-wide usage. The current controller polls every 50 ms only while the assigned amount disagrees, subject to the same four-second bound. It samples physical usage without waiting for a change. If assignment stays uncertain, it blocks. Flat or conflicting physical counters produce `inconclusive`. Even aligned signs cannot establish exact physical savings or exclusive causation.
- One ordered sample per arm is sensitive to warm caches, background activity and polling. Check `placement_met_target` separately from completion. Neither a deadline win nor a speedup is assumed.

| Exit | Meaning |
| --- | --- |
| 0 | Ready for the read-only check, or a matched execution ending in verified cleanup and `complete`. |
| 2 | Usage, configuration, preflight, lock or output-file refusal. |
| 3 | The experiment failed or stopped incomplete. |
| 4 | Manual review required. Cleanup or final safety checks could not be verified. |

A missing reply triggers lookup by exact labels, ID or guest challenge. Empty or ambiguous results never authorize resending a create. A definitive urgent `NoRoom` permits one attempt to finish displaced low work after verifying inventory and headroom. The arm still fails. Unknown outcomes block resumption.

Cleanup checks the exact trial, operation, role, `intermission-disposable` tag, boot disk and ownership before mutation. It checks typed absence after removal and leaves unresolved objects for review. A controller kill or host failure can leave resources. Inspect the private journal and provider inventory against exact IDs with the operator. Do not bulk-delete, reuse the journal or assume a new run can recover the old one.
