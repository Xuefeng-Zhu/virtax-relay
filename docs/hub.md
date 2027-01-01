# Relay Software Hub

The opt-in Hub groups services, tasks, deployments and incidents by project. The ordinary Relay demo keeps its own identity and historical navigation. The Hub supports a local control plane and isolated exercises. Production rollout remains closed. See the [acceptance matrix](hub-acceptance.md).

## Start a local control plane

Use the existing Python environment from the Relay setup and build the web client. On machines with the SQLite fallback, use `.venv-sqlite/bin/python` in place of `.venv/bin/python`. Run identity management while the bundled controller is stopped. The embedded database has a single controller lock.

```sh
unset RELAY_DATABASE_URL
npm --prefix web run build
mkdir -p .local
.venv/bin/python -m server.hub.manage issue --name Owner --out .local/hub-owner.token
./demo --hub
```

Open [localhost](http://127.0.0.1:8741), supply the contents of the owner-only file in **Access token**, and create a project. Keep the file out of logs, Git, screenshots and agent workspaces. The CLI reports workspace and actor IDs. To create another identity, repeat `issue` with `--workspace-id`, a new output file and `--role developer` or `--role viewer`. Grant project membership separately. Use `rotate ACTOR --out NEW_FILE` or `disable ACTOR` to invalidate credentials.

A dedicated database defaults to `.local/hub`. For a shared controller and worker deployment, set `RELAY_DATABASE_URL` to a dedicated PostgreSQL database in the respective processes. Existing Cloud ledgers require explicit `--attach-cloud-ledger` on both the server and management commands. Rehearse migrations against a disposable copy first. The schema verifies each migration digest. Never point a default demo at an attached data store to run Hub jobs.

## Operating boundary

- **Control plane**. The API checks member and actor versions, scope, request keys, project features and version-specific reviews. The UI can create projects and services, select a repository-backed task, and inspect project and environment state. Creating a service records desired configuration. Provisioning, agent execution, previews and routing require separate workers.
- **Workers**. One `server.hub.orchestrator.Controller` per project accepts an operator-provided telemetry adapter, worker ID, and map of trusted drivers. Run `tick()` periodically, monitor its sanitized error queue and call `close()` on shutdown. The database queue is `relay.hub.v1`. Jobs check the current grant and the writer generation before external effects. Each driver supplies `apply(op, guard)`, `project(db, op, receipt)` and a read-only `lookup(op)` if it can reconcile. An unknown effect stays held until an independent receipt exists. A disconnected operator should stop sending new work before draining the workers.
- **Runtime**. Bind `Hosting` to the operator's inventory, `Editor` to a scoped checkout and model, `GitHubDelivery` to installation and integration readers, `Recovery` to a fenced backend and `Compensation` to a business-specific adapter. The cloud, lab and browser fixtures do not configure production adapters. No secrets, model API keys, shell commands or connection targets should be supplied through incident signals.
- **Environment lifecycle**. A clean, verified Development Base unlocks Planning. A Task retains its original base until an explicit sync. Suspended workspaces can merge a newer base in a separate copy. Conflicts retain the original snapshot. QA starts from a clean point, and fixed previews share state only within their candidate. Archive requests freeze development and preview copies before deciding when to release compute. Seven days after sealing, new restores are denied. The trusted storage reconciler calls `retention.reclaim` with an idempotent provider. Live references prevent removal.
- **Recovery**. Notifications and service recovery have separate worker slots from point capture. A recovered application does not resolve missed business effects. Confirm the original failure, new orders and remaining backlog before closing an incident. Treat Redis persistence gaps separately from acknowledged PostgreSQL transactions. An unapproved revision cannot be promoted by recovery, PR approval or a compensation grant.

## Project rollout

The live controller expects `telemetry.snapshot_health(project_id)` to return the current environment ID, generation, observation time, available segments and byte budgets. See [the sample contract](../server/hub/pressure.py). Missing or stale storage data pauses capture. Valid storage with unknown latency slows the periodic cadence. Excessive P99 or timeout growth pauses capture, preserving evidence and recording missed slots. Recovery and notification workers remain independent. The operator must also enforce free space at the point of allocation.

For post-merge builds register a [base publisher](../server/hub/base.py) with a trusted local tip reader and an isolated builder. A moving tip prevents promotion. For automatic incident repair an operator can provide `repair_policy` to the controller. It supplies a previously approved budget, case digest, plan digest, evidence digest and exact source scope, with a current main-branch check. The repair must match an investigating P0 or P1 incident. Any plan drift requires human review. The automated path stops at the candidate review.

The current [Virtax adapter](../server/hub/virtax.py) requires the original live source, a matching capture journal, a current placement and a trusted guest probe. A detached archive still needs its storage provider's restore path. The CLI does not install site-specific drivers.

Use the offline operator with `--project PROJECT --actor OWNER`. The `status` command lists feature epochs. The `disable --feature FEATURE` command fences previously queued work while retaining evidence. Audit and reconcile already dispatched jobs before reenabling a feature.

Activation requires `activate --feature FEATURE --receipt FILE --sha256 DIGEST`. Obtain a trusted digest from the independent reviewer. Receipt fields are `project_id`, `feature`, `environment_id`, `generation`, `revision_id`, `passed` and `checks`. Each required check must reference independently verifiable evidence. The operator verifies the file digest, scope and current environment. A digest alone cannot establish the truth of a measurement. See [operator requirements](../server/hub/operator.py). No gate opens automatically on installation.

An attached ledger can accept `import-history --inventory FILE`. The inventory is an operator-reviewed JSON array of tenant, line_id and digest fields. Import skips active executions and never grants membership or write authority. Missing attribution stays out of the project.

## Verification guides

- [Compatibility](hub-w1-c01.md) and [lab resources](hub-lab-resources.md)
- [Sources and builds](hub-build.md), [hosting](hub-host.md), [Virtax experiments](hub-virtax.md) and [data protection](hub-protection.md)
- [Refund QA](hub-refund.md), [preview access](hub-preview.md), [delivery](hub-delivery.md) and [GitHub installation](hub-github.md)
- [Incident evidence](hub-incidents.md), [recovery](hub-recovery.md), [repair and compensation](hub-repair.md) and [performance gates](hub-performance.md)
