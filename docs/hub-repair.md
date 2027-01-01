# Order impact analysis and repair drills

## Automatic impact review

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

## Joint local drill

Run from the repository root with a local Docker daemon, the pinned lab images
and a Python environment with the test dependencies and temporary PostgreSQL support.

```sh
RELAY_HUB_TEST_IMPACT=1 RELAY_HUB_TEST_CUTOVER=1 RELAY_HUB_TEST_GITHUB=0 \
  .venv-sqlite/bin/python -B -m pytest -q -s tests/hub_merge_oci.py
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
