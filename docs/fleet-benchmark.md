# Four coding jobs on one local controller

The [recorded run](../results/fleet/trial.json) reached operator review for all four jobs in **397.564 ms with one dispatch slot** and **242.384 ms with two**. Both batches produced the same passing files. Each slot holds one operation at a time. A job gives up its slot between operations and while waiting for review.

| Local emulator | First submission to all four in review | Peak occupied slots before review | Passing checks on candidate B | Resources released |
| --- | ---: | ---: | ---: | ---: |
| One slot | 397.564 ms | 1 | 34/34 | 24/24 |
| Two slots | 242.384 ms | 2 | 34/34 | 24/24 |

The observed difference was 155.180 ms in one fixed-order comparison on Apple Silicon with Python 3.13.5. Process warmup, machine load and polling can affect the difference. This measures a local controller with emulated compute. Native VM throughput, live model latency and expected speedup remain unmeasured here.

## Reproduce

From the repository root, verify the bundled JSON offline with Python 3.13 and the checked-out fixture source.

```sh
python3 -I -S scripts/verify_fleet.py
```

For a new measurement, follow the [local prerequisites](../README.md#run-locally). The first command installs dependencies and runs the focused tests, including a fresh isolated trial. The runner refuses to overwrite an existing output file.

```sh
./demo --test tests/test_fleet_trial.py
python=.venv/bin/python
if ! "$python" -I -c 'import sqlite3' 2>/dev/null; then python=.venv-sqlite/bin/python; fi
"$python" -m scripts.fleet_trial --output output/fleet.json
python3 -I -S scripts/verify_fleet.py output/fleet.json
```

## What the runner measures

1. Each batch starts an empty, private PostgreSQL database, a separate SQLite CI receiver on a Unix socket and the FastAPI application with its background dispatcher. The [runner](../scripts/fleet_trial.py) uses FastAPI's in-process TestClient and a single local operator. The tenant limit stays at two slots and each run can occupy one. There are no external credentials or model calls.
2. The monotonic timer starts immediately before the first `POST /api/jobs`. Both batches submit duration, parking fee, duration and parking fee in that order, with unique run IDs, a 300-second deadline and a two-unit effect budget per job. Dispatch can begin while submissions continue.
3. After all four acknowledgments, the client polls `GET /api/jobs`, sleeping 25 ms between responses and the next request. It records changes and stops the timer at the first response showing all four jobs in review. This includes submission and observation delays. Setup, detailed evidence reads and cancellation fall outside the interval.
4. The runner reads each job's branches, checkpoints, operations and events. It cancels all four jobs through the API and checks every machine and Point for release. Each batch ended with zero remaining emulator objects, CI acceptances, charges or reservations. Temporary stores were removed.

Each duration candidate B passed eight checks. Each parking candidate B passed nine groups including one exhaustive check of every integer minute from 0 through 1,440. The [offline verifier](../scripts/verify_fleet.py) recomputes expected source, hashes, diffs and tests from the trusted fixtures, matches each dispatch and release against the operation history, and checks resource ownership and cleanup. Peak occupancy comes from overlapping PostgreSQL event intervals, independently of client polling. The JSON lets a reader check internal consistency and rerun the workload. It carries no signature attesting to the machine or its clocks.
