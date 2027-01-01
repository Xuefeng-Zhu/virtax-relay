# Intermission · priority without starting over

A long regression sweep has already checked hundreds of inputs when a shorter verification becomes urgent. With a single allocation, should it wait? Fleet compares the remaining work with the urgent start target and the cost of interrupting it. **Only an operator who opts into the duration sweep joins this policy.** Regular branch jobs, human reviews and invoice workers stay outside it.

## Try the handoff in Fleet

Use the [local prerequisites](../README.md#run-locally), start `./demo --fleet --port 8744` and open [Fleet](http://127.0.0.1:8744/#/fleet).

1. Choose **New job → Duration parser → Batch → Queue job**. This applies a bounded fix and checks 16 batches of 256 inputs. There is a one-second pacing interval between batches.
2. After the first batch, choose **Queue urgent job** and submit the two-batch check promptly. Follow the linked run. If the original sweep is already near completion, the new job waits.
3. Inspect **Scheduling history** on the original run. Look for confirmed hibernation before urgent allocation, and urgent release before automatic wake. Compare the marker, file hash and revision. The test digest covers every completed batch.
4. On another run choose **Pause**. A human pause requires **Resume**, even when the urgent job has finished. Cleanup retains both histories.

![After a simulated handoff Fleet resumes verification on the same branch](intermission-resumed.png)

[Wake and test evidence](intermission-proof.png) · [Mobile](intermission-mobile.png) · [Chrome checks](../results/intermission/browser.json)

## Use the existing CLI

From another terminal submit a batch. Open its printed URL. Keep these keys for retries and change both labels for an independent run.

```sh
batch=$(./relay run duration --priority batch --key parser-batch-001)
./relay status "$batch" --json
```

Once `intermission.completed` is between 1 and 12, run

```sh
urgent=$(./relay run duration --priority urgent --key parser-urgent-001 --wait 30)
./relay status "$urgent" --json
./relay status "$batch" --wait 60 --json
./relay logs "$batch" --json
```

The same [Fleet API](fleet.md#operator-api) accepts an optional `priority` of `batch` or `urgent` for the `duration` fixture. Omission preserves standard dispatch and existing idempotency keys. The sweep has one branch, no Point, no artifact selection and no publication. Its final status is `completed` after automatic cleanup. The status of a displaced run stays `running` with `intermission.phase=suspended`. Only an operator can release a manual `paused` hold.

## Admission and recovery

- Each tenant has **one simulated allocation** of 2 vCPU and 1,024 MiB for these jobs. A dispatch slot covers a single operation. Releasing that slot does not release the allocation. This is a policy constraint, with no claim of host exhaustion.
- The [shared decision rule](../server/intermission_policy.py) accepts only one eligible victim that covers both CPU and memory deficits. It compares the fastest sufficient natural finish with remaining start slack and the estimated sum of hibernate, wake and lost work. Equal costs prefer less surplus memory, then CPU, then stable run ID. The local lane has at most one candidate. Multi-candidate ordering is unit tested.
- The local start target is 2 seconds. Initial estimates are 500 ms for hibernate, 750 ms for wake and zero rework between completed batches. They are policy inputs. The estimate of remaining work uses the defined pacing interval. At equal or higher interruption cost Fleet waits. An urgent deadline is a target, never a guarantee.
- A displaced owner has a return preference after the intended urgent job. Waiters age into FIFO after 10 seconds. A batch can be preempted only once. A user pause, approval wait, held budget, pending external operation or uncertain placement is ineligible. A new operator hold withdraws an unsent automatic wake, including after restart. An attempted wake is reconciled first and the task returns to a human hold at the next safe boundary. Safety holds and actual deadlines take precedence over fairness.
- [PostgreSQL](../server/fleet.sql) enforces one owner per tenant in Fleet and one per workspace and pool in the [BYOC preview](cloud.md). A recorded handoff binds the run pair, branch, original allocation operation, machine and generation. Fleet persists the operation before dispatch. On restart the existing reconciler observes that intent. The emulator inventory must agree with the recorded phase before reuse. A definitive launch denial releases the reservation when no machine exists. An ambiguous launch or transition retains capacity for review. A missing response alone never licenses a second write.
- A wake checks the same branch state and reads current policy, budget and receipts. A pause does not create a shared recovery Point. The actual Python checks run on the controller over trusted duration code. The local provider stores JSON and releases simulated placement. [Tests](../tests/test_intermission.py) exercise lost replies, ownership changes, concurrent urgent requests, manual holds, current authority and failures.

## Comparison and native boundary

[Three local policies and raw data](intermission-trial.md) · [Native measurements and preflight](intermission-native.md). The native experiment uses a separate streaming compression workload, a declared one-VM policy cap, and the same decision function. Its journal is not the Fleet scheduler. It has no automatic controller restart or host-loss recovery. On the single worker, wake continued at 96 MiB while restart began at zero. In the [follow-up](intermission-standby.md), a pre-parked urgent VM entered running in 2.064 s after demand. The first verified result took 2.712 s. A [later test](intermission-stability.md) met a 2.5 s result deadline in 12/12 filesystem trials and 2/3 helper controls. The [500 MiB/s gp3 trial](intermission-throughput.md) measured 12/12 verified results within 2 s. The [second host](intermission-overlap.md) repeated that result and measured the cost of requesting a Point before compression. A [48-run follow-up](intermission-balanced.md) measured both total work and time to first result with the background job using the SDK filesystem. The [progress-triggered Point experiment](intermission-paced.md) then moved capture into the first compression command and measured two triggers against both on-demand paths. The [84 MiB experiment](intermission-window.md) uses an identical progress marker for the new on-demand and Point conditions and reports how often both goals were met together. Earlier [native coding continuity](agent-point.md) and [move measurements](egress.md) used other workloads.
