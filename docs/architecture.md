# Decisions and failure boundaries

## 1. Give the run its own lifetime

In the single-run console, one FastAPI process hosts the API, a single reconciliation thread and the local mock report service. A controller restart only needs the same PostgreSQL database and provider. The React client has no SDK key. It reads one repeatable-read projection per request and can export it as JSON. The graph lays out causal dependencies, so equal horizontal positions do not imply simultaneous execution. The activity feed orders accepted requests.

| Entity | Identity and lifetime |
| --- | --- |
| Run | Owns one provider, policy history and budget limit. All branches share one limit, two units by default. |
| Branch | Named within one run. Its generation identifies the current VM incarnation. Patches increment guest progress, while restoration increments the generation. |
| Checkpoint | Immutable reference to one ready Point, its source generation and the verified state immediately before capture. |
| Operation | Durable intent, parameters, request key, attempt count, terminal outcome, timing and observations. Request keys are scoped to a run, except start keys which are global. |
| Policy version | Append-only allow or revoke decision. The latest committed version governs report delivery. |
| Budget reservation | One unit per distinct live report key, held through uncertain outcomes. Spent on confirmed delivery or released on a proven pre-dispatch denial. |
| Effect receipt | Immutable import of the mock service delivery, unique per run and report key. |
| Selected artifact | One pinned file, SHA-256, source branch and generation per run. Selection survives further edits and machine deletion. |

The [schema](../server/schema.sql) defines constraints and append-only triggers. These protect application writes. A database administrator is inside the trust boundary. PostgreSQL itself must stay outside the workload snapshot.

## 2. Treat a Point as compute state

The [native adapter](../server/native.py) creates a single writable OCI boot disk and starts a resident Python fixture. The resident keeps a random marker and revision in memory. It checks the file against the expected bytes before acting. The controller accesses it through the Virtax guest command API. No web listener, private image, persistent credential, secret injection or NIC is required inside the VM.

A fresh guest read must match the branch before capture. The workload is idle between commands, and mutations in a run are serialized. The adapter checks Point readiness and storage uncertainty. Fork and restore copy the Point's boot disk and use `FromPoint`. Relay compares the returned marker, progress, SHA-256, source, diff and test observations before activating the machine. A mismatch retains the returned resource for cleanup and sends the operation to review. A failed or incomplete provider call may still require direct inventory inspection by operation label.

Fork adds a branch. Restore assigns a new machine to a branch, advances its generation and records the current authorization, spend and receipt count under the run lock. A caller still carrying the old generation cannot issue a new report. The old VM stays allocated until explicitly cleaned up. It cannot contact the mock service on its own. Move instead requires observing the same machine on the requested worker and rereading the guest. Safe drain is always unverified.

Hibernate and wake keep machine identity and generation. Before either transition, an edit, a move or removal of the live machine, the controller commits a branch phase of `uncertain` and clears its worker assignment. The resource ledger also marks a machine or Point as `removing` before deletion. Neither another delete request nor a new fork or restore can use a Point with an unresolved deletion. The action service independently requires a running branch. A fresh guest observation precedes hibernation. Relay only marks the branch asleep once Virtax reports the desired and actual hibernated phase with no placement or move in progress. Wake rechecks the owner label, boot disk, machine ID, settled worker and full guest state before enabling actions. A replacement controller observes the pending operation without sending another transition. A mismatch keeps the branch locked for review. A verified restore from an existing Point can replace that machine.

The emulator persists independently committed JSON copies. It executes the Python cases locally. It cannot demonstrate RAM continuity, boot latency, worker placement or network behavior. The [hardware plan](native.md) separates those claims.

## 3. Record intent before I/O

1. A PostgreSQL transaction validates the request key and enqueues an operation. A matching key returns the existing intent. A different payload with that key returns HTTP 409.
2. The worker takes a session advisory lock per provider. It serializes work within each run, skips pending runs until their next observation and commits the provider arguments before performing I/O. Policy changes commit directly under the run lock, including during pending operations.
3. On process death the session lock releases. A new worker seeing a running or pending operation takes the recovery path. For creation, the operation and run labels must identify one VM and its matching writable disk. For capture, one matching Point must refer to the correct source. Missing inventory is inconclusive. A second create is never the recovery strategy.
4. The worker stores each completed outcome with its projection update. A pending result is checked again after two seconds, up to 30 additional observations. Conflicts or persistent uncertainty enter manual review. [The native runner](../server/runner.py) owns a child process for each SDK call and bounds the local wait. The controller cannot cancel a remote operation by killing the client. An unanswered write still requires observation. A shared deployment needs separate host supervision and a higher-throughput scheduler.

### Two durable dispatch decisions

- For checkpoint and hibernation, `checking` stays true until the guest read passes. A crash here retries only the read. A crash after committing the transition to dispatch mode requires reconciliation even if the request never reached the provider.
- For native start, fork and restore, the controller records the writable disk ID and then commits `machine_requested` before acknowledging the child’s request to send the VM create. Only an exact matching disk recorded before that second commit can advance to a first create on recovery. Once the barrier is committed, recovery can only observe. A discovered machine or Point enters the resource ledger before waiting for the guest or Point to become usable.

## 4. Put mock effects on the far side of a policy check

A build report is a synthetic named event. Its complete identity is the run and report key. An HTTP request key identifies an attempt to submit an intent, independently of this business identity.

- **Reserve.** Lock the run, verify the live generation and allowed policy, look up an existing receipt and count spent plus held units. Reserve only if capacity remains. A unique index backs the lock.
- **Dispatch.** Under the same run lock used by policy changes, check policy and generation again. Mark the reservation sent and append the mock delivery in one transaction. A denial releases the unused hold. The service cannot reach a third party.
- **Reconcile.** Import the matching delivery into receipts and mark the charge spent in a separate transaction. A lost acknowledgement exercises this read path. Accounting can complete after revocation. A new delivery still requires current permission.
- **Unknown outcome.** The fault fixture leaves a sent reservation without a confirmable delivery. Relay stops, retains the unit and surfaces review. There is no optimistic refund, resend or manual override API. An operator must establish the outcome before changing accounting. The mock's atomic dispatch and lookup semantics cannot be assumed for real external systems.

## 5. Verify the result independently

The controller accepts fixed duration strategies and, under [scoped access](agent.md), model-authored fee expressions in a bounded arithmetic grammar. It compares the guest response to independently computed expectations and reinspects the machine at selection time. The selected file comes from that verified observation. Guest-supplied source is never evaluated by the controller. The suite separately loads the locally generated, trusted fixture exports and checks their behavior. General untrusted repositories, arbitrary agent code, autonomous LLM planning, tenant isolation, credential brokering and HA require separate work.

## 6. Schedule a job one operation at a time

The [local queue](fleet.md) keeps its manifest, deadline, slot allocation, events and idempotency keys in [a dedicated PostgreSQL ledger](../server/fleet.sql). Only the local emulator can dispatch concurrently. Serialize admission and slot choice in short transactions. Keep a separate session lock per slot and per active run across provider I/O. Persist the operation before releasing the placement transaction. A crash can leave an intent without an observed result, or a committed result without a scheduler update. Both cases resume from the original operation. A slot can then move to another run even if the first is waiting for approval.

For coding jobs, the planner derives work from actual branches and immutable checkpoints. It captures one shared baseline and a pre-edit Point on each candidate. Restoring the latter exposes a missing edit. Replay the bounded patch and tests, never a publication. A blocked recovery requires operator intervention. Pausing hibernates allocated branches. Cancellation and expiry close the authorization gate before removal. A matching receipt lookup can settle an earlier charge after cleanup. The [observer](worker-observation.md) treats native placement and pool readiness as evidence for an operator decision only.

## 7. Bind approval to the current business record

An approval binds the branch, generation, policy version, target revision and exact output digest. For code, Relay verifies the selected file and the receiver compares its repository HEAD. For [invoice reconciliation](invoice-proof.md), the base is the hash of all invoice and PO terms. The output digest includes those terms and the recalculated exception. Each task has its own effect namespace. A request cannot substitute a CI receipt for an exception. The controller uses one reservation, send marker, lookup and receipt path for both.

A [bounded local process](../server/invoice.py) indexes the two synthetic invoice lines once. During pause it waits on a pipe, retaining the match table and unrevealed witness values. Its next observation must extend the previous commitment. Resume reads the current PO and checks the new calculation against the controller's deterministic oracle. The internal hibernate and wake operations represent application wait and resume for this task. No machine snapshot is taken. Process loss requires manual review. Receipt lookup can still resolve a previous send.

An independent [receiver](../server/receiver.py) owns the PO revision and exception register. The demo writer can only advance the fixed synthetic document from R1 to R2. The receiver rechecks the exact current revision and aggregate under the same SQLite write transaction that inserts the exception and the receipt. A lost HTTP response permits lookup of that logical effect only. [Integration tests](../tests/test_invoice.py) change the document after reservation and force a failed receipt insert to check rollback. This relies on a cooperative receiver. Never infer these semantics for an unrelated external API.

## Workspace and compute boundary

The [BYOC preview](cloud.md) adds owner, operator and viewer profiles, a workspace-scoped pool registry, explicit node consent and node leases to the existing Fleet reconciler. The local browser and CLI select a public synthetic profile. Protected API mode separately requires an existing matching bearer identity. The [workspace gate](../server/compute.py) and [Fleet API](../server/fleet.py) enforce access before returning run state or replaying an accepted request. A dedicated ledger refuses to reopen under the wrong mode.

```text
Browser or CLI   →   FastAPI workspace and role checks   →   PostgreSQL intents and grants
                             ↓                                      ↑
                  existing Fleet reconciler              receiver checks current grant
                             ↓                                      ↑
                enrolled pool and node lease    →    local fixture and mock HTTP destination

Optional read-only Linux probe   →   local Virtax control   →   report only
```

The preview’s process runs on localhost. Its placement records describe actual scheduler turns over simulated inventory. The [native web trial](byoc-web.md) runs separately. A private socket at each end of a dedicated SSH forward connects a loopback UI to the customer-side scheduler. Pulse freshness and a local SDK observation jointly govern dispatch. A stale lease requires explicit owner consent and guest inspection before the next turn. The trial supports one preconfigured installation, one owner and one synthetic task. See [native entry points](native.md) for other workloads. See [customer-side connector design](cloud.md#production-design-still-required) for the mutual authentication and fencing a real installation would require.

### Dedicated recovery trial

The [two-worker policy](byoc-pair.md) runs locally on the surviving control host. A current native health reading and a second check of Point readiness and ownership precede the database fence. A single transaction makes the original branch inactive and persists the replacement request. The regular reconciler validates the restored state before advancing generation. A later edit pinned to the old generation fails in preparation. This policy admits one fixture through a dedicated owner page. The ordinary Fleet simulator and one-server controller never gain a route to these two workers.

## Related work

[E2B](https://e2b.dev/docs/sandbox/persistence) preserves sandbox memory and files across pause and resume. [Daytona](https://www.daytona.io/docs/snapshots/) exposes reusable sandbox snapshots. [Temporal](https://docs.temporal.io/workflows) models durable workflow executions and [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) checkpoints graph state. Relay focuses on a narrow boundary across these concerns. A private Virtax cluster can carry the working process into several independent timelines while one PostgreSQL ledger decides which actions remain authorized. The implementation uses the native SDK directly and implements no compatibility layer.
