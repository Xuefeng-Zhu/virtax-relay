# Intermission · urgent placement in 2.064 seconds

On a single AWS c7i.xlarge, the controller hibernated a running compression job and woke a prepared urgent VM. It observed the urgent VM **running at 2.064 s** and verified its **first result at 2.712 s**. The 2.5 s target measures placement. The guest did not return a verified result within that time. A cold urgent launch with the same handoff took 3.154 s to reach running.

The [native harness](../scripts/intermission_native.py) exercised Virtax 0.1.25 directly. The [Fleet UI](intermission.md) uses a separate emulator and the same admission rule. This trial had one configured placement slot. It did not test hardware exhaustion, a production warm pool, arbitrary jobs, host loss or migration.

The [next experiment](intermission-stability.md) measures the full result deadline over 12 filesystem trials and three helper controls. The six observations below remain unchanged.

## Verify without a cloud account

Run from the project root with Python 3.11 or newer. The [independent verifier](../scripts/verify_intermission_native.py) recomputes compression hashes, checks all six runs and the order of resource transitions, and reconciles the timing, teardown and cost records. Using a JSONL path alone checks only the journal. The unsigned records cannot attest a host or confirm final billing.

```sh
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-standby

# Restore the tested controller and guest in a disposable copy.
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
  (cd "$work" && shasum -a 256 -c -) < results/intermission-standby/sources.txt
)
```

[333 events](../results/intermission-standby/trial.jsonl) · [Full timings](../results/intermission-standby/summary.json) · [Guest and controller hashes](../results/intermission-standby/sources.txt) · [Host checks](../results/intermission-standby/host.txt) · [Preflight 1](../results/intermission-standby/read1.json) · [Preflight 2](../results/intermission-standby/read2.json)

## What changed

In the [original run](intermission-native.md) assigned memory had already fallen to zero. The controller nevertheless waited for the worker's host-wide `memory_in_use` to change. The release observation alone cost 4,180 ms. The [adapter](../scripts/intermission_native_sdk.py) now samples that counter without requiring a change. **Only a settled phase, no placement, zero assigned memory and the existing inventory, ownership and headroom checks can clear the slot.** An inconsistent assignment still blocks dispatch. Polls are reads, including after lost replies. During the first 2.5 s a pending power transition is polled at 20 ms intervals, then at 100 ms. No power request is repeated on timeout.

The observation took 7.9 ms in the new cold handoff and 8.6 ms with a standby. Both released a 1 GiB assignment. Linux available memory increased while the Virtax physical usage counter stayed flat. Physical reclamation remains inconclusive. No sampled OOM kill or swap-out increase occurred.

The second change moves startup work earlier. Each warm arm first boots its own urgent VM with the fixed 1 MiB input, computes its input hash, records a zero-work commitment and hibernates. Only after the slot is clear may the background VM launch. The urgent VM receives its first compression command after the request, background release and verified wake. It must answer a fresh challenge using its original commitment. This is feasible when the workload is known ahead of time.

## All six observations

One run per row, in order, on 29 December 2026 UTC. Each arm uses fresh disks from the same seed and identical 1 vCPU, 1 GiB guest shapes. Urgent demand arrives at 96 MiB of a 384 MiB compression stream. All timings are seconds measured outside the guests. The first two time columns start at urgent demand. The last includes advance preparation where applicable, from the first VM request through both results, excluding disk staging and final cleanup.

| Urgent VM | Background policy | Running | Verified result | Replayed | Standby prep | Total incl. prep |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Cold | FIFO | 8.291 | 8.744 | 0 MiB | — | 14.646 |
| Cold | Stop and restart | 1.261 | 1.845 | 96 MiB | — | 20.391 |
| Cold | Hibernate and wake | 3.154 | 3.740 | 0 MiB | — | 17.957 |
| Prepared | FIFO | 7.195 | 7.609 | 0 MiB | 2.003 | 15.441 |
| Prepared | Stop and restart | 0.200 | 0.579 | 96 MiB | 1.994 | 21.310 |
| Prepared | Hibernate and wake | **2.064** | **2.712** | **0 MiB** | **2.030** | **18.898** |

Preparing a standby reduced urgent placement latency but increased total elapsed time for the two hibernation runs when preparation was included. FIFO finished both jobs first. Force-stop admitted urgent work sooner and repeated the first 96 MiB. Ordering, cache state and host load matter. These single observations do not establish a latency guarantee.

## Check the handoff

In the last arm the background hibernation transition took 1.976 s. The first unplaced sample came at 1.988 s, the urgent wake request at 1.993 s, the running observation at 2.064 s, the fresh challenge at 2.075 s and the reply at 2.712 s. The journal bounds release confirmation and observation duration between adjacent timestamps. It does not independently time the first CPU instruction.

After urgent work, the background process with marker prefix `01209f531d` advanced sequence 1 → 2 at the same 96 MiB boundary. It retained exactly 2,200,337,467 ns of compression work and the same partial digest. Sequence 3 finished at 384 MiB. All six runs agreed on both output hashes. The restart controls lost their original incarnation. The logs contain 22 challenge replies.

For new hardware measurements, follow the [authorized installation procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker) and add `--compare-standby` to the `run` command. The default three arms still use cold urgent launches.

## Resources and cost

[Final guest inventory](../results/intermission-standby/inventory.json) · [Termination and estimate](../results/intermission-standby/ec2.json) · [Second inventory](../results/intermission-standby/recheck.json) · [Interface sample](../results/intermission-standby/transfer.json)

The run removed 12 VMs and 13 disks. The final inventory also showed zero Points and frozen disks. A second tag and ID check confirmed EC2 termination, no retained volumes, interfaces or security groups and no attached public address. Launch through first verified teardown took 310.803 s. At the recorded rates the instance, in-use IPv4 and 80 GiB gp3 estimate was **$0.016610 before credits**. The last host sample counted 1,488,497 transmitted bytes. Applicable AWS credits were checked before and after. Tax, billable transfer and settled credit allocation were not independently available.
