# Intermission in Fleet on a private worker

The native Intermission connector admits **one fixed compression experiment** on a dedicated Virtax 0.1.25 one-server installation. It uses the [same admission rule](../server/intermission_policy.py) and [native controller](../scripts/intermission_native.py) as the original comparison. Normal Fleet jobs still use the local emulator. A two-worker recovery cluster is a separate installation with a different topology.

## What the owner grants

The host preflights an empty installation. One click authorizes the fixed `hibernate_wake` arm, including image import, two disposable guest VMs, their disks and cleanup. The background guest compresses 384 MiB. At 96 MiB, an urgent 1 MiB job arrives automatically. If policy permits, the controller hibernates the batch guest, verifies that its assignment cleared, launches the urgent guest cold, checks its digest, stops it and wakes the batch guest. A fresh challenge checks its process, memory and progress before finishing the stream. Neither guest receives provider credentials.

The one-slot limit is a scheduling policy. Releasing a 1 GiB assignment does not measure physical memory reclaimed. The archived [early Point results](intermission-window.md) used a prepared urgent guest and different timing settings. They do not predict this arm's latency. Event times start at admission. Urgent placement and result times start at demand. Total time runs from the first background launch request to the last result, excluding image setup and final cleanup.

## Run on a prepared, authorized host

Use exclusive access to a disposable installation, a trusted single-user browser machine and a verified SSH destination. Follow the [one-server prerequisites and image scope](intermission-native.md#run-the-current-harness-on-an-authorized-worker), including the pinned Python environment, private controller proof, locally assigned private address, nonsecret installation ID and matching workload files. Set a separate infrastructure teardown deadline. The service never provisions or terminates infrastructure.

On the worker, from the repository root, run

```sh
umask 077
python -B -m scripts.intermission_native preflight
python -B -m scripts.priority_service --confirm-installation "$RELAY_ONE_SERVER_ID"
```

The service binds only `.local/priority/fleet.sock`. On the browser machine, set `WORKER` to the already verified SSH destination and `REMOTE_RELAY` to the absolute path of its Relay checkout. Use a short local socket path.

```sh
umask 077
mkdir -p .local
mkdir -m 700 .local/byoc-priority
ssh -N -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ExitOnForwardFailure=yes \
  -L "$PWD/.local/byoc-priority/link.sock:$REMOTE_RELAY/.local/priority/fleet.sock" "$WORKER"
```

In a separate local terminal, with dependencies installed and the Fleet port free, run

```sh
npm --prefix web run build
python -B -m scripts.fleet_links --enable priority --port 8744
```

Open [Fleet](http://127.0.0.1:8744/#/compute), check the worker details and review the grant before submitting. Only the owner link can submit the fixed task. Everyone with access to the trusted local browser machine can act as that owner. The service checks worker inventory again before allocation. Leaving the page or losing the tunnel does not cancel an accepted job.

## Reconciliation and cleanup

The host durably records one intent before dispatch. The same idempotency key reads the existing run. A conflicting submission is refused. The five-minute execution limit allows additional time for cleanup. SDK calls reconcile ambiguous outcomes under the original native harness rules. Completion requires continuity, zero replay and verified guest cleanup.

If the service restarts, it reads its terminal record or blocks for review. It never repeats an incomplete run. Retain `.local/priority` for this installation. The private `owner.json` records the exact SDK ownership label before the first allocation. Review any unresolved operation using that label, provider IDs and the authorized inventory. Do not resubmit or delete unrelated resources. Confirm empty machine, Point, writable and frozen disk inventories independently before infrastructure teardown. The service lock coordinates this checkout only.

The local [test suite](../tests/test_priority_service.py) uses SDK doubles, a smaller deterministic compressor and real private Unix sockets. It exercises the HTTP listener, admission races, dropped replies, restart behavior and cleanup failures. It does not certify this new bridge on a live worker.
