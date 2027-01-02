# Relay Software Hub

The opt-in Hub groups services, tasks, deployments and incidents by project. The ordinary Relay demo keeps its own identity and historical navigation. The Hub supports a local control plane and isolated exercises. Production rollout remains closed. See the [acceptance matrix](hub-acceptance.md).

## Start a local control plane

From a fresh checkout on macOS or Linux, use a non-root account with
[uv](https://docs.astral.sh/uv/), Git, Node 24 and npm. The first command after
`unset` installs the pinned Python and web dependencies and tests the offline
trial verifier. It needs internet access for installation. The final command
builds the web client. Run identity management while the bundled controller
is stopped. The embedded database has a single controller lock.

```sh
unset RELAY_DATABASE_URL RELAY_OPERATORS_FILE VIRTAX_API VIRTAX_API_KEY
./demo --test tests/test_verify_hub_trial.py
mkdir -p .local
.venv/bin/python -m server.hub.manage issue --name Owner --out .local/hub-owner.token
./demo --hub
```

Open [localhost](http://127.0.0.1:8741), supply the contents of the owner-only file in **Access token**, and create a project. Keep the file out of logs, Git, screenshots and agent workspaces. The CLI reports workspace and actor IDs. To create another identity, repeat `issue` with `--workspace-id`, a new output file and `--role developer` or `--role viewer`. Grant project membership separately. Use `rotate ACTOR --out NEW_FILE` or `disable ACTOR` to invalidate credentials.

For subsequent starts, run only `./demo --hub`. The Hub guides use the
`.venv/bin/python` interpreter created by a fresh install. If an existing
`.venv` lacks SQLite, the launcher installs dependencies in `.venv-sqlite`
instead. Use `.venv-sqlite/bin/python` for manual commands in that case.

A dedicated database defaults to `.local/hub`. For a shared controller and worker deployment, set `RELAY_DATABASE_URL` to a dedicated PostgreSQL database in the respective processes. Existing Cloud ledgers require explicit `--attach-cloud-ledger` on both the server and management commands. Rehearse migrations against a disposable copy first. The schema verifies each migration digest. Never point a default demo at an attached data store to run Hub jobs.

## Operating boundary

- **Control plane**. The API checks member and actor versions, scope, request keys, project features and version-specific reviews. The UI can create projects and services, select a repository-backed task, and inspect project and environment state. Creating a service records desired configuration. Provisioning, agent execution, previews and routing require separate workers.
- **Workers**. One `server.hub.orchestrator.Controller` per project accepts an operator-provided telemetry adapter, worker ID, and map of trusted drivers. Run `tick()` periodically, monitor its sanitized error queue and call `close()` on shutdown. The database queue is `relay.hub.v1`. Jobs check the current grant and the writer generation before external effects. Each driver supplies `apply(op, guard)`, `project(db, op, receipt)` and a read-only `lookup(op)` if it can reconcile. An unknown effect stays held until an independent receipt exists. A disconnected operator should stop sending new work before draining the workers.
- **Runtime**. Bind `Hosting` to the operator's inventory, `Editor` to a scoped checkout and model, `GitHubDelivery` to installation and integration readers, `Recovery` to a fenced backend and `Compensation` to a business-specific adapter. The cloud, lab and browser fixtures do not configure production adapters. No secrets, model API keys, shell commands or connection targets should be supplied through incident signals.
- **Environment lifecycle**. A clean, verified Development Base unlocks Planning. A Task retains its original base until an explicit sync. Suspended workspaces can merge a newer base in a separate copy. Conflicts retain the original snapshot. QA starts from a clean point, and fixed previews share state only within their candidate. Archive requests freeze development and preview copies before deciding when to release compute. Seven days after sealing, new restores are denied. The trusted storage reconciler calls `retention.reclaim` with an idempotent provider. Live references prevent removal.
- **Recovery**. Notifications and service recovery have separate worker slots from point capture. A recovered application does not resolve missed business effects. Confirm the original failure, new orders and remaining backlog before closing an incident. Treat Redis persistence gaps separately from acknowledged PostgreSQL transactions. An unapproved revision cannot be promoted by recovery, PR approval or a compensation grant.

## Project rollout

The default [capture policy](hub-incidents.md#capture-and-preserve) for projects
with investigation enabled is **incident only**. Operators can opt in to
`rolling_snapshots` with a separate production receipt through the
[activation command](#initialize-and-activate-a-project). Use
`disable --feature rolling_snapshots` to turn off the schedule without
turning off incident investigation. The default stays off until a reviewed
performance result justifies a future change. No background process can
promote the default.

Supply the [Virtax pressure reader](hub-performance.md#protect-the-running-writer) or implement `telemetry.snapshot_health(project_id)` following the [sample contract](../server/hub/pressure.py). The controller polls in a separate thread. Missing or stale storage data pauses capture. Valid storage with unknown latency slows the periodic cadence. Excessive P99 or timeout growth pauses capture, preserving evidence and recording missed slots. Recovery and notification workers remain independent. The operator must also enforce free space at the point of allocation.

Open **Environments → Production → Snapshot coverage** to check the trigger policy and last sample. For opted-in projects the denominator includes completed ten-second intervals since the current schedule started, limited to 24 hours. The panel shows the latest 20 contiguous gaps in UTC. An alert capture cannot remove a missed scheduled slot. A reclaimed Point retains historical credit but cannot be restored.

For Development Base refreshes register a [base publisher](../server/hub/base.py) with a trusted tip reader and an isolated builder. A moving tip prevents promotion. The optional [release builder](hub-github.md#build-a-merged-revision) tracks the confirmed merge commit independently.

For automatic incident repair an operator can provide `repair_policy` to the controller. It supplies a previously approved budget, case digest, plan digest, evidence digest and exact source scope, with a current main-branch check. The repair must match an investigating P0 or P1 incident. Any plan drift requires human review. The automated repair stops at the candidate review.

Register a read-only `impact_reader` to [propose compensation for missing orders](hub-repair.md#automatic-impact-review). It runs independently of service recovery. A separate owner decision authorizes writes. Requeue receipts alone cannot close an incident.

## Routine diagnostics

The [evidence collector](../server/hub/telemetry.py) operates independently
of VM capture. A trusted telemetry provider implements `evidence(project_id)`
with bounded read timeouts. The controller polls at most once a second, with
one read in flight. A trusted operator can submit the same structured batch
using the existing Hub database configuration.

```sh
.venv/bin/python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  ingest-telemetry --batch "$EVENTS"
```

Each JSON array contains up to 100 fresh events. See the
[complete test batch](../tests/test_hub_telemetry.py) for the fields.
Bind each event to the current project, production environment, writer
generation, revision and service. Preserve its 32-hex event ID across retries.
Use integer Unix seconds for `observed_at`. Events older than 60 seconds,
unknown fields, raw log strings, and conflicting duplicates reject the batch.

* Logs use predefined event codes. Optional trace and span IDs connect a log
  to the distributed trace. Spans store operation, duration, status and parentage.
* A PostgreSQL recovery index checks a single timeline and the complete expected
  sequence of WAL segment digests. A trusted backup provider supplies these
  observations and retains the actual base backup and WAL. An index alone
  cannot prove point-in-time recovery.
* Per service and environment, keep the newest 4,096 log events, 4,096 spans
  and 256 recovery indexes. There is no time-based retention guarantee here.

The production service inspector shows counts and separate freshness for the
latest signal and recovery index. With no provider or operator import, the
counts remain zero and the status is missing. Project members can read the
latest 20 sanitized records for the current writer via
`GET /api/hub/projects/{pid}/services/{sid}/telemetry`.

### Run the collectors

The [collector](../server/hub/collect.py) uses an existing migrated Hub
ledger. Set `RELAY_DATABASE_URL` in the trusted worker environment. Run each
feed as its own process so a slow backup check cannot delay request samples.
For one poll add `--once` before the feed name. The worker reports state
changes and batch sizes. An empty poll reports `idle`. An unavailable provider
produces a nonzero exit in one-shot mode. Count changes in the service view
reflect unique observations. A retry never advances their timestamps.

```sh
python -m server.hub.collect --project "$PROJECT" --actor "$OWNER" \
  --environment "$PROD" --generation "$GEN" gateway --name "$RUNTIME"
```

The [gateway reader](../server/hub/gateway_evidence.py) requires the local
Docker socket and the deployed Northwind runtime name `relay-h-<16 hex digits>`.
It checks the deployed gateway, Web and API container identities and active
route before and after sampling. Give Docker access only to trusted operators.
The reader does not load service passwords. Replace the reader on a generation
change. New containers require a matching deployment receipt.

This profile samples up to 49 recent HTTP log and span pairs per poll.
The gateway starts a new trace on public requests and ignores caller-supplied
IDs. The [controller Web fixture](../examples/hub/traced-web/web.py) forwards
the [traceparent header](https://www.w3.org/TR/trace-context/) to the private
orders API. One API hop can join a live Web span within four seconds on the
same route epoch and HTTP method. Compare the API span's `parent_span_id` to
the Web span's `span_id` within the same trace. Missing or expired context
produces an independent trace, as does the original W1 Web app, which does
not forward this header. A route switch invalidates outstanding joins.

The gateway tracks at most 512 pending Web spans. Overload can leave requests
unlinked or discard samples. Do not use these samples as the request
denominator for performance or billing.

```sh
python -m server.hub.collect --project "$PROJECT" --actor "$OWNER" \
  --environment "$PROD" --generation "$GEN" backup --root "$ARCHIVE" \
  --pg-bin "$PG_BIN" --revision "$REVISION" --service "$PG_SERVICE" \
  --system-id "$SYSTEM_ID" --timeline "$TIMELINE" --segment-bytes "$SEGMENT_BYTES"
```

The [backup reader](../server/hub/backup_evidence.py) takes absolute paths
to a protected archive and trusted matching 64-bit PostgreSQL utilities.
Bind it to one service, deployment and database cluster. Start a new reader
when the binding changes. The backup provider supplies a plain physical
backup in `base/` with a version 2 manifest and SHA256 checksums, plus complete
segments in `wal/`. Keep the files stable during verification. Symlinks and
external tablespaces are unsupported.

Publish `evidence.json` atomically after the files are ready. Include
`project_id`, `environment_id`, integer `generation`, `revision_id`,
`service_id`, decimal string `system_id`, integer `timeline` and `segment_bytes`.
Set `observed_at` to the provider observation time in Unix seconds, `target`
to the recovery LSN, `backup_sha256` to the SHA256 of the original
`base/backup_manifest` bytes and `expected` to the map of required segment
names to original SHA256 values. Keep these receipts independent of the
copy being checked. See the [physical backup drill](../tests/hub_backup_oci.py).

The reader checks each required file and WAL header, runs `pg_verifybackup`
and uses `pg_waldump` through the target. The default verification budget is
30 seconds. Observations must still be within the 60-second ingestion window
at completion. A stale receipt leaves the last accepted timestamp unchanged.
Only the compact recovery index reaches Hub. Schedule actual recovery drills
separately.

## Connect a Virtax worker

Use [Virtax](../server/hub/virtax.py) in the trusted worker process. Supply a client bound to the operator's reservation, a fresh physical placement reader, a restricted guest probe and read-only workload receipts. The API process does not receive these capabilities.

```python
from server.hub.orchestrator import Controller
from server.hub.virtax import Virtax

platform = Virtax(database, client, placement, guest, workload_lookup=workloads.lookup)
drivers = platform.workspace_drivers(workloads, builder, tip)
controller = Controller(database, actor_id, project_id, drivers, worker_id=worker_id, telemetry=telemetry)
```

This registers base publication, capture, task creation, QA, preview, investigation, suspension, archive and restore. Register the editor, deployment, notifications, recovery and business-specific drivers separately. The operator must supply these integrations. A missing worker leaves the operation pending.

For a newly built Northwind lab image the worker can use `runtime_guest(client)` from
[`scripts.hub_virtax`](../scripts/hub_virtax.py) as the guest callback. It requests a
memory challenge, three disk markers and the PostgreSQL sync setting independently of
order state and Web health. The PostgreSQL and Redis mounts and data services must
still pass their checks. Missing attestation on a [legacy image](hub-virtax.md#restoring-the-retained-docker-cuts)
blocks verification. Business evidence and isolation checks remain mandatory for investigation.

* The builder provisions a synthetic isolated machine labeled with the reservation's `relay-hub`, the `hub-op` operation ID and a supported `hub-role`. Its build and readback supply machine ID, operation ID, exact commit, service manifest, readiness and isolation evidence. The platform captures the immutable base. The task worker captures again before invoking read-only exploration. A workload cannot select that checkpoint. QA and preview each fork the recorded task Point.
* The placement reader must resolve the historical machine ID, worker, host and reservation even after a VM is released. Authorize the destination against fresh physical inventory. For a resumed task, archived workspace or incident after takeover, the worker checks the original hardware, frozen disk sizes, disk markers and response to a controller-held memory challenge. A legacy Point without the required journal cannot be restored this way. Live-source verification still applies to ordinary forks.
* The [hibernation driver](../server/hub/hibernate.py) checks ownership of every allocation before removing a workspace. Restore requests are checked at dispatch, before writes and when saving receipts. If a worker dies, the controller waits for lease expiry and looks for independent receipts. Unconfirmed writes remain held. Keep the original reservation and its journals available for reconciliation.
* For an authorized storage sweep, invoke `retention.reclaim(database, access, PointRemover(database, access, client, cluster_id))`. The [remover](../server/hub/reclaim.py) requires the owner grant and a trusted reader that verifies the live storage binding and returns its `relay-hub` reservation ID. It checks the actual deadline, references, pins, capture labels and disk identities. A lost deletion reply requires the Point and its three frozen disks to be absent on readback. Run this process independently of notification and recovery.

## Register a private repository

In **Project settings → Add service**, choose the repository, branch and directory (`.` for the root). Use one service for each independent source. Pinned images and managed databases have no repository grant. **Set up** shows the project and service IDs. The [worker verification procedure](hub-github.md#register-one-service) checks the installed App. Return to **Project settings**, refresh **Service sources**, and review the source and verified commit before approving access.

The project owner can disconnect a repository here. Other members see status and variable names only. The most recent Base build and the verified branch tip can differ. The former tracks the build request, while the latter records the last access check. Service details show environment-specific runtime observations.

## Connect Task editing and delivery

Use [Editors](../server/hub/editors.py) as the controller's agent driver. It reopens one checkout per project, environment, service, Task, branch and before-edit Point. A later writer generation can resume the same history. An explicit sync stages its independently verified merged files as the new working tree. Review still compares all changes to the upstream Git commit. The [refund drill](hub-refund.md) exercises this wiring with disposable data.

```python
from server.hub import base
from server.hub.editors import Editors
from server.hub.git_source import LocalSource
from server.hub.github import GitHubDelivery

sources = LocalSource(mirrors, base.revision_reader(database))
edits = Editors(
    database, private_root, source_reader=sources, sync_reader=read_synced_files,
    model_reader=model_for_task, build=build_candidate, grant_reader=installation_scope,
)
drivers["agent"] = edits
drivers["deliver"] = GitHubDelivery(
    database, installation_scope, edits.candidate_files, app_jwt,
    integration_reader=read_integration_result,
)
```

- For direct private repository reads, use the [App-backed worker configuration](hub-github.md#configure-the-project-worker) in place of `LocalSource` and its operator-managed scope.
- Configure `mirrors` on the worker as a mapping from `(project_id, repo_id, repo)` to absolute local Git paths. Use private directories owned by the worker with mode `0700` for the checkout root and each mirror. Keep these directories on durable storage with the same access controls as the repository. The reader uses local Git objects for the pinned commit and ignores uncommitted files. Maintain mirrors separately. The driver never fetches a moving branch.
- Use the [project builder](hub-github.md#connect-an-isolated-base-builder) for approved repositories. The build receipt must contain every Git service's commit in `source_commits`, including services that share an image. Project settings show each service's own commit alongside the overall Base build status. Unrecorded revisions stop editing. Publish a fresh base for older snapshots lacking pins. After explicit sync, `read_synced_files(op, point_id)` must return the merged tree from that Point. Missing or changed files block the edit.
- Provide a fresh installation scope for each authorization check. Use a trusted [Model](../server/hub/model.py) program with an absolute executable path, explicit file list and steering policy. Run the program in a separately isolated environment. The process adapter restricts messages, environment variables and runtime. It does not isolate filesystem or network access. No external model is enabled by default.
- `build_candidate(op, files)` returns a tree digest, pinned image, tests, services and migrations. Retain receipts by operation ID and expose `lookup(op)` to recover from a lost build response. Uncertain builds without a receipt stay held. QA retry feedback contains check flags and failing check names. A repeat of a previous tree, an unchanged proposal or a complete reversion stops before another write or build.
- Automatic incident repairs record ineligible cases. Changing the investigation gate invalidates queued automatic edits and previews. A failed QA run rechecks the repair grant and remaining budget before it schedules another attempt. Publishing a new release or applying compensation still requires a separate decision.

## Initialize and activate a project

Use the offline operator with `--project PROJECT --actor OWNER`. The `status` command lists feature epochs. The `disable --feature FEATURE` command fences previously queued work while retaining evidence. Audit and reconcile already dispatched jobs before reenabling a feature.

For a new project with a GitHub source and no Tasks gate decision, pin its first Development Base from a trusted checkout. Use an existing project service ID and the full 40-character commit at the branch tip.

```sh
.venv/bin/python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  init-base --service "$SERVICE" --commit "$COMMIT"
```

Rerun with the same arguments to read the operation and environment IDs, publication status, generation and revision. A moved tip supersedes that request. Review and pin the new commit explicitly. A successful publication leaves all feature gates unchanged. Independent activation evidence must match the currently recommended base. A later merge uses the ordinary refresh queue.

Activation requires `activate --feature FEATURE --receipt FILE --sha256 DIGEST`. Obtain a trusted digest from the independent reviewer. Receipt fields are `project_id`, `feature`, `environment_id`, `generation`, `revision_id`, `passed` and `checks`. Each required check must reference independently verifiable evidence. The operator verifies the file digest, scope and current environment. A digest alone cannot establish the truth of a measurement. See [operator requirements](../server/hub/operator.py). No gate opens automatically on installation.

An attached ledger can accept `import-history --inventory FILE`. The inventory is an operator-reviewed JSON array of tenant, line_id and digest fields. Import skips active executions and never grants membership or write authority. Missing attribution stays out of the project.

## Release a project

Use the offline operator below to stage a reviewed manifest. On an existing production
revision, an eligible merged Task can also [build and stage a single-service upgrade](hub-github.md#build-a-merged-revision)
with `build-merge --task "$TASK"` or opt-in automatic queueing. Both paths require the
owner to approve the deployment in **Reviews → Deployments**.
Register `Hosting(database, runtime_for, inventory=platform.hosting_inventory)` for the `deploy`
worker, where `platform` is the operator's Virtax driver. An empty production target has
no current revision. It must have no inherited Point, live resources, running writer or prior
hosting journal. The ordinary Development Base provisioner cannot install production services.

The operator's read-only `runtime_for((project_id, environment_id, generation), operation_id)`
must return a scoped service runtime with a `machine_id`. Resolve the separately reserved VM
by immutable ID. The adapter checks live Virtax placement and the EFI machine's three writable
disks before starting services. Label the machine and all disks with the same `relay-hub`
reservation, `hub-project`, `hub-environment`, `hub-generation` and `hub-op` launch operation ID.
Use `hub-role=source` on the machine and the corresponding `boot`, `postgres` or `redis` role
on each disk. The operator still supplies the provisioning process and guest service runtime.
Only the disposable Docker and browser fixtures set `local_lab=True`. That mode cannot register
a VM or manage a production allocation.

For a deployment, `inspect(revision)` must verify the actual image of every running
container and include its immutable reference in `services[name]["image"]`. Return
`version` as the service specification digest. The hosting worker compares both fields,
TLS, readiness and route before draining the old target. A failed health check triggers
a return to the approved baseline. If the route or fallback cannot be confirmed, the
worker keeps the operation held for reconciliation. After a lost switch reply, it
continues only when the gateway confirms the expected target under the same lease.

Runtimes that need a local import may supply `Hosting(..., materialize=import_build)`.
After a merged upgrade is approved the worker calls
`import_build(runtime, artifact, commit_sha)` under the release guard. Verify the build
key, source tree, commit and manifest digest against the compiler store. The
[Northwind example](../scripts/hub_host_oci.py) imports into a local Docker socket
and verifies the loaded image. Reconciliation only reads existing inventory.

1. Prepare a JSON manifest containing only `project_id`, `environment_id`, `generation`, `service_id`,
   `from_version` and `services`. Use the current production generation and ledger revision ID,
   or JSON null for the first launch. Select an app as the launch service. Supply the complete
   [pinned service map](../server/hub_build.py), including commands, migrations, dependencies and
   versioned configuration references. Obtain the file SHA-256 from an independent build reviewer.
2. Run the staging command below. Repeating it while awaiting approval returns the same deployment.
   The first staging result includes a `launch_digest` binding all catalog entries and the revision.
3. For first launch, include that digest and the staged `revision_id` in the independent **release**
   receipt. Require evidence for failover, sync, isolation, latency, joint_drill and release.
   For upgrades, activate against the currently running revision and omit `launch_digest`.
   The initial authorization cannot approve upgrades. Each subsequent change is limited to the
   selected service.
4. Check the service pins, migration count, environment and target. Approve the exact pending
   version in Relay. Verify the result in Services and Deployments. A pre-dispatch revocation
   reopens review. If the outcome is uncertain, keep the writer reserved and reconcile the
   actual route, TLS, generation and every running service version.

```sh
.venv/bin/python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  stage-release --manifest "$MANIFEST" --sha256 "$MANIFEST_DIGEST"
.venv/bin/python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  activate --feature release --receipt "$RECEIPT" --sha256 "$RECEIPT_DIGEST"
```

The local [controller exercise](hub-host.md) uses synthetic gate receipts in a disposable
database. They convey no external release authority.

## Verification guides

- [Compatibility](hub-w1-c01.md) and [lab resources](hub-lab-resources.md)
- [Sources and builds](hub-build.md), [hosting](hub-host.md), [Virtax experiments](hub-virtax.md) and [data protection](hub-protection.md)
- [Refund QA](hub-refund.md), [preview access](hub-preview.md), [delivery](hub-delivery.md) and [GitHub installation](hub-github.md)
- [Incident evidence](hub-incidents.md), [recovery](hub-recovery.md), [repair and compensation](hub-repair.md) and [performance gates](hub-performance.md)
