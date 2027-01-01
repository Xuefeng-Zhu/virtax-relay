# Intermission · overlapping a Point with useful work

**12/12** urgent jobs with an early Point returned a verified result within 2.000 seconds. Median **0.430 s**, slowest **0.448 s**. On the same worker and disk without an early Point, **12/12** met the deadline. The background process in every round continued from 96 MiB to 384 MiB without replay.

A [separate earlier run](intermission-throughput.md) completed all 12 on-demand rounds on the first host but stopped with `WrongPhase` on the first early Point attempt before demand. The comparison below uses only the second host after a guest responsiveness check was added.

One AWS c7i.xlarge running Virtax 0.1.25 on 29 December 2026 UTC. The host ran two consecutive groups with separate seed disks imported from the same image tag. Each group used fresh disks copied from its own seed. Each guest used one vCPU and 1 GiB. The one-slot policy was enforced throughout. This experiment did not deliberately exhaust the host.

A [later four-way comparison](intermission-balanced.md) retested both paths alongside a new background filesystem implementation using a 500 ms first-result target.

## Verify offline

Python 3.11+ from the project root. The [independent verifier](../scripts/verify_intermission_native.py) checks the complete event order, stream digests, process commitments, allocation, power transitions, Point identity, device samples, summary and cleanup. See the `throughput` object in each result. The two archives refer to one host and one cost estimate. Records are unsigned. The subshell restores the historical controller and [v1 guest](../results/intermission-balanced/guest-v1.py) in a temporary copy.

```sh
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-throughput-repeat
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-overlap
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-balanced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-overlap/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-overlap/sources.txt
)
```

[Without early Point · 720 events](../results/intermission-throughput-repeat/trial.jsonl) · [Timings](../results/intermission-throughput-repeat/summary.json) · [With early Point · 816 events](../results/intermission-overlap/trial.jsonl) · [Timings](../results/intermission-overlap/summary.json) · [Uploaded hashes](../results/intermission-overlap/sources.txt)

## What changed

1. **Storage.** The [previous 12 filesystem trials](intermission-stability.md) on another instance used default gp3 settings. Median hibernation was 1.979 s and median result time was 2.200 s. Both new groups used one encrypted 80 GiB gp3 volume provisioned at 500 MiB/s and 3,000 IOPS. This is a paid increase over [the 125 MiB/s baseline](https://docs.aws.amazon.com/ebs/latest/userguide/general-purpose.html). The earlier host provides context only. The allocation is not a measurement of sustained bandwidth.
2. **Software.** In group two, the [controller](../scripts/intermission_native.py) requests `machine.capture(wait=False)` once after the background process has initialized its 192 MiB working set and before compression starts. Virtax [reuses saved memory layers](https://github.com/boxd-sh/virtax/blob/v0.1.25/worker/storage/src/engine/memory.rs#L272-L289) and [waits for layers and machine state during hibernation](https://github.com/boxd-sh/virtax/blob/v0.1.25/worker/bin/src/work.rs#L12189-L12240). This lets the pool save unchanged pages while the original process compresses its first 96 MiB. A bounded read-only probe must first recover the identical initial report. This check runs before the first compression command and is included in total time. Demand never waits for Point readiness.
3. **Same endpoint.** At the fixed 96 MiB barrier the host records demand before the admission decision. Group two checks the Point once inside the timed interval. Both groups wait for confirmed hibernation, no placement, zero assignment and safe headroom, then wake the prepared urgent guest. The guest compresses 1 MiB after demand. The timer ends only after the [controller](../scripts/intermission_native_sdk.py) has checked a new nonce, the process chain, progress, bytes and input and output digests. A new challenge after background wake verifies the original process and prior work. The early Point is never used as a substitute for hibernation or to restart that process.

## Observations

Seconds unless specified. Min, median and max refer to the interval from demand through validation. All other values are medians. Nearest-rank P95 equals the slowest sample for each group. The deadline uses unrounded nanoseconds. **Total** begins at the initial standby launch and ends when both results have passed, including advance preparation and background work. Disk staging and teardown are excluded.

| Group | ≤ 2 s | Min | Median | Max | Hibernate | Running | Host writes MiB | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No early Point | 12/12 | 0.728 | **0.762** | 0.809 | 0.528 | 0.654 | 346.6 | 16.228 |
| Early Point | 12/12 | 0.406 | **0.430** | 0.448 | 0.190 | 0.320 | 31.4 | 17.023 |

With an early Point, median hibernation was 337.7 ms shorter and the median verified result arrived 331.8 ms sooner after demand. **The trade-off was 795.2 ms longer total elapsed time.** Demand occurred at the same progress marker, 1.077 s later relative to background launch at the median. The on-demand path was faster for finishing both jobs. The early Point path was faster for first response. The median early capture request took 14.0 ms. The subsequent guest probe took another 232.6 ms at the median and observed 12 phase conflicts across all rounds. The SDK reported ready at capture return in 0/12 cases and at the first read after demand in 12/12. All 12 additional Points were verified ready before removal. That observation does not identify the exact ready time. A local pool on a single worker provides no host-loss guarantee.

The block device counters include all host I/O between readings bracketing the hibernation transition. [Linux counts completed sectors in 512-byte units](https://docs.kernel.org/block/stat.html). The counters cannot isolate VM writes or establish a reduction in total bytes written. Every handoff cleared a 1 GiB assignment. None of the 24 samples showed both physical counters moving in the expected directions. Physical reclamation cannot be attributed from these samples.

## Every round, in execution order

Milliseconds except writes in MiB. Ready is the first observation after demand. Margin is 2,000 ms minus result time. The control ran first and the Point group second. Caches, order and host load may matter. This is a small fixed-workload batch on one host, with a pre-positioned urgent process. It provides no guarantee for cold work, other applications or production tail latency.

| Arm | Capture | Ready | Writes | Hibernate | Running | Verified | Margin | Total |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| io01 | — | — | 345.19 | 573.1 | 700.5 | **809.5** | +1190.5 | 16323.4 |
| io02 | — | — | 348.88 | 521.8 | 648.9 | **754.8** | +1245.2 | 16271.5 |
| io03 | — | — | 346.44 | 535.0 | 661.7 | **765.4** | +1234.6 | 16184.5 |
| io04 | — | — | 344.48 | 495.1 | 619.9 | **727.6** | +1272.4 | 16087.9 |
| io05 | — | — | 344.61 | 509.1 | 612.4 | **747.2** | +1252.8 | 16172.0 |
| io06 | — | — | 348.76 | 550.8 | 678.0 | **783.5** | +1216.5 | 16302.2 |
| io07 | — | — | 346.78 | 536.1 | 659.0 | **768.4** | +1231.6 | 16430.6 |
| io08 | — | — | 348.82 | 546.2 | 670.4 | **779.5** | +1220.5 | 16162.9 |
| io09 | — | — | 347.07 | 521.8 | 647.4 | **750.6** | +1249.4 | 16316.1 |
| io10 | — | — | 344.87 | 534.3 | 661.5 | **769.1** | +1230.9 | 16366.2 |
| io11 | — | — | 348.66 | 510.3 | 640.2 | **751.2** | +1248.8 | 16115.1 |
| io12 | — | — | 344.72 | 519.0 | 626.3 | **758.1** | +1241.9 | 16087.1 |
| pc01 | 15.7 | yes | 31.37 | 199.5 | 332.8 | **447.6** | +1552.4 | 17094.6 |
| pc02 | 13.8 | yes | 31.04 | 200.0 | 331.6 | **443.3** | +1556.7 | 17044.8 |
| pc03 | 15.9 | yes | 31.58 | 202.1 | 329.5 | **437.4** | +1562.6 | 17007.1 |
| pc04 | 13.1 | yes | 31.50 | 199.8 | 333.9 | **445.6** | +1554.4 | 17062.5 |
| pc05 | 17.1 | yes | 31.35 | 177.6 | 308.1 | **426.7** | +1573.3 | 17057.4 |
| pc06 | 13.4 | yes | 31.11 | 177.7 | 286.8 | **414.9** | +1585.1 | 17027.6 |
| pc07 | 13.9 | yes | 30.70 | 182.5 | 312.3 | **419.1** | +1580.9 | 17010.8 |
| pc08 | 13.8 | yes | 31.39 | 180.3 | 308.8 | **410.7** | +1589.3 | 16965.0 |
| pc09 | 14.0 | yes | 31.42 | 198.2 | 327.9 | **438.5** | +1561.5 | 16976.3 |
| pc10 | 15.1 | yes | 31.34 | 200.3 | 329.0 | **433.2** | +1566.8 | 17052.1 |
| pc11 | 12.4 | yes | 31.36 | 180.5 | 311.8 | **418.7** | +1581.3 | 17018.8 |
| pc12 | 15.9 | yes | 31.36 | 177.6 | 304.1 | **405.6** | +1594.4 | 16959.8 |

## Resources and reproduction

[Host and NVMe](../results/intermission-overlap/host.txt) · [First inventory](../results/intermission-throughput-repeat/inventory.json) · [Second inventory](../results/intermission-overlap/inventory.json) · [AWS record](../results/intermission-overlap/ec2.json) · [Recheck](../results/intermission-overlap/recheck.json) · [Host traffic](../results/intermission-overlap/transfer.json)

Both inventories contained zero machines, Points and disks after cleanup. The instance terminated and the IP detached. Tag and ID checks found no remaining volumes, interfaces or security groups. The one estimate for both groups is **$0.036349 before credits** over 613.704 seconds through the first clean inventory check on AWS. This includes the instance, IPv4, volume and approximately $0.003552 for the [additional 375 MiB/s](https://aws.amazon.com/ebs/pricing/). Eligible credit balances were checked before and after. Interface counters are not billable traffic. The first host cost an estimated $0.027329. Both hosts together total $0.063678 before credits against the $0.20 cap. Final credit allocation, tax and transfer charges await settlement.

For a new, explicitly authorized native run, follow the [one-server procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker). Use one dedicated NVMe-backed gp3 root volume with the pool file on that device. Confirm 500 MiB/s and 3,000 IOPS through the provider separately. Pass `--throughput` to the first `run` invocation, inspect cleanup and repeat with `--overlap` using a new output path. These flags select measurement profiles and never change the volume. The [Fleet UI](intermission.md) remains emulated.
