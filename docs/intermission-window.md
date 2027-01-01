# Intermission · a Point at 84 MiB

**The 42 ms total-time penalty disappeared in this trial.** On 29 December 2026 UTC, one AWS c7i.xlarge running Virtax 0.1.25 completed three batches of 16 native runs. Requesting a Point at the 84 MiB marker gave a first verified result in **404.4 ms** at the median, **436.0 ms** at worst. In **12/12** matched blocks this path met the 500 ms deadline and finished both jobs sooner than either on-demand control.

Median total time fell by **186.7 ms** against the previous on-demand implementation rerun here and by **60.0 ms** against the current one. The closest win against the current control was **5.4 ms**. The 82 MiB trigger had the lowest median total, but took 24.7 ms longer than the current control in batch 3, block 2. Both triggers met the first-result target in every attempt.

Times in milliseconds. Durations are medians except for the slowest first result. Negative differences favor the Point. Batch differences subtract each batch’s control median. The median of individual paired differences answers a separate question.

| Condition | ≤ 500 ms | First verified | Slowest first | Hibernate | Before demand | After first | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `meter` | 0/12 | 771.7 | 848.8 | 517.1 | 7,522.1 | 8,037.8 | 16,336.4 |
| `plain` | 0/12 | 760.1 | 786.5 | 515.3 | 7,493.7 | 7,945.1 | 16,209.7 |
| `near` | 12/12 | 402.9 | 426.1 | 151.2 | 7,758.3 | 7,938.2 | 16,106.4 |
| `edge` | 12/12 | 404.4 | 436.0 | 149.2 | 7,769.2 | 7,948.9 | 16,149.7 |

| Total vs control | Δ medians | Median paired Δ | Joint wins | Batch 1 Δ | Batch 2 Δ | Batch 3 Δ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `edge` vs `meter` | -186.7 | -201.6 | 12/12 | -263.1 | -213.3 | -172.9 |
| `edge` vs `plain` | -60.0 | -69.9 | 12/12 | -185.9 | -21.8 | -37.6 |
| `near` vs `meter` | -230.0 | -214.1 | 12/12 | -191.1 | -319.7 | -180.5 |
| `near` vs `plain` | -103.3 | -107.0 | 11/12 | -113.9 | -128.2 | -45.2 |

## Where the time went

Against the same 84 MiB control, hibernation fell from **515.3 to 149.2 ms** at the median. The host device recorded 338.4 and 17.2 MiB of median writes respectively during those transitions. The counters include other host writes and exclude work already done before demand. They cannot show total storage savings.

For additive accounting, use **mean paired changes** across all 12 blocks. The 84 MiB Point cost 263.1 ms before demand, saved 351.2 ms from demand to the first verified result and added 1.7 ms afterward. The mean net saving was 86.3 ms before rounding. Medians need not add up.

All 24 capture requests returned before the Point was ready. At the first check after demand all 24 reported ready. Capture replies preceded demand by a median 534.5 ms at 84 MiB and 567.9 ms at 82 MiB. The exact instant of readiness is unknown.

## What the comparisons mean

The [previous series](intermission-paced.md) found a **42.2 ms** difference between median totals for a 72 MiB Point and its fastest on-demand control. This experiment reruns that control, `meter`, on the same host as the new design. The second control, `plain`, uses the new code at the exact same 84 MiB marker as `edge`. It separates the cost of requesting and observing a Point from the other changes. Comparing with `meter` measures all changes together. The old 72 MiB arm ran on another host and is excluded from these differences.

| Condition | Background marker | Point request | Guest and polling |
| --- | ---: | --- | --- |
| `meter` | 64 MiB | None | [Archived V2](../results/intermission-paced/guest-v2.py) and previous schedule |
| `plain` | 84 MiB | None | [V3](../scripts/intermission_native_guest.py) |
| `near` | 82 MiB | At marker | V3, secondary trigger |
| `edge` | 84 MiB | At marker | V3, primary trigger |

V3 sends four 256 KiB views of each background block through the same streaming zlib encoder. There is one final flush. Both guests retain the full 192 MiB input, read its digest after receiving the challenge and compress all 384 MiB. V3 skips Python site startup, checks for guest commands every 2 ms while idle and spaces host reads farther apart during long computations. Polling tightens near progress and completion. These changes were tested together.

The [controller](../scripts/intermission_native.py) accepts one atomic marker bound to the machine, trial, incarnation, sequence, nonce, input digest and expected progress. The [adapter](../scripts/intermission_native_sdk.py) requests an asynchronous Point while the process continues. A marker identifies when to request capture. Virtax can capture later. The controller never waits for readiness to declare urgent demand. Hibernation and wake keep the latest progress on the original VM. No rollback to the earlier Point occurs.

## Two clocks

- **First verified result** runs from the urgent request after a complete 96 MiB reply and occupied-slot reading, before the policy decision. It includes the Point query where applicable, hibernation, confirmation of empty placement and zero assigned memory, urgent wake, a fresh challenge, 1 MiB of compression and host validation against the expected output. The 500 ms target uses unrounded host monotonic timestamps. Placement has its own 2.5 s target.
- **Total time** runs from the standby VM creation request through the later result. It includes standby preparation, both boots, capture on the measured path, the urgent job, background wake, a fresh full-memory challenge at 96 MiB and the remaining 288 MiB. It excludes image import, disk staging, final object removal and offline verification.

Three batches each contain four blocks. Each block includes all four variants on fresh disks. Each variant takes each position once per batch. Pairs match by batch and block. A joint win requires **both** a result within 500 ms and a strictly faster total in the same pair. The sample is small and shares one worker. It tests a prepared urgent VM and a predictable demand barrier under a single-slot policy. It cannot predict a cold launch, an unexpected arrival or a production deadline. The one-node pool does not show durability after worker loss.

## Verify offline

From the project root with Python 3.11+ run

```sh
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-window
shasum -a 256 -c results/intermission-window/batch1/sources.txt
```

The [verifier](../scripts/verify_intermission_native.py) regenerates the input and output streams, checks the event order and side records and derives all four summaries under `window`. See `total_including_standby_vs` for the differences in medians, median of paired differences and `simultaneous_wins`. The journals are unsigned.

| Batch | Raw events | Controller output | Final Virtax inventory |
| --- | --- | --- | --- |
| 1 | [Journal](../results/intermission-window/batch1/trial.jsonl) | [16 runs](../results/intermission-window/batch1/summary.json) | [Resources](../results/intermission-window/batch1/inventory.json) |
| 2 | [Journal](../results/intermission-window/batch2/trial.jsonl) | [16 runs](../results/intermission-window/batch2/summary.json) | [Resources](../results/intermission-window/batch2/inventory.json) |
| 3 | [Journal](../results/intermission-window/batch3/trial.jsonl) | [16 runs](../results/intermission-window/batch3/summary.json) | [Resources](../results/intermission-window/batch3/inventory.json) |

[Host](../results/intermission-window/batch1/host.txt) · [Preflight 1](../results/intermission-window/batch1/read1.json) · [Preflight 2](../results/intermission-window/batch1/read2.json) · [Upload hashes](../results/intermission-window/batch1/sources.txt) · [EC2 and rates](../results/intermission-window/batch1/ec2.json) · [Traffic](../results/intermission-window/batch1/transfer.json) · [Termination recheck](../results/intermission-window/batch1/recheck.json)

For a separately authorized native rerun, use the [dedicated worker procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker) with Virtax 0.1.25. Match the single encrypted 80 GiB gp3 disk, 500 MiB/s and 3,000 IOPS. Preserve the relative paths in the source manifest. Append `--window` to the run command. Each invocation runs one 16-arm batch. Save each journal separately and confirm an empty inventory before continuing. Keep any incomplete attempt. The command does not provision the worker.

## Continuity and cleanup

All 48 background processes retained their incarnation and proof chain across wake. The input, unflushed prefix and final digests matched. No run repeated its first 96 MiB. Each release cleared a 1 GiB assignment. No observation established a matching physical memory drop. The controller enforced a one-VM policy without attempting a physical capacity refusal. This experiment is separate from the [Fleet emulator](intermission.md).

The three empty inventories follow removal of 96 machines, 99 independently allocated disks and 24 Points. The AWS recheck confirmed the instance terminated, its public IP detached, and zero remaining test volumes, network interfaces, security groups, tagged addresses and key pairs. The **$0.060554** gross estimate counts this host once over 1,022.379 seconds through the first clean check. It includes compute, IPv4, gp3 storage and 375 MiB/s of additional throughput. Eligible credits were checked before and after. Final transfer charges, taxes and credit allocation await billing.
