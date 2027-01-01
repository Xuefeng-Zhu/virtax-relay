# Intermission · first verified result in under a second

**12 of 12** urgent jobs produced a verified result within the 2.000 s target on one AWS c7i.xlarge. The slowest took **809.6 ms**. The background job hibernated on demand and continued from its original 96 MiB of progress every time. These rounds used the SDK filesystem path and **no advance Point**. A separate early Point experiment failed before demand.

## Recheck without a cloud account

From the project root with Python 3.11 or newer, run

```sh
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-throughput
```

Inspect `throughput` for success counts, all late rounds and nearest-rank P95. The [independent verifier](../scripts/verify_intermission_native.py) recomputes the compression streams, challenge responses, timestamps, allocation order, device counters, cleanup and cost estimate. The journal is unsigned and cannot attest the host or a settled bill.

[720 events](../results/intermission-throughput/trial.jsonl) · [Timings](../results/intermission-throughput/summary.json) · [Host checks](../results/intermission-throughput/host.txt) · [Preflight 1](../results/intermission-throughput/read1.json) · [Preflight 2](../results/intermission-throughput/read2.json) · [Uploaded source hashes](../results/intermission-throughput/sources.txt)

## What changed

On 29 December 2026 UTC, we ran Virtax 0.1.25 with one encrypted 80 GiB gp3 volume provisioned at **500 MiB/s** and 3,000 IOPS. The previous worker used the [125 MiB/s gp3 default](https://docs.aws.amazon.com/ebs/latest/userguide/general-purpose.html). Both used the same instance type, identical [guest source](../results/intermission-balanced/guest-v1.py), 1 vCPU and 1 GiB per guest, the same one-slot policy, the same deterministic inputs and the same post-wake filesystem transport. The historical batch ran on a different instance and used a 2.5 s result threshold. The changes below are observed differences across batches. Cache state and host load could also contribute.

| Batch | Median hibernation | Median running | Median verified | Fastest | Slowest |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Earlier 12 filesystem rounds](intermission-stability.md) | 1,979.1 ms | 2,068.8 ms | 2,199.6 ms | 2,174.9 ms | 2,253.2 ms |
| 12 rounds with 500 MiB/s provisioned | 537.1 ms | 661.4 ms | **777.1 ms** | 770.6 ms | 809.6 ms |

The [Virtax hibernation path](https://github.com/boxd-sh/virtax/blob/v0.1.25/worker/bin/src/work.rs#L12189-L12240) waits for memory layers and state to reach the storage pool. Linux reported a median 345.0 MiB of completed writes across the whole NVMe device during the sampled transition intervals. The samples use [512-byte sectors](https://docs.kernel.org/block/stat.html) and include all host writes. They do not establish sustained EBS throughput or per-VM bytes. All 12 handoffs released the 1 GiB assignment. The Virtax host-wide physical usage counter stayed flat, so physical reclamation remains inconclusive.

## Timing and continuity

Each round copies two fresh guest disks from the same seed. A known urgent job initializes 1 MiB of input and hibernates before demand. At the 96 MiB barrier of a 384 MiB background stream, a host monotonic clock records demand before the policy decision. The controller waits for hibernation, no placement, zero assigned memory and safe headroom before waking the urgent guest. Only then does it issue the first compression command. It checks the new nonce, process commitment, sequence, work, byte count and both input and output digests before stopping the clock. On background wake a new challenge must show the same process, work counter and partial digest before the final 288 MiB are processed. All final hashes matched the earlier workload.

Every interval below is in milliseconds except host writes in MiB. **Prepare** is paid before demand. **Hibernate** covers the background power transition. **Running** and **Verified** start at demand. **Margin** is time remaining before 2,000 ms. **Total** spans standby creation through both validated results and includes preparation, excluding disk staging and teardown. Deadline checks use unrounded nanoseconds. At 12 observations P95 by nearest rank equals the maximum.

| Round | Prepare | Hibernate | Writes | Running | Verified | Margin | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| io01 | 1758.2 | 566.7 | 347.1 | 694.1 | 809.6 | 1190.4 | 17349.5 |
| io02 | 1712.5 | 533.8 | 345.1 | 659.0 | 779.1 | 1220.9 | 17323.4 |
| io03 | 1738.3 | 536.9 | 345.0 | 662.9 | 775.1 | 1224.9 | 17372.8 |
| io04 | 1756.5 | 537.3 | 348.8 | 665.1 | 777.1 | 1222.9 | 17586.4 |
| io05 | 1742.3 | 537.5 | 344.8 | 643.5 | 773.8 | 1226.2 | 17375.9 |
| io06 | 1710.4 | 550.7 | 345.0 | 675.7 | 799.3 | 1200.7 | 17190.3 |
| io07 | 1720.9 | 524.3 | 344.9 | 646.7 | 776.6 | 1223.4 | 17535.6 |
| io08 | 1717.1 | 534.0 | 345.2 | 659.9 | 771.3 | 1228.7 | 17388.8 |
| io09 | 1734.7 | 543.6 | 348.7 | 671.6 | 783.5 | 1216.5 | 17804.3 |
| io10 | 1738.6 | 540.3 | 344.9 | 670.9 | 795.0 | 1205.0 | 17432.0 |
| io11 | 1725.2 | 526.6 | 345.0 | 652.8 | 777.0 | 1223.0 | 17547.0 |
| io12 | 1742.7 | 519.0 | 345.1 | 645.6 | 770.6 | 1229.4 | 17526.2 |

Median standby preparation took 1.737 s in advance. Both jobs took a median 17.410 s including that preparation. The experiment measures known warm work and a configured capacity limit. It does not demonstrate a cold-start guarantee, hardware exhaustion, host-loss recovery, migration or a production SLA. The [Fleet experience](intermission.md) remains emulated.

## Separate attempt with an early Point

Virtax [can reuse a stored memory layer](https://github.com/boxd-sh/virtax/blob/v0.1.25/worker/storage/src/engine/memory.rs#L272-L289). We tried requesting a Point immediately before the background compressor's first command so the save could overlap with useful work. The SDK returned a Point with `ready=false`. About 5.5 ms later the controller logged the first background challenge. This step failed with `WrongPhase`. No reply, urgent demand or completed round was recorded. The journal does not isolate whether delivery or reading the reply failed. **Zero latency samples** from this attempt are included above.

The controller now uses a bounded read-only probe of the same guest and original report before issuing the first command. It can recheck a temporary phase conflict without repeating capture or the work request. It does not gate demand on Point readiness. The [next experiment](intermission-overlap.md) verified this guard in all 12 early Point rounds on a second host. The incomplete log is deliberately rejected by the latency verifier.

[50 original events](../results/intermission-overlap-incomplete/trial.jsonl) · [Failure summary](../results/intermission-overlap-incomplete/summary.json) · [Cleanup](../results/intermission-overlap-incomplete/inventory.json)

## Cleanup and cost

The successful batch removed 24 guest machines and 25 disks. Both final [control](../results/intermission-throughput/inventory.json) and [early Point](../results/intermission-overlap-incomplete/inventory.json) inventories were empty. One [AWS trial](../results/intermission-throughput/ec2.json) covered both attempts. An [independent recheck](../results/intermission-throughput/recheck.json) confirmed termination, IP detachment and no remaining volumes, interfaces or security groups.

The 461.421 s interval through the first verified cleanup cost an estimated **$0.027329 before credits**, including the instance, IPv4, gp3 and approximately $0.002670 for [375 additional MiB/s](https://aws.amazon.com/ebs/pricing/). The record is shared across both directories and counts once. Eligible credits were checked before and after. [Traffic counters](../results/intermission-throughput/transfer.json) cannot determine billable transfer. Final tax, transfer and credit allocation await billing.

## Reproduce on authorized hardware

Follow the [dedicated single-worker procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker) and add `--throughput` to the native `run` command. Use one NVMe-backed root volume with the storage pool on that device. Check 500 MiB/s and 3,000 IOPS against the provider before testing. The flag selects a measurement profile and never provisions a volume. Use `--overlap` only for the separate experimental Point path. The following commands restore the tested controller and guest in a disposable copy and check the original hashes.

```sh
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-balanced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-overlap/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-throughput/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-throughput/sources.txt
)
```
