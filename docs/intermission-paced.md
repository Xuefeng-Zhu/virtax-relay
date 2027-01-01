# Intermission · requesting a Point during compression

**24/24 first verified results under 500 ms.** On 29 December 2026 UTC, one AWS c7i.xlarge running Virtax 0.1.25 completed 48 runs in three interleaved batches. The Point requested after the 72 MiB marker gave the lowest median time to first result, **393.9 ms**, and the lowest median total time among the conditions that met the deadline, **15.135 s**. The slowest first result in that group took **416.3 ms**.

The [next experiment](intermission-window.md) reruns this series’ faster on-demand control and adds a second on-demand control at the exact same 84 MiB marker as the primary Point condition.

## Did the earlier penalty go away?

**Relative to the previous on-demand implementation, yes.** In all 12 matched pairs the 72 MiB path finished both jobs sooner. The difference between medians was **−252.0 ms**. The 64 MiB trigger also won all 12 pairs. The baseline was rerun on this host. The [previous machine](intermission-balanced.md) had different absolute timings.

**The updated on-demand control still finished both jobs fastest.** The 72 MiB path spent an extra **42.2 ms** in total at the median compared with that control and delivered the urgent result **335.0 ms sooner**. The two groups differ in marker position as well as Point capture. The stricter comparison at the **same 64 MiB marker** shows a 95.1 ms total penalty and a 327.9 ms faster first result. Neither on-demand control met 500 ms in any round.

Times in ms. Each row has 12 samples. All timing columns show group medians except the maximum, which also equals the nearest-rank P95 at this sample size.

| Background path | ≤ 500 ms | Before demand | Hibernate | First verified | Max first | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous on-demand (`direct`) | 0/12 | 7,163.2 | 533.0 | 771.1 | 807.4 | 15,387.0 |
| Updated on-demand (`meter`) | 0/12 | 6,964.3 | 501.0 | 728.9 | 815.1 | **15,092.8** |
| 64 MiB Point (`mid`) | 12/12 | 7,341.0 | 158.7 | 401.0 | 408.6 | 15,187.9 |
| 72 MiB Point (`late`) | 12/12 | 7,292.9 | **155.5** | **393.9** | 416.3 | 15,135.0 |

| Total elapsed time | Difference of medians | Median paired difference | First path finished sooner |
| --- | ---: | ---: | ---: |
| `meter` minus `direct` | −294.2 | −273.2 | 12/12 |
| `mid` minus `direct` | −199.0 | −227.8 | 12/12 |
| `mid` minus `meter` | +95.1 | +78.1 | 2/12 |
| `late` minus `direct` | −252.0 | −245.2 | 12/12 |
| `late` minus `meter` | +42.2 | +38.7 | 2/12 |

The 72 MiB path finished sooner than the 64 MiB path in 8/12 pairs. Its capture response preceded demand by 829.8 ms at the median, compared with 1,031.8 ms for the 64 MiB path. No Point was ready when capture returned. All 24 were observed ready at their first check after demand and verified before removal. The exact time of readiness is unknown. The workload has a predictable demand barrier. These observations do not predict performance when urgent arrivals are unannounced.

## What changed

In the [previous experiment](intermission-balanced.md), taking a Point before the background task's first command added **560.5 ms** to median total time compared with the filesystem control. The gap was concentrated between job launch and the 96 MiB barrier. These new runs test whether touching fewer pages after capture can help. They do not isolate page faults or prove a particular storage mechanism.

The [controller](../scripts/intermission_native.py) runs four conditions. The `direct` control runs the [v1 guest](../results/intermission-balanced/guest-v1.py). The [v2 guest](../results/intermission-paced/guest-v2.py) still reads and hashes all 192 MiB of immutable input once per challenge. For the first command only, it does so **after receiving the fresh nonce and before compressing**, instead of just before returning the answer. The final reply still binds that digest to the current nonce, proof chain and newly compressed output. This changes the time of the first input observation. It is appropriate for this immutable fixture. A mutable input would need a different consistency protocol.

| Condition | Startup and first command | Point |
| --- | --- | --- |
| `direct` | Prior filesystem control with original guest and initial helper reads | None |
| `meter` | New filesystem startup, input hash first, 64 MiB progress report | None |
| `mid` | Same as `meter` | Requested after observing 64 MiB |
| `late` | Same as `meter` except the progress report is at 72 MiB | Requested after observing 72 MiB |

All four paths use filesystem commands and the same fixed input, one streaming zlib encoder, a single vCPU and 1 GiB per VM. For the three updated paths, [SDK reads](../scripts/intermission_native_sdk.py) replace the remaining startup helpers. The controller checks placement every 20 ms during boot and polls power transitions at 5 ms intervals initially. Comparing `mid` and `meter` isolates the added Point path including its status check. Comparing either Point path with `direct` includes startup and protocol changes.

The guest atomically publishes a progress marker and continues immediately. The controller checks trial, incarnation, sequence, nonce, input digest and exact byte milestone before requesting one asynchronous capture. The milestone is a trigger, not a measurement of the precise instruction stored by Virtax. Duplicate reads do not trigger a second capture. An invalid or missing marker aborts the trial. A transient phase conflict while reading after capture allows another read. No command or capture is resent.

## Clocks and limits

- **First result** starts after the complete 96 MiB reply and occupied-slot observation, before the admission decision. The controller never waits for a ready Point to start this clock. The timed path includes the Point lookup where applicable, hibernation, observed empty placement and zero assignment, urgent wake, a new challenge, 1 MiB compression and validation of the reply. The threshold is 500,000,000 ns on the host monotonic clock. Time to running alone uses the separate 2.5 s policy target.
- **Total** starts at the standby VM create request and ends at the later verified result. It counts both boots, standby preparation, all Point work on the path, urgent completion, wake of the original background process, a new zero-work proof with a full memory read at 96 MiB and completion of the remaining 288 MiB. Image import, disk staging, final object teardown and offline re-verification are excluded. The earlier Point is never used to roll back progress.
- The same worker runs three batches with four blocks each. Every condition occupies each position once per batch. Pairs match by batch and block. Conditions use fresh disks copied from one seed per batch. The samples are correlated and small. A single-node pool does not establish host-loss durability. This is a prepared synthetic job under a one-VM admission policy, separate from the [local Fleet emulator](intermission.md). It establishes no cold-start or production latency guarantee.

## Offline verification

Python 3.11+ from the project root. The [independent verifier](../scripts/verify_intermission_native.py) recomputes both streams, matches the marker and capture to the right command, checks host timing and cleanup, and reports group and paired differences under `paced`. The journals are unsigned. The [historical patch](../results/intermission-paced/tested-sources.patch) restores the tested controller and v2 guest in a temporary copy. The original upload also included the v1 guest.

```sh
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-paced
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  mkdir -p "$work/results/intermission-balanced"
  cp results/intermission-balanced/guest-v1.py "$work/results/intermission-balanced/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-paced/batch1/sources.txt
)
```

| Batch | Events | Controller results | Final inventory |
| --- | --- | --- | --- |
| 1 | [Journal](../results/intermission-paced/batch1/trial.jsonl) | [16 runs](../results/intermission-paced/batch1/summary.json) | [Resources](../results/intermission-paced/batch1/inventory.json) |
| 2 | [Journal](../results/intermission-paced/batch2/trial.jsonl) | [16 runs](../results/intermission-paced/batch2/summary.json) | [Resources](../results/intermission-paced/batch2/inventory.json) |
| 3 | [Journal](../results/intermission-paced/batch3/trial.jsonl) | [16 runs](../results/intermission-paced/batch3/summary.json) | [Resources](../results/intermission-paced/batch3/inventory.json) |

[Host](../results/intermission-paced/batch1/host.txt) · [Preflight 1](../results/intermission-paced/batch1/read1.json) · [Preflight 2](../results/intermission-paced/batch1/read2.json) · [Upload hashes](../results/intermission-paced/batch1/sources.txt) · [EC2 and rates](../results/intermission-paced/batch1/ec2.json) · [Traffic](../results/intermission-paced/batch1/transfer.json) · [Termination recheck](../results/intermission-paced/batch1/recheck.json)

For a separately authorized native reproduction, follow the [dedicated worker procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker). Verify Virtax 0.1.25 and one encrypted 80 GiB gp3 device with the pool on it, provisioned at 500 MiB/s and 3,000 IOPS. Keep all three guest files at the paths listed in the worker procedure. The current harness loads all three at startup and selects v1 and v2 for this profile. Append `--paced` to the native run command. One invocation runs 16 arms. Check empty inventory between batches, use a fresh output path and preserve incomplete attempts. This flag does not provision infrastructure.

## Continuity, resources and cost

All 48 runs retained the same background process within each run, verified the completed 96 MiB after wake and finished the 384 MiB stream without replay. The input and output digests match across conditions. Each urgent result required fresh work after demand. Every handoff cleared a 1 GiB assignment. No sample provided aligned physical memory observations. The [whole-device write counters](intermission-overlap.md#observations) covered all host writes during hibernation. Their medians were 342.0 MiB for `meter` and 21.2 MiB for `late`. Capture shifts work earlier and these counters cannot establish total bytes saved.

The three inventories were empty after removal of 96 machines, 99 independently allocated disks and 24 Points. One terminated instance, an unbound public address and zero remaining test network interfaces, volumes and security groups were verified twice. The **$0.057313** gross estimate counts the host once over 967.656 seconds through the first clean AWS check. It includes compute, public IPv4, gp3 storage and 375 MiB/s of additional throughput. Eligible credit coverage was checked before and after. Traffic counters are not billing data. Final transfer, tax and credit allocation await settlement.
