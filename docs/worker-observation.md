# Read a native worker before deciding what to do

[The observer](../scripts/observe_worker.py) checks a single Relay VM with the pinned Virtax 0.1.25 Python SDK. It reads control-plane records only. It never runs guest code, writes to a ledger, requests a move or restore, or drains a host. Every result has `automatic_recovery="blocked"`, `worker_loss_proven=false` and `safe_to_drain=false`.

In the [two-worker experiment](aws-pair.md), the original machine still appeared to be running while the worker was marked dead. After a service restart, the original and replacement guests both existed. A heartbeat timeout alone cannot establish exclusive ownership of execution.

## Usage

From the project directory, use an already authorized cluster and the [existing native configuration](native.md). Supply the control proof through the protected environment. Never pass it on the command line. The observer requires read access to cluster membership, machines and disks. Point reads are optional.

Take `RUN_ID` from the run, `MACHINE_ID` and `WORKER_ID` from the expected branch placement, then `OWNER_OP_ID` and `DISK_ID` from the matching machine resource. The owner is the allocation operation, even if a later move changed the worker. To check a Point from this exact VM, include its ID and the Point resource's own operation ID. Omit both Point flags to examine the machine alone.

```sh
.venv/bin/python -B -m scripts.observe_worker \
  --run-id "$RUN_ID" --owner-op-id "$OWNER_OP_ID" \
  --machine-id "$MACHINE_ID" --disk-id "$DISK_ID" --worker-id "$WORKER_ID" \
  --point-id "$POINT_ID" --point-op-id "$POINT_OP_ID"
```

The 20-second CLI checks two consecutive views. A direct machine read and label-filtered inventory must agree on the exact machine, run, owner, settled placement and sole boot device. There must be one matching writable disk. Frozen disks can inherit labels. The optional Point must have its own unambiguous inventory entry and match this machine's origin. The observer checks the reported leader, worker health, membership and placement. It emits identifiers and bounded fields without endpoint addresses, arbitrary labels or SDK error text.

| Exit | Meaning | Operator decision |
| --- | --- | --- |
| 0 | Two matching control reports of a running machine on an alive, serving, included worker. Any supplied Point reports ready without a failure or doubt. | Observe only. Verify actual guest progress and outstanding receipts separately. |
| 1 | Matching control reports indicate a dead or restricted worker, or a supplied Point with unconfirmed readiness. | Manual review. Check independent host evidence, maintenance state and storage. Keep the source available. |
| 2 | Inconclusive observation or invalid invocation. Ownership, membership, transitions, changing reads or a control outage can prevent a conclusion. | Check the ledger, credentials and cluster identity. Repeat only the read after resolving discrepancies. |

`proven_control_report` means only that the selected fields matched twice. Reads are neither atomic nor an independent heartbeat sample. A stale replica can repeat a stale result. Mutable labels assume trusted operators. Even a ready Point needs a separate lineage and replay-gap check. Before any separately authorized replacement, establish an independent fence on old-generation effects, check current policy and shared spend, and reconcile outstanding operations. Preserve unresolved holds. Existing outbound connections can still depend on the source after a move.

For an offline check, run `.venv/bin/python -B -m pytest -q tests/test_observe_worker.py`. These tests use SDK method signatures and doubles. They make no cluster calls.

## Two proposals for Virtax

### Expose local and pool readiness independently

Keep the existing Point `ready` field and add optional local availability by worker, pool availability, observation revision and transition timestamps. A local copy can disappear. Report a changed or unknown local state independently of whether the pool has a verified copy. Failure and doubt must override usability. Older clients retain today's `ready` behavior. New clients treat absent fields on older servers as unknown. This would let the [agent trial](agent-point.md) time both boundaries without implying that a guest flush, a local copy or a shared pool proves host independence.

### Deduplicate lifecycle requests at the control plane

Accept an optional client request ID for allocation, capture, move and removal. Atomically bind it to the authenticated tenant, operation type, canonical request digest and decision before dispatch. On a matching retry, return the same operation and resource IDs plus current status. Reject a changed body for the same key. Offer an authorized read by key, a documented retention period and an explicit expired result. An absent or expired record cannot authorize replay. Existing callers omit the field and keep today's semantics. A capability flag lets clients retain label-based review on older servers. This reduces ambiguous dispatches without settling external actions, fencing old guests or proving that the source can drain.
