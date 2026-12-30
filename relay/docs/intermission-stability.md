# Intermission · first verified result

**12/12** urgent jobs using the Virtax filesystem API returned a validated result within 2.500 s of demand. The median was **2.200 s**. The slowest took **2.253 s**. The three interleaved controls used the earlier guest helper path and met the same deadline **2/3** times.

One AWS c7i.xlarge, one Virtax 0.1.25 worker, 29 December 2026 UTC. These are consecutive observations of one prepared workload on a single host. Cache state, ordering and host load can affect the results. There is no estimate here of a production tail latency or a service guarantee.

The [next experiment](intermission-throughput.md) uses a 2 s deadline on a different storage profile. The original numbers below remain unchanged.

## Check the result offline

Run from the project root with Python 3.11+ and no account or VM. The [verifier](../scripts/verify_intermission_native.py) reconstructs compression hashes, event order, process continuity, release, scheduling and guest replies. It checks all 15 arms, including timing misses, against the summary and teardown records. Inspect the `stability` object. The records are unsigned and cannot authenticate their origin.

```sh
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-stability

# Restore the historical controller and guest in a disposable copy.
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R scripts server requirements.txt "$work/"
  patch -s -d "$work" -p0 < results/intermission-paced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-balanced/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-overlap/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-throughput/tested-sources.patch
  patch -s -d "$work" -p0 < results/intermission-stability/tested-sources.patch
  (cd "$work" && shasum -a 256 -c -) < results/intermission-stability/sources.txt
)
```

[897 host events](../results/intermission-stability/trial.jsonl) · [All measured intervals](../results/intermission-stability/summary.json) · [Uploaded source hashes](../results/intermission-stability/sources.txt) · [Host checks](../results/intermission-stability/host.txt) · [Preflight 1](../results/intermission-stability/read1.json) · [Preflight 2](../results/intermission-stability/read2.json)

## How the time was measured

Each round starts with two fresh guest disks copied from one seed. A known 1 MiB job boots, commits its initial state at zero processed bytes and hibernates. A background job processes 96 MiB of a 384 MiB compression stream. Urgent demand arrives at that barrier. Only one 1 vCPU, 1 GiB guest can occupy the configured slot. This is a controller limit. The experiment never tried to exhaust the host.

The host starts a monotonic clock at demand, before the policy decision. It waits for the background VM to hibernate and for its assignment to clear. It then wakes the urgent guest, checks placement, issues a fresh challenge and validates the reply. **Running** ends at the observed machine transition. **Result** ends after the challenge, process identity, preimage, sequence, work, byte count, input and compressed output hashes have all passed. The urgent input is prepared in advance. Urgent compression begins after demand. In every round the background process resumed at 96 MiB and finished at 384 MiB with the same final digest and no replay.

The [previous trial](intermission-standby.md) took 2.064 s to reach running and 2.712 s through validation. This trial uses the same [guest](../results/intermission-balanced/guest-v1.py). Controls launch Python helpers for the request and status. The [new transport](../scripts/intermission_native_sdk.py) stages a nonce-specific file through `fs.write`, publishes it by `fs.rename` with overwrite disabled and reads a bounded `fs.read` stream. It checks the file type, size and final byte count. An ambiguous delivery triggers reads only. Both paths check the known urgent output before stopping the clock.

## Measured intervals

Seconds from demand. P95 uses nearest rank and equals the maximum at these sample sizes. The deadline comparison uses unrounded nanoseconds. No filesystem trial exceeded the deadline.

| Path | Result ≤ 2.5 s | Min | Median | P95 | Max | Median running |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SDK filesystem | 12/12 | 2.175 | 2.200 | 2.253 | 2.253 | 2.069 |
| Exec control | 2/3 | 2.473 | 2.474 | 2.599 | 2.599 | 2.072 |

Median time from running to verified result was **131.2 ms** for filesystem and **425.4 ms** for exec. The intervals include post-wake checks, mailbox delivery, scheduling, compression, observation and validation. Guest compression alone took medians of 44.2 and 42.9 ms respectively.

Each block starts with one control followed by four filesystem trials. Times below are seconds except the deadline margin in milliseconds. Preparation precedes demand. Hibernate is the background transition. Total includes standby preparation through completion of both jobs, excluding disk staging and teardown.

| Run | Prepare | Hibernate | Running | Running to result | Result | Margin ms | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| control01 | 2.086 | 1.960 | 2.072 | 0.401 | **2.473** | +27.0 | 19.583 |
| fast01 | 2.037 | 1.979 | 2.068 | 0.133 | **2.201** | +299.3 | 19.058 |
| fast02 | 2.053 | 2.032 | 2.126 | 0.127 | **2.253** | +246.8 | 19.171 |
| fast03 | 2.028 | 1.982 | 2.073 | 0.135 | **2.208** | +292.3 | 19.108 |
| fast04 | 2.022 | 1.998 | 2.092 | 0.130 | **2.222** | +278.1 | 19.128 |
| control02 | 2.042 | 1.993 | 2.083 | 0.516 | **2.599** | -98.6 | 19.518 |
| fast05 | 2.027 | 1.971 | 2.061 | 0.145 | **2.206** | +293.6 | 19.000 |
| fast06 | 2.022 | 1.980 | 2.070 | 0.128 | **2.199** | +301.5 | 19.087 |
| fast07 | 2.213 | 1.970 | 2.062 | 0.136 | **2.199** | +301.5 | 19.219 |
| fast08 | 2.087 | 1.980 | 2.070 | 0.128 | **2.198** | +302.1 | 19.172 |
| control03 | 2.316 | 1.959 | 2.048 | 0.425 | **2.474** | +26.3 | 19.832 |
| fast09 | 2.019 | 1.969 | 2.060 | 0.128 | **2.189** | +311.3 | 19.045 |
| fast10 | 2.030 | 1.984 | 2.076 | 0.151 | **2.226** | +273.5 | 19.033 |
| fast11 | 2.023 | 1.957 | 2.047 | 0.140 | **2.187** | +312.9 | 19.013 |
| fast12 | 2.060 | 1.954 | 2.045 | 0.130 | **2.175** | +325.1 | 19.085 |

## Scope and cleanup

All 15 background releases cleared a 1 GiB assignment. Linux available memory rose in every case, while the Virtax host-wide `memory_in_use` counter stayed flat. Host counters alone cannot attribute physical reclamation to a specific VM. This single-host trial does not measure arbitrary cold work, automatic host-loss recovery, migration, shared storage or source drain. The [Fleet demonstration](intermission.md) is emulated.

The host removed 30 guest machines and 31 disks. The final [Virtax inventory](../results/intermission-stability/inventory.json) was empty. The [AWS record](../results/intermission-stability/ec2.json) and [second check](../results/intermission-stability/recheck.json) show termination, IPv4 detachment and no remaining trial volumes, network interfaces or security groups. Through the first complete inventory check, 495.654 s of instance, IPv4 and 80 GiB gp3 usage cost an estimated **$0.026488 before credits**. Eligible credits were confirmed before and after. [Host traffic counters](../results/intermission-stability/transfer.json) are not a transfer bill. Final credits, tax and transfer charges await settlement.

To rerun on a separately authorized, empty, disposable one-server host, follow the [native procedure](intermission-native.md#run-the-current-harness-on-an-authorized-worker) with `--stability` on the `run` command. This mode replaces the six-arm comparison for that invocation. It performs three blocks of one exec control followed by four filesystem trials, with at most one guest placed. No infrastructure is created by the offline verification command.
