# Bring your own compute · local product preview

A team may need to pause one agent for a purchase review and interrupt another for a more urgent build. A saved VM can carry working memory. The workspace still needs to decide who can use the machine, what may resume and which decisions remain valid.

**This preview runs on loopback.** It uses two synthetic workspaces, a private PostgreSQL ledger, bounded local jobs, a separate synthetic receiver and simulated node assignments. It cannot enroll a live machine, upload a key, import a running VM, open a shell, call a model or provision infrastructure. [Earlier native trials](evidence.md) ran independently. The [read-only checker](compute-check.md) can inspect an already configured local installation without enrolling it.

For a separate [native trial](byoc-native.md), two local controller processes connected to one installed Virtax worker on AWS. They shared the Fleet ledger and verified guest continuity across a real session gap. The [dedicated native web mode](byoc-web.md) uses the same wizard with a private SSH forward and a single owner. No demo profile, URL switch or CLI option can activate either live path.

## Walkthrough

Use the [local prerequisites](../README.md#run-locally). Start from the repository root with no operator file or external database.

```sh
./demo --cloud --port 8744
```

[Open Relay](http://127.0.0.1:8744/). **Try sample** enters Atlas as owner. **Sample workspaces** lets you choose another local identity. The VM guides and archived records can be explored without selecting a profile.

Use **Search** (⌘K or Ctrl+K) to open **Templates** or **Evidence**. Templates keeps the run history for [inventory checks](templates.md) that share the local Fleet dispatch slots. Evidence shows archived trials and their raw logs.

### Default compute for new tasks

Choose **New task**, select a **Project** and enter a **Requirement**. In a fresh simulated owner workspace with no pools, **Create task** automatically links the single Linux node if it passes all checks. Typing or selecting a project makes no changes. The task opens for plan review. Approval and starting a run are separate actions.

Change the preference in **Compute → Default compute for new tasks**. Relay stores the pool ID and grant generation for this workspace and role in this browser. **Automatic** picks the only ready pool or prefers Linux when both are ready. If a saved grant is unavailable or replaced, choose a current pool in **Compute** or reset to **Automatic**. To change the pool on one task, revise its plan. A blueprint can require a specific pool.

Existing approvals stay bound to their original grants. Private workers, template runs and built-in sample jobs retain their own controls. See [the task walkthrough](workstreams.md#two-reviews) for the approval and run steps.

### First file

1. Choose **Add compute → Atlas cluster**. Select the second node, allow simulated dispatch and choose **Link compute**. Reload to see the linked pool. A failed report blocks the link. Changing nodes or refreshing the report clears consent.
2. Choose **Run first job**. Check **Duration parser** and the displayed pool, then choose **Queue job**. A single ready pool is preselected on opening. With multiple pools, choose one explicitly. A lost or replaced grant requires another choice. A real worker also requires separate cost confirmation.
3. Compare 3/8, 6/8 and 8/8. Inspect candidate-b, choose **Select result** and **Download duration.py**. The sample SHA-256 is `d7aedc448402fc14d024e706dc30f9ae62bbcad2484624cc66a23d6aec89679b`. Synthetic CI is optional. Selecting a file makes no publication.
4. Choose **Cancel job** and wait for release. The ledger retains the file. In **Compute**, disconnect and unlink. A stale grant requires an owner to reconnect. For a new sample in a previously used workspace, link a pool if needed and choose **New job**.

### Approval exercise with the CLI

1. In [the directory](http://127.0.0.1:8744/#profiles) choose **Atlas owner → Add compute**. Inspect **Legacy host**. Its kernel and module checks fail. Choose **Change target → Atlas cluster** and select only worker 2. Confirm simulated dispatch and choose **Link compute**. The inventory should show just that node. Open the row to inspect its last dispatches.
2. Submit from a second terminal. The first command shows the pool and its generation. A repeated creation with the same key and body returns the original ID. Use a new key for a new run.

```sh
./relay --profile atlas-operator pools
id=$(./relay --profile atlas-operator run invoice --pool cluster --key atlas-demo-01 --wait 15)
./relay --profile atlas-viewer status "$id" --json
```

3. Open the **operator** link printed on submission. Approve R1, pause, change the PO to R2 and resume. The discrepancy changes from $25 to $6. Verify zero receipts and zero spent units before approving R2. Leave **Drop response · lookup** selected and record the exception once. Inspect the recovered receipt and one spent unit. Clean up. The local Python worker exits and the ledger retains the receipt.
4. Switch to **Atlas owner → Compute**. Expand worker 2 to return to the run. Simulate a missed heartbeat. New jobs for this pool are blocked until **Reconnect**. Disconnecting retains the binding. Unlink requires a disconnected pool with no unfinished jobs. Revoking operator access blocks the operator's next request. Restoring access does not restore invalidated approvals.
5. Choose **Cedar owner**. Its inventory and jobs start empty. Add **Cedar Linux**, explicitly select the node and permit simulated dispatch. Queue a duration parser job on that pool and compare the candidates. The [CLI checks](cli.md#try-workspaces-and-compute-pools) also demonstrate a cross-workspace 404 and a viewer write refusal.
6. For Intermission, start a batch duration sweep and queue an urgent sweep **on the same pool**. Verify the original run continues after the urgent job. Try another pool to see that one pool cannot preempt its neighbor. The assignment is simulated. [Native timing data](intermission-window.md) uses a different controlled workload.

Stop the launcher with Ctrl+C. Local history persists under `.local/cloud`. Long stops can make a link stale. Reconnect explicitly. Starting a new controller cannot resurrect a terminated invoice process. If that context is missing, review or cancel the blocked job.

## Boundary and permissions

| Profile | Inspect jobs, receipts and compute | Queue, pause, resume, approve and publish synthetic results | Manage pools and operator access |
| --- | --- | --- | --- |
| Viewer | Yes | No | No |
| Operator | Yes | Yes | No |
| Owner | Yes | Yes | Yes |

The six profiles are local test identities. **Anyone with access to the demo can switch identities.** Keep it on a trusted machine. Profile names are public selectors. The UI and CLI never accept credentials. The [server](../server/compute.py) rejects missing, duplicate, unknown or revoked profiles. Every job, artifact, ledger and compute query is scoped in the API. Tenant and role cannot be supplied inside a job or pool body. Another tenant cannot read a job with a guessed ID. The browser never authorizes a command.

For isolated API testing with an existing protected `RELAY_OPERATORS_FILE`, cloud mode additionally requires the file's bearer identity to match both selector components on every request. This separate `.local/cloud-scoped` ledger accepts only Atlas or Cedar roles above. There is no credential UI or CLI in this mode. The application tests use a fixed synthetic identity. File rotation changes subsequent request access. Use the owner revocation operation to invalidate outstanding decisions. This is application-level scoping. There is no hosted login, SSO, independent database role per tenant, hostile-workload isolation or production security claim.

## API and scheduling contract

The [standard Fleet endpoints](fleet.md#operator-api) and models are shared. All workspace requests include exactly one `X-Relay-Profile` such as `atlas-owner`. Every POST needs an `Idempotency-Key`. The old entry points refuse the profile header.

| Endpoint | Semantics |
| --- | --- |
| GET /api/workspace | Current identity, access, compatible and rejected fixture targets, selected nodes, last heartbeat and current leases. |
| POST /api/workspace/compute | Owner submits action, pool_id and observed generation. The first link uses generation 0 and requires a nonempty list of owned node IDs in nodes. Only link, stale, disconnect, reconnect and unlink are supported. |
| POST /api/workspace/members | Owner changes operator_enabled. Retrying a committed request returns the current state without replaying the change. |
| POST /api/jobs | Manifest additionally requires pool_id. The UI sends the observed pool_generation. CLI submissions target the named currently ready pool. The first successful acceptance pins the pool and returns a run ID. |
| GET /api/jobs/{id} | The placement includes the current link status and the generation at admission or most recent compute turn. The history names each chosen node. The underlying emulator's local worker labels describe guest simulation separately. |

A simulated connector refreshes ready pools on scheduler ticks every ten seconds. After 45 seconds without a heartbeat the server considers the link stale. Dashboard reads cannot renew it. The manual missed-heartbeat control transitions directly to stale for testing. Future dispatch waits for the same pool. An operation already in flight can finish. Disconnect neither destroys a VM nor proves that its source is safe to drain.

The [Fleet transaction](../server/fleet.py) checks the selected pool, readiness, node ownership and per-workspace quota. A partial unique index in [PostgreSQL](../server/fleet.sql) enforces at most one live dispatch turn per simulated node. A turn also needs one of three controller slots, with a two-slot ceiling per workspace and one per run. Queue limits are eight active jobs per workspace and 24 globally. Only workspace counts are returned. A node slot counts a local operation, independent of the displayed fixture vCPU and RAM. This is the same fair queue and reconciliation worker as Fleet. No second scheduler runs. Intermission additionally enforces one modeled priority allocation per workspace and pool. Human holds do not auto-resume.

Operator revocation advances every unfinished run's policy in that workspace. Disconnection or simulated staleness does so for the affected pool. Each preserves the current allow bit. Previous approvals fail the new version test. The cooperating [receiver](../server/publish.py) also checks the live link and generation immediately before committing, including after passive heartbeat expiry. Matching receipts can still settle after revocation. Missing receipts keep unclear outcomes held. Local cleanup and receipt lookup need no working node. Unlink preserves history.

## Production design still required

A customer would run a connector inside their trust boundary and explicitly select an installation, pool and worker set. Both sides would authenticate over an outbound, mutually authenticated connection using short-lived identities bound to workspace, cluster and grant generation. Keep provider credentials customer-side, outside the model, guest and Point. Accept only typed, allowlisted lifecycle requests for Relay-created objects carrying matching ownership labels. Check scope, generation, expiry and budget before each operation. Deduplicate by immutable intent and reconcile unknown outcomes by identity. Revocation should stop new leases, fence late writes at the destination and allow scoped historical lookups. No generic command transport is needed. Such a connector, general-purpose enrollment, metering, shared-pool disaster recovery and a hosted service are outside this release.

## Licensing

The [Virtax licensing page](https://virtax.dev/license/) distinguishes Apache-2.0 SDKs, CLI and API from the source-available core under PolyForm Noncommercial with a small-company exception. The exception requires **both** fewer than 25 employees and contractors across the group and less than US$10 million in prior-tax-year revenue. Larger companies should check the commercial terms, including for internal use. The separate nonproduction evaluation is limited to 30 consecutive days. Review the [license for the pinned release](https://github.com/boxd-sh/virtax/blob/v0.1.25/LICENSE) for the exact terms. Customer-owned compute does not itself establish license eligibility. Relay uses the Python SDK and does not bundle the Virtax core.

## Recheck locally

```sh
./demo --test tests/test_cloud.py tests/test_compatibility.py tests/test_cli.py
npm --prefix web test
npm --prefix web run build
```

For a full [CLI and Chrome walkthrough](../scripts/browser-cloud.cjs), extract the ZIP into a fresh directory. Run `./demo --cloud --port 8758` there, then `node scripts/browser-cloud.cjs` from that same directory in another terminal with Chrome installed. The walkthrough expects empty workspaces and only exercises bounded local fixtures. Its final checks require both pools unlinked, no active jobs and restored operator access. Keep prior runs in their existing directory.
