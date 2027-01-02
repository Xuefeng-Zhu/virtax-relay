# Order impact analysis and repair drills

## Automatic impact review

For the disposable Docker project, run the [order monitor](../scripts/hub_order_monitor.py)
on a collector thread alongside the controller. Pass the approved local host,
the project owner's actor ID, the API service ID and a stop event.

```python
from scripts.hub_order_monitor import OrderMonitor

collector = OrderMonitor(database, actor_id, service_id, host)
collector.watch(stop)
```

The monitor discovers incompatible orders in PostgreSQL without receiving a
list of expected failures. It checks the running images, route, container
identities, generation and project permissions around each batch. Redis and
the simulated carrier must corroborate the missing shipments. A changing order
set or an active release write defers the scan. Invalid evidence or a revoked
grant stops the worker. Restart only after resolving the cause. Concurrent
scans share one event per order and writer generation. The application fix
cannot charge the same backlog to a new release on that writer.

An operator can register a read-only impact reader and a separate business writer.
Existing manual reviews still work without a reader. For example, for one disposable
Northwind project with an already provisioned Docker host, wire the controller as follows.

```python
from scripts.hub_order_impact import OrderImpact, OrderCompensation
from server.hub.operations import Compensation
from server.hub.orchestrator import Controller

def for_incident(scope, incident_id):
    if scope != host.scope:
        raise ValueError("Different project, environment or generation")
    return OrderCompensation(host, incident_id)

controller = Controller(
    database, actor_id, project_id,
    {**drivers, "compensate": Compensation(database, adapter_for=for_incident)},
    telemetry=telemetry, worker_id=worker_id, impact_reader=OrderImpact(host),
)
```

With the project compensation gate enabled, controller ticks start at most one scan
every ten seconds on a separate thread. For an open `missing_order` incident, the
reader receives the project, service, production environment, generation, revision,
incident, gate epoch and observed business IDs. No Hub transaction stays open during
the read. Return the Hub identity digest of the full request as `request_digest`,
`complete=True`, `action="reconcile_order"`, and a unique subset of the observed IDs
as `items`. Return an empty list only after checking the full set. Raise on uncertainty.
The worker discards late results if the inputs changed. An inconclusive read pauses
approval. The UI shows aggregate counts and keeps receipts and order IDs private.

The Northwind reader compares two PostgreSQL reads, Redis status and dead letters,
and the local carrier log. An incompatible v2 order needs pending status, one matching
dead letter and no dispatch attempt. A shipped order requires matching status and the
expected retry and success receipts. A missing or empty log stops the scan. This
fixture assumes a complete append-only log, an existing control shipment, and the
sample's single producer and worker. It cannot guarantee atomicity across independent
systems. A production integration needs its own authoritative history and idempotent
business operation.

Only a separate owner decision on the current scope queues a write. A changed list
replaces the review. If a queued operation loses authorization before dispatch,
the remaining items need another decision and automatic scopes need a new scan.
Before a new requeue, the adapter repeats the evidence checks and then commits the
conditional order update and ledger receipt together in PostgreSQL. A lost reply
requires a lookup by key before any untouched items can proceed. The receipt proves
requeue only. Closing requires a verified empty impact scan for the current inputs,
the original case, new orders and backlog checks on the live revision, and a merged
repair task if linked.

## Follow one project from development to incident closure

### Run the browser walkthrough

Run from the repository root as a non-root user on macOS or Linux.

- Install Git with `git init -b`, [uv](https://docs.astral.sh/uv/), Node.js 24,
  npm, OpenSSL with `req -addext` and Google Chrome. Use a graphical desktop for
  `--watch` or omit it for headless Chrome.
- Start a local Linux Docker engine (amd64 or arm64) with the containerd image
  store. Unset `DOCKER_HOST` and select a context with a local Unix socket.
  Check that `docker buildx inspect` shows the `docker` driver.
- Allow room for temporary images and an embedded PostgreSQL instance.
  Each run fetches [pinned API wheels](../server/hub_build_local.py) from PyPI.
  First use also downloads dependencies, base images, PostgreSQL and Redis.

```sh
./demo --hub-journey --watch
```

The [browser runner](../scripts/browser-hub-orders.cjs) opens Chrome and drives
the controls automatically. Let the run finish. During builds the UI can stay
on the current record for a while. Watch the terminal for `preview.opened`,
`incident.reproduced` and finally `Incident closed. 16 requeued, 18 shipped.`

The [test](../tests/hub_browser_oci.py) signs in a developer to create the task,
then opens a fresh session for the project owner. It checks 14 workflow actions,
both running image digests and the final incident status. Before each acceptance,
Chrome opens the fixed candidate through the member ticket exchange on a separate
loopback HTTPS origin. The test checks the actual Northwind Web table and
`GET /orders` response for order 1121, the shipping count, both access records
and rejection of a nonmember. A read-only test tunnel connects those two routes
to the private containers. This adds two `preview.opened` events to the browser
run. The CLI-only drill checks the preview directly.

The laboratory uses its own accounts, containers,
local Git repository and order data. It never needs a GitHub token, a Virtax key
or a production project. It closes the temporary browser and stops the containers
when the run completes.

### Inspect the event record

Use the same [local build prerequisites](hub-github.md#build-a-merged-revision)
as the merge drill, including Docker with Buildx, Git, the pinned Northwind
images and a temporary PostgreSQL server. Run from the repository root.

```sh
RELAY_HUB_TEST_JOURNEY=1 ./demo --test -s tests/hub_merge_oci.py
```

The test prints a JSON record. In a source download without Git metadata,
`head` and `changes` are both `null`. The lab still creates and checks its own
Git history for Northwind. Follow `journey.events` in sequence. Each event
names one project. Compare the two deployment IDs, commit hashes, image digests
and gateway routes. The API reports version 42 on both sides of the repair.

1. [Develop](../tests/hub_journey_oci.py) a shipped-order counter from v41.
   Check a standard order in QA and the private TLS preview. An early PR request
   must fail. Accept the candidate, then verify the delivery tree and local merge.
2. [Deploy](../tests/hub_merge_oci.py) the feature merge. The harness supplies
   this first build to the launch planner. The host stays empty until approval.
   With all six services running, the API reports one shipment.
3. [Investigate](../tests/hub_impact_oci.py) the express orders. The v42 fixture
   emits a format the worker cannot read. The controller schedules capture,
   recovery and investigation. It records intervention because this is the
   first approved deployment, with no prior release available for rollback.
   The investigation preserves 15 incompatible orders that Redis still shows
   as pending. A 16th failure invalidates the first compensation review
   without changing the captured evidence. A leased job runs the deployed
   image in a fresh local stack. It submits synthetic orders 7101–7117 twice
   and verifies 16 rejections and one standard shipment. Check that
   `incident.reproduced` precedes `repair.authorized` and both name the same
   job and observation. The repair candidate and merge must pass the same
   case. Retest the counter and accept a second task.
4. Build the actual repair merge even if the branch advances. An unauthorized
   approval must fail. Approve the new image, switch only the API and confirm a
   new express shipment succeeds. The 16 original orders still need attention.
5. Approve compensation separately. Reconcile a lost response without repeating
   the write. Verify 18 shipments, preserve the 16 dead letters and close the incident.

This run uses disposable Git branches, real image builds and local containers.
Edits and owner decisions are scripted. GitHub REST and VM operations use test
adapters. The preview check runs inside the lab. The test does not establish public
reachability, automatic production recovery or a live cloud rollout.
The [cross-host trial](#cross-host-repair-result) checks Virtax separately.

## Joint local drill

Run from the repository root with a local Docker daemon, the pinned lab images
and a Python environment with the test dependencies and temporary PostgreSQL support.

```sh
RELAY_HUB_TEST_IMPACT=1 RELAY_HUB_TEST_CUTOVER=1 RELAY_HUB_TEST_GITHUB=0 \
  ./demo --test -s tests/hub_merge_oci.py
```

The drill runs the local Git merge, OCI builds, route switch, order workload,
PostgreSQL, Redis and carrier simulation. It changes a 15-order proposal to 16,
rejects the stale approval, loses the fourth requeue response, reconciles it
before resuming, then checks all 18 shipments including two controls. Original
dead letters must remain unchanged. The drill calls the impact reader explicitly.
Controller scheduling is tested separately in `tests/test_hub_impact.py`.

Before branching, the temporary Git repository adds the [Virtax lab producer](hub-virtax.md)
to the pinned W1 source. All four builds retain this producer. The drill verifies its
digest in each running Cron container and on both sides of the switch. This prevents a
consumer from observing a Redis job before PostgreSQL commits its queued state. A crash
after commit but before publication still requires an outbox or reconciliation. The
original W1 sources and the remote repositories stay unchanged.

Inventory, recovery and investigation receipts, the proposed fix, GitHub App and PR
responses and the owner identity are test fixtures. The run cannot validate real
failover, a hosted GitHub merge, a human release decision or an external shipment.

## Standalone repair drill

```
python -m scripts.hub_repair_lab --build <trusted B02 output directory>
```

Requirements: Python 3.13, a local unix-socket Docker context, no `DOCKER_HOST`, the pinned
images already cached, and a buildx builder that can read locally loaded images. Nothing is
pulled or pushed.

### What it does

1. Reproduces the fault: 16 express orders get HTTP 200 but end up `incompatible`.
2. Repairs a temporary copy of `api.py` and demonstrates it in a clean stack.
3. Swaps only the API in the faulty stack. PostgreSQL, Redis, worker v17 and the backlog stay.
4. Compensates the 16 orders through a local Hub ledger, including rejected stale approvals and
   a simulated lost reply that is held and then reconciled.

A successful run writes `output/hub-repair-*/receipt.json`. Containers and temporary image tags
are removed afterwards. Repository samples are not modified.

### Reading the result

Dead letters are kept for forensics, so 16 remain after recovery. They are reported separately
from unresolved orders, which should be 0.

### Limitations

- All data, the carrier and the owner approval are synthetic. No human approves anything.
- This is no evidence of production readiness, cloud behavior or real shipping effects.
- The drill assumes the API runs `/app/api.py`, Redis uses the `status` hash and `dead` list,
  and the PostgreSQL image includes `nc`.
- A forced process kill can leave containers, networks or `localhost/hub-repair-*` tags behind.

## From a private investigation to a repair candidate

The [handoff drill](../scripts/hub_virtax_handoff.py) runs in the
[private two-worker lab](hub-virtax.md). It uses a synthetic failure signal,
a disposable Northwind source and a pinned local Git checkout. It expects
the lab's existing journal, stopped Docker builder, verified EFI template
and [fixture files](../scripts/hub_virtax_development.py). These private
inputs are outside the repository. To check the recorded run from a fresh
checkout, use the [offline verifier](#cross-host-repair-result).
Keep existing incident Points out of this exercise and the public console off.

1. The monitor captures an additional Point and starts a separate investigation.
   The drill checks the mounted source hashes, process markers, order 1105 in
   PostgreSQL, the Redis backlog and the clock observations. It then stops
   only the disposable writer to free one slot. The investigation must stay live.
2. Build a fresh Development Base on blank data disks. The operator queues a
   [reproduction](../server/hub/reproduction.py) on an integration VM forked
   from that Base. The clean copy receives express order 7101, standard order
   7102 and a duplicate of 7101. The failure signature includes the dead letter
   and the absence of a carrier dispatch for the incompatible order.
3. The [policy](../scripts/hub_repair_policy.py) checks current evidence, the
   repository, the exact build and the reproduced behavior. Its proof carries
   the operation ID and observation digest. Before creating the Task, Relay
   rechecks the completed audit receipt, Base manifest and version, service
   and source generations, gates and active investigation. Unattended edits
   and Preview require the same audited receipt and the Task's pinned Base
   manifest. A new recommended Base leaves existing Tasks independent.
   Older grants without a receipt require manual review.
   The Task description contains only a case digest and the incident ID.
4. One Task forks the clean Base. The editor applies one allowlisted producer
   change to the checkout. The fixture builder independently derives the same
   source tree inside the guest. QA and Preview fork the pre-edit Task Point
   separately. Each rebuilds the candidate and checks the image and behavior.
   Both orders must ship once despite the duplicate submission and a simulated
   carrier error followed by a successful retry.
5. Two authorized members must resolve the same fixed Preview. The drill stops
   at human review. It checks that no delivery, deployment, recovery or
   compensation operation was queued and removes only this batch's resources.

The operator provides the proposed replacement tuple on standard input to
`python -m scripts.hub_virtax_development handoff worker-1`. The command
accepts only the known fixture correction. It does not give the model access
to investigation memory, credentials or the running guest. It does not run
an open-ended coding agent or expose a public preview URL.

### Cross-host repair result

To check the [archived trial](../results/hub-handoff/trial.json) from a clean checkout,
run this with Python 3.12+ from the project root.

```sh
python3 -I -B -S scripts/verify_hub_trial.py
```

The archive contains a selection of the January 1 ledger observations and timestamps.
It omits host fingerprints, batch IDs, the proposal signature and setup details.
The [offline verifier](../scripts/verify_hub_trial.py) checks the file digest and
recomputes the relationships between recorded events, Point IDs, guest state and
build results. The evidence is unsigned. It cannot prove who operated the machines.

On January 1, 2027 the isolated run at `57c93f6` used two Xeon 8573C workers.
The 8-vCPU host ran the synthetic writer and later the clean Base, QA and
Preview. The 4-vCPU host ran the investigation, reproduction and Task.
The lab ran at most four guests at once. The investigation saw order 1105
as incompatible in PostgreSQL and pending in Redis. Neither observed Redis
key had an expiry. Point capture took 22.606 s. The investigation reported
its result 14.812 s after dispatch.

The original build reproduced the mismatch on order 7101. The fixed build
shipped 7101 and 7102 and left no dead letters in either verification guest.
Both builds of the candidate matched the editor's image digest. Both members
resolved the same fixed Preview. The lab reached review in 422.687 s including
source preparation and restored its starting inventory at 427.162 s. No public
ports were allocated. The original two incident Points remained intact.

Kiro supplied the constrained edit before the run. The trial exercised
the editor and the audited policy with a pinned synthetic repository.
It did not exercise a live model call during the incident, a public route,
production data repair, GitHub delivery or an actual release. The initial
launch attempt with a late stdin read stopped before allocation. Its fix
reads the approved input before SSH inventory probes.
