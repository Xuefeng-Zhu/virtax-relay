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
