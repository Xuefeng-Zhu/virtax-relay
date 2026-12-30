# Intermission · early Point and the cost of finishing both jobs

**12/12 first verified results under 500 ms.** Across 48 native Virtax runs on one AWS c7i.xlarge on 29 December 2026 UTC, the new background filesystem path with an early Point (`both`) returned the urgent result in **416.1 ms** at the median. The slowest was **437.0 ms**. All 48 background processes proved continuity at 96 MiB and finished with the same 384 MiB output digest and zero replay.

**The old penalty was offset. The Point still has a cost.** On the same machine the new combination finished both jobs 497.4 ms sooner than the original on-demand controller and 1,246.6 ms sooner than the original early Point controller. With both controllers using the new filesystem path, the Point added 560.5 ms to total time and reduced time to first result by 331.9 ms. Both on-demand groups missed 500 ms every time.

A [later 48-run comparison](intermission-paced.md) tested two progress-triggered Points against this same on-demand implementation and a further optimized control.

## Four conditions, three batches

All times in ms, measured on the worker. Columns show group medians except for counts and maximum. The nearest-rank P95 equals the maximum with 12 samples. **Before**, **First** and **After** are consecutive intervals. Total is calculated per run before taking the median.

| Background path | Early Point | ≤ 500 ms | Before | Hibernate | First | Max first | After | Total |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `base` · helper | No | 0/12 | 7,073.9 | 526.0 | 757.1 | 792.8 | 7,831.9 | 15,678.7 |
| `early` · helper | Yes | 12/12 | 8,173.7 | 191.0 | 422.1 | 445.7 | 7,838.9 | 16,428.0 |
| `direct` · SDK filesystem | No | 0/12 | 6,817.0 | 518.1 | 748.1 | 780.0 | 7,045.1 | **14,620.9** |
| `both` · SDK filesystem | Yes | **12/12** | 7,714.2 | 180.4 | **416.1** | **437.0** | 7,047.9 | 15,181.4 |

| Total completion time | Difference of medians | Median paired difference | First variant finished sooner |
| --- | ---: | ---: | ---: |
| `early` minus `base` | +749.3 | +729.3 | 0/12 |
| `both` minus `early` | −1,246.6 | −1,260.3 | 12/12 |
| `both` minus `base` | −497.4 | −466.2 | 12/12 |
| `both` minus `direct` | +560.5 | +552.2 | 0/12 |

The new Point probe observed the identical guest report in 128.1 ms at the median after capture returned, down from 230.5 ms. Faster polling encountered 39 temporary phase conflicts across 12 runs, versus 12 with the helper. Only reads were retried. In both Point groups, 0/12 captures were ready at return and 12/12 were observed ready just after demand. The capture was never substituted for the hibernated VM.

The remaining cost appears before demand. With the new transport, adding the Point increased that interval by 897.2 ms at the median. Within it, guest elapsed compression time for the first 96 MiB rose from 1,918.4 to 2,336.2 ms. The response also involves rereading and hashing the full resident input. These observations cannot attribute the extra time to a particular kernel or storage operation. After the urgent result the two paths differed by only 2.8 ms at the median.

## What was timed

The [previous test](intermission-overlap.md) found a 795.2 ms difference between **group medians for both jobs**, including preparing the urgent VM. That figure includes everything that changed between sequential groups. The capture request itself took 14.0 ms at the median. This follow-up repeats the old paths on one new host alongside two new paths. Compare `both` with `base` for the original trade-off, with `early` for the controller change, and with `direct` for the remaining cost of an early Point under the same controller.

- **Before demand** starts when the controller requests the warm urgent VM. It includes its launch and hibernation, background boot and initialization, any early Point and responsiveness probe, then 96 MiB of stream compression. Image import and disk staging precede this clock. Demand is issued at the same progress barrier every time. The controller never waits for the Point to finish before issuing demand.
- **First verified result** starts at demand, before the scheduling decision. It includes the Point status read when applicable, confirmed hibernation and assignment release, urgent wake, a fresh challenge, 1 MiB compression and validation of both digests and process evidence. The cutoff uses 500,000,000 ns on the host monotonic clock. The policy's separate placement target remains 2.5 s.
- **Total** runs from the first standby launch through the later verified result. This includes stopping urgent, waking the original background VM, proving stream continuity at 96 MiB, completing the remaining 288 MiB and checking the response. Final object deletion and independent offline replay of the compression stream are outside this interval.

## What changed

The [controller](../scripts/intermission_native.py) keeps the [guest](../results/intermission-balanced/guest-v1.py) unchanged. The urgent path already used the Virtax filesystem API in all four conditions. Initial commitments still use the original helper. The new background path replaces helper processes with [SDK file operations](../scripts/intermission_native_sdk.py) for the Point probe and all three commands, including the zero-work check on wake. It stages a nonce-specific file and renames it once without overwrite. It verifies a bounded, complete response with the expected sequence, incarnation, proof chain, progress and hashes. A lost write reply permits further reads only. A temporary phase conflict during the read-only Point probe triggers a bounded recheck. Reads wait 40 ms between polls during background compression and 10 ms for the brief checks.

Each batch uses one seed disk and a fresh pair of guests per run. Four blocks rotate the order so each variant occupies each position once per batch. The [offline verifier](../scripts/verify_intermission_native.py) checks the exact order, distinct trials, progress, independent compression digests, timing, host counters, shared records and cleanup. Pairing uses batch and block number. Median differences and the median of paired differences can differ. The 12 samples per condition share a single worker. These unsigned records establish internal consistency only. A warm synthetic workload on a one-slot policy gives no cold-start guarantee, hardware exhaustion test or production latency bound.

## Inspect the records

From the project root, Python 3.11+ suffices. The commands verify the records offline, then restore the historical controller and guest in a temporary copy for the source hash check.

```sh
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-balanced
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-balanced/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-balanced/batch1/sources.txt
)
```

| Batch | Events | Host measurements | Final inventory |
| --- | --- | --- | --- |
| 1 | [Journal](../results/intermission-balanced/batch1/trial.jsonl) | [16 runs](../results/intermission-balanced/batch1/summary.json) | [Resources](../results/intermission-balanced/batch1/inventory.json) |
| 2 | [Journal](../results/intermission-balanced/batch2/trial.jsonl) | [16 runs](../results/intermission-balanced/batch2/summary.json) | [Resources](../results/intermission-balanced/batch2/inventory.json) |
| 3 | [Journal](../results/intermission-balanced/batch3/trial.jsonl) | [16 runs](../results/intermission-balanced/batch3/summary.json) | [Resources](../results/intermission-balanced/batch3/inventory.json) |

[Host](../results/intermission-balanced/batch1/host.txt) · [Preflight 1](../results/intermission-balanced/batch1/read1.json) · [Preflight 2](../results/intermission-balanced/batch1/read2.json) · [Upload hashes](../results/intermission-balanced/batch1/sources.txt) · [EC2 and rates](../results/intermission-balanced/batch1/ec2.json) · [Traffic](../results/intermission-balanced/batch1/transfer.json) · [Termination recheck](../results/intermission-balanced/batch1/recheck.json)

For a separately authorized hardware run, follow the [dedicated worker procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker). Verify Virtax 0.1.25, a single NVMe device hosting the pool, and an 80 GiB encrypted gp3 volume at 500 MiB/s and 3,000 IOPS. Append `--balanced` to the native run command. Each invocation executes one 16-run batch. Check empty inventory before each new batch, use a new output path each time and retain incomplete attempts. The flag changes only the measurement profile. The [Fleet demo](intermission.md) remains local and emulated.

## Resource checks

The [whole-device counters](intermission-overlap.md#observations) showed median writes of 339.3 MiB for `direct` and 23.3 MiB for `both` during the measured hibernation interval. The Point can shift writes earlier. These samples include unrelated host activity and say nothing about total bytes saved. Every handoff released a 1 GiB assignment. None had aligned host-wide physical memory observations. The local pool offers no protection against worker loss.

Three empty inventories followed the removal of 96 machines, 99 independently allocated disks and 24 Points. The one host terminated and a second check found no attached address, remaining volume, interface or test security group. All three batches share one **$0.057647** pre-credit estimate over 973.297 s through the first clean AWS check. This includes compute, public IPv4 and gp3 with 375 MiB/s above baseline. Applicable credit balances were checked before and after. The interface counters cannot establish billable network usage. Final credit allocation, transfer charges and tax await settlement.
