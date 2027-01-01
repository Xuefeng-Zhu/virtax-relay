# Recovery and release policy

Run the [local PostgreSQL and Redis drill](hub-protection.md) first and pass its completed
directory. The simulator reads its original receipts, creates a private output directory and
never starts a container or opens a network connection.

```sh
.venv-sqlite/bin/python -B -m scripts.hub_recovery --protection "$PROTECTION_OUTPUT"
.venv-sqlite/bin/python -B -m pytest -q tests/test_hub_recovery.py
```

The script models separate controller and destination records with file locks and atomic
replacement. Its Atlas route, storage, queue and external writer are synthetic. The PostgreSQL
and Redis observations come from a previous local process drill. Live failover, independent
physical placement, actual production traffic and real approvals remain unverified.

## Single writer during a partition

Run the [fencing trial](../scripts/hub_fence_lab.py) with the same local protection receipts.
It uses six disposable containers on three internal networks, with no published ports.

```sh
.venv-sqlite/bin/python -B -m scripts.hub_fence_lab --protection "$PROTECTION_OUTPUT"
.venv-sqlite/bin/python -B -m pytest -q tests/test_hub_data_fence.py tests/test_hub_destinations.py
```

Each writer has its own identity and no database credentials. Only the controller and
[gateway](../scripts/hub_fence_peer.py) can reach the private database network. The gateway
derives host and generation from the assigned identity. It holds a shared PostgreSQL row lock
through each request. Closing the route waits for calls already admitted. A separate
[transaction or Redis script](../server/hub/data_fence.py) checks ownership at the point
of each mutation. The local delivery sink has a separate ledger in the same PostgreSQL
instance. The route probe makes a live HTTP request to the selected application peer.

[Destinations](../server/hub/destinations.py) closes ingress first and opens it last.
The controller checks each witness and requires no active writer before dispatch. A
partially promoted set cannot open ingress. If the controller loses its reply after
dispatch, the journal allows readback only. Repeating a rejected operation cannot
authorize another takeover.

Check `events.jsonl` and `summary.json` from the printed output directory.

1. With only the old writer disconnected from the control network, 103 must still
   reach all four destinations. This proves the data path is independently usable.
2. Disconnect Redis. Both writers must be refused. Check the acknowledged private
   alert after controller restart. Restoring the Redis connection alone must leave
   traffic stopped. A separate fencing operation must verify all four channels.
3. After the controller restarts with the same journal, the new writer can submit
   106. Restart and reconnect the old writer. Reject 108 there and accept 109 on
   its successor. Compare the final PostgreSQL, Redis and delivery ledgers to the
   exact ordered set 101, 103, 106, 109. Check for zero remaining trial resources.

This is a bounded synthetic stream of at most 256 distinct orders on one Docker engine.
The earlier P01–P03 receipts exercise admission only. This run does not promote
a physical database replica or establish independent host placement. Direct clients
with raw database access bypass the adapters. A deployment must isolate their access,
protect writer identities and supply independent reservations and notification delivery.

## Joint database and queue takeover

Use the [worker trial](../scripts/hub_fence_worker.py) to connect the partition to a
private Hub PostgreSQL ledger. Start with a local Docker engine and the same Python and
PostgreSQL prerequisites as the [controller lab](hub-host.md). No previous receipts
are required. Run the commands separately if local PostgreSQL slots are limited.

```sh
.venv-sqlite/bin/python -B -m scripts.hub_fence_lab --hub-recovery
.venv-sqlite/bin/python -B -m pytest -q tests/test_hub_fence_worker.py tests/test_hub_fence_live.py tests/test_hub_response.py
```

The lab registers one synthetic approved service, pinned to the peer image, command
and source archive digest. A simulated host-down observation at the control partition
creates a real incident, recovery operation and production write reservation. The lab
operator closes the channels and promotes the data services. The Hub worker verifies
the fences again and decides whether to admit the replacement writer. To exercise
just the coordinator and data path, use `--live-protection` instead.

Check the following evidence in the printed directory.

1. In `confirmed.jsonl` and `takeover.json`, match orders 101 and 103 to the original
   acknowledgements and their contents on the promoted replica. The old primary loses
   its synchronous peer. Operator probe 104 waits for replication and receives no
   acknowledgement before the hard stop. It was absent after promotion. Probe 105
   waits for the replacement receiver before its commit returns. The probes can share
   a transaction number across timelines 1 and 2. Check their timeline and order ID.
2. In the `verified` event, compare Redis replication offsets with the actual keys
   and queue. An acknowledged diagnostic key written after the replica disconnects
   disappears. The held queue and both orders survive promotion and a second hard stop
   followed by AOF reload. The sampled offset difference does not bound the unobserved
   tail. The operator probes never enter the business delivery queue.
3. The destination verifies the promoted PostgreSQL identity, timeline, receiver,
   row contents and held queue before activation. Health and capacity must still pass
   when the route opens. A deliberately lost response leaves the Hub operation held
   with its reservation. A replacement worker cannot reconcile while the controller
   is disconnected from storage. After reconnection and restart the worker reads the
   live writer, commits generation 2 and releases the reservation. The journal retains
   both the data reconciliation report and the Hub receipt.
4. In `summary.json`, expect two held ledger observations, one completed operation and
   one activation. Reconnect and restart the old application peer. Check the four
   business orders 101, 103, 106 and 109 in storage, the queue and the delivery ledger.
   Storage also contains probe 105. The final event checks container and network cleanup.

This experiment uses one Docker engine. The application peers are small private HTTP
services. Database promotion is orchestrated by the lab. A full six-service recovery
on different physical hosts with approved VM placement and live ingress remains open.

## Application recovery without a data restore

Run the [controller lab](hub-host.md) to exercise the incident worker, real containers,
private HTTPS and an ephemeral PostgreSQL control ledger. Use `application_runtime` on
`Recovery` to supply the exact environment generation. The operator's policy chooses
the action and previously deployed revision. Both revisions require recorded approval.
The [application backend](../server/hub/app_recovery.py) derives the affected service
from the incident, checks the live formats and only restarts Web, API, Worker or Cron.
The Northwind rollback profile permits only the API to change.

The gateway drains active API calls before the final compatibility check. The switch
must present the same unexpired three-second pause. A changed route, stale pause,
unknown schema or incompatible pending job prevents the switch. PostgreSQL and Redis
stay on the same volumes. Recovery never calls the deployment migration step.
The driver rechecks all six services, the running images, TLS and the active route
before projecting their health. On a lost receipt it inspects the runtime again.

Inspect `application_recovery` in `summary.json`. Worker restart processes pending
order 1115. The rollback from v42 to v41 preserves three incompatible orders and
their dead letters. A new express order ships. A queue entry with format 99
stops automatic recovery. The gateway refuses further writes, Worker and Cron
stop and the incident records a warning. After a gateway restart an attempted
write returns HTTP 503 and a direct PostgreSQL read confirms no new row.
The hold requires operator intervention. The lab discards the isolated environment
after verification. No production release or external notification is authorized.

## Recovery of a registered production VM

Use `Recovery(database, backend_for, policy, inventory=platform.hosting_inventory)` with the
same Virtax reader used for [production release](hub.md#release-a-project). The backend must
expose the active physical host and machine ID through `current_host()` and `current_machine()`.
For takeover, `target_machine(host)` identifies a prepared successor with fresh disks and the
next generation's labels. Its launch identity must match the original deployment or the
current recovery operation. Reserve it on a different worker and physical host in the same
reservation. The backend is responsible for fencing and synchronous protection.

The driver compares the target inventory before fencing and after activation. Restart and
rollback keep the original allocation. A successful takeover retires ownership of the previous
generation and registers the new writer and disks in one receipt transaction. This leaves
physical resource removal to the operator. A missing receipt requires a fresh read of the
writer, physical placement and disks before the ledger advances. The next capture must find
the same allocation. The [ledger tests](../tests/test_hub_production_inventory.py) exercise
these transitions against a local SDK inventory and simulated destinations.

## Recovery during a delayed capture

The [controller tests](../tests/test_hub_response_lanes.py) use real PostgreSQL jobs
and worker leases, simulated external effects and an empty development pool.

```sh
.venv-sqlite/bin/python -B -m pytest -q tests/test_hub_response_lanes.py tests/test_hub_recovery.py tests/test_hub_recovery_integration.py
```

Keep the upload pending while inspecting the operation records. At P0, paging and
takeover finish during the delay. At P1, the controller dispatches notification and
recovery first. Restart finishes before the upload is released. At P2 and P3 the
only operation is an incident capture. An unapproved recovery requires intervention.
Recovery success leaves the incident open for investigation.

After a P0 takeover, the predecessor's late callback stays held. A second incident
on the replacement writer can collect its own evidence. The tests also cover stale
signals and [Point selection](hub-incidents.md#detection-escalation-and-placement).
Actual container restarts, rollback and database promotion run in separate local
trials. None of these tests measures multi-host service restoration time.

## Controller contract

Use [RecoveryCoordinator](../server/hub_recovery.py) with an exclusive serialized state per
project and environment, a transactional journal, an authorizer and a backend that enforces
the current generation at every effective destination. Persist generation, host ID, approved
revision, phase, operations and consumed approval IDs. Reload after a lost response.

Use the same HostIntent identity as [nonproduction hosting](hub-host.md). The
`guard(op, action, target, approval_id)` callback must read the current lease, actor, exact
source and target, scope, generation, allowed operation and expiry. A release requires an
independent human production approval. Restrict automatic operations to previously authorized
recovery actions. The lab's allowlist is scoped to the simulator. Guard rejection requires
human review. Keep leases outside the journal.

| Operation | Acceptance signal |
| --- | --- |
| R01 · `fence` | Stop writes, reserve another host, block the prior generation on storage, queues, routes and external effects. Require fresh destination readbacks bound to the old host, generation and target. Failed isolation holds writes and records an alert. A revived host cannot reuse its old generation. |
| R02 · `takeover` | Recheck isolation and business health, match all acknowledged transaction IDs and row contents to the promoted data, and check the first new commit on a replacement synchronous receiver. Bind the approved revision and change generation atomically at the destination. Report unknown commits and asynchronous Redis loss separately. |
| R03 · `recover` | Limit application-only changes to preauthorized restart and compatible rollback. Require known matching migration, queue and data formats. Keep the data and backlog intact. Unknown compatibility leaves writes held for review. |
| L02 · `release` | Deduplicate by operation and approval. Check health before switching. A lost reply requires observing the separate route record before further action. Drain and validate the new target or retain a healthy compatible prior target. Failed validation without a safe fallback holds writes. |
| L03 · `respond` | Start P0 evidence collection concurrently with recovery. Dispatch recovery first for P1. Keep local P2 and P3 events for manual review after evidence capture. The investigation callback only enqueues work. Its failure cannot cancel recovery. |

The [simulator](../scripts/hub_recovery.py) injects a partition, controller restart, loss of
synchronous protection, reappearance of the old writer and a lost Atlas v7 to v8 route response.
A production integration would need externally enforced fencing and live generation-bound
data receipts. The independent destination state cannot be replaced by a controller flag.
