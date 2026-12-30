# One allocation, two priorities

In the [local trial](../results/intermission/trial.json), FIFO kept urgent work waiting for the long job to finish. Cancelling the long job admitted urgent work early but discarded **768 completed checks**. Hibernation also admitted urgent work early, then continued at check batch 4 with the original run, machine, marker and file. Publication stayed revoked.

| Local emulator policy | When urgent work could reserve capacity | Long job after urgent work | Sweep checks executed |
| --- | --- | --- | ---: |
| FIFO | After the original job released its allocation | Already finished | 4,608 |
| Kill and restart | After cancellation and confirmed removal | New run from batch 1 | 5,376 |
| Hibernate and resume | After confirmed hibernation | Original run from batch 4 | 4,608 |

### Recorded elapsed times

| Policy | Urgent queued to first dispatch | Urgent queued to completion | Both jobs from first enqueue |
| --- | ---: | ---: | ---: |
| FIFO | 13,929.967 ms | 15,075.312 ms | 17,361.829 ms |
| Cancel and restart | 33.686 ms | 1,173.553 ms | 19,629.769 ms |
| Hibernate and resume | 23.613 ms | 1,156.856 ms | 16,495.074 ms |

These are single observations of **paced local checks**. An earlier dispatch is expected when the scheduler can yield between batches. The 10 ms gap between the two interruption paths cannot predict their relative performance on real hardware. For a short remaining sweep Fleet waits when the estimated transition cost is as large as the wait. [Policy and limits](intermission.md)

## Check the saved comparison

Run this separate [offline verifier](../scripts/verify_intermission.py) from the Relay directory. It prints the measured times in milliseconds for each policy. It imports the trusted duration fixture and never executes recorded source.

```sh
python3 -I -S scripts/verify_intermission.py
```

All three urgent timings start at the urgent job's PostgreSQL `queued` event. They end at the allocation reservation, the first dispatch of the start operation and the terminal completion event after cleanup, respectively. `all_jobs_ms` spans the first batch submission event through the last terminal event. The global event sequence orders handoffs. HTTP request and polling times use a separate monotonic clock.

## Run it again

Follow the [local prerequisites](../README.md#run-locally). The first command prepares dependencies and runs the saved-record tests. Use a new output filename for each measurement.

```sh
./demo --test tests/test_intermission_trial.py
python=.venv/bin/python
if ! "$python" -I -c 'import sqlite3' 2>/dev/null; then python=.venv-sqlite/bin/python; fi
"$python" -m scripts.intermission_trial --output output/intermission.json
python3 -I -S scripts/verify_intermission.py output/intermission.json
```

The [runner](../scripts/intermission_trial.py) uses FastAPI's in-process client against the Fleet endpoints. Each policy starts with private PostgreSQL storage, a separate synthetic receiver on a Unix socket and a real background dispatcher. Each case allows 80 seconds for the job sequence. No provider credentials or model calls are needed.

1. One tenant has one modeled allocation of 2 vCPUs and 1,024 MiB. A single dispatch slot is available for short operations. The allocation stays occupied between those operations. Releasing the dispatcher alone cannot admit the urgent job.
2. Both priorities apply the same patch to the synthetic duration parser. The long job checks 16 batches of 256 generated inputs. The urgent job checks two. The scheduler paces successive batches at one-second intervals. The eight small patch tests are separate from the sweep counts.
3. After observing three long-job batches, the operator revokes publication and queues urgent work. Preemption is disabled for both controls. The kill control uses Fleet cancellation and verified removal, then submits an identical fresh run after urgent dispatch. It revokes the new run separately. The resume arm leaves the decision to Fleet.
4. The verifier recomputes the expected file, tests and chained batch digests. It joins dispatches to operations, checks capacity release before admission, and compares API snapshots with the emulator's stored object during interruption. The wake observation must carry the same marker, file hash and generation with policy version 2 still denied. Every arm ends with zero charges, holds, receipts, receiver acceptances and remaining emulator objects.

This is one fixed-order observation per policy. Polling, the one-second pacing interval, the scheduler's wake timer and host load affect timings. The shorter elapsed time of any single run cannot establish a typical speedup. The emulator retains JSON state and clears its worker binding on hibernation. The test does not measure physical memory reclamation, native VM latency or actual process death. These unsigned records support consistency checks only. No publication request was attempted in this trial.
