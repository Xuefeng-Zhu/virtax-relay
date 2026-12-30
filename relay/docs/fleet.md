# Run independent agent jobs

Use the same local queue for [invoice reconciliation](invoice-proof.md) or code changes. Invoice review runs in a local Python child. Code branches run in the emulator.

## Optional priority scheduling

[Intermission](intermission.md) adds an operator-only `priority` of `batch` or `urgent` to duration fixtures. These compute-only sweeps run in one simulated allocation per tenant, keep the operator pause separate from a scheduler hold and clean up automatically. The ordinary workflow below omits the field.

## Try the coding workflow

A maintenance window starts while one team is testing a duration parser and another is reviewing a fee change. Put the parser to sleep. Compare two fee patches, lose the worker holding the better one, then authorize only the recovered, retested file. The parser can resume on its own schedule.

## Try it in five steps

Use the [local prerequisites](../README.md#run-locally). Leave `RELAY_DATABASE_URL` and `RELAY_OPERATORS_FILE` unset for the single-operator demo.

```sh
./demo --fleet --port 8744
```

1. Open [Fleet](http://127.0.0.1:8744/#/fleet). Choose **New job**, leave the duration task selected and choose **Queue job**. Click **Pause**. Relay finishes the current step, hibernates each branch and gives up its dispatch slot.
2. Queue two separately named **Parking fee** jobs. Choose **Recorded model replay** on one and **Local fixture** on the other. Both run locally. The recorded mode reads the two expressions from the [native agent trial](../results/agent-point/trial.json) after checking its SHA-256. Neither mode calls a model.
3. Open **Approvals** and find the recorded job under **Choose a result**. Open it and compare **Tests** and **Diff**. The starting fee function passes 2/9 groups. Candidate A passes 7/9 and charges 6,000 cents for a full day. Candidate B returns 1,000 cents and passes 9/9, including an independent threshold oracle over all 1,441 inputs. Focus candidate B and choose **Test worker loss**. Watch the generation change, then look in **History** for the recovery followed by a new patch and test result.
4. Choose **Select result** and **Approve exact revision**. Revoke and grant reporting. Approve again under the new policy. Leave **Drop response · lookup** selected and choose **Publish to test CI**. Observe the original receipt, one spent unit and no residual hold. The receiver uses a separate local process and database. This has no effect on GitHub.
5. **Clean up** releases the published job's machines and Points. Download the selected file even after cleanup. **Cancel job** on the second fee job. **Resume** the parser, inspect its retained tests, then cancel it. Ctrl+C stops the local services. The ledger persists in `.local/fleet/`.

[Desktop comparison](fleet.png) · [Mobile tests](fleet-mobile.png) · [Receipt and recovery](fleet-receipt.png) · [Browser assertions and recorded binding](../results/ui/fleet.json) · [Inbox and keyboard controls](ui.md)

For the automated walkthrough, run `node scripts/browser-fleet.cjs` from this directory with Chrome installed and the launcher above running. The script creates three jobs, uses the recorded replay for both fee jobs, and releases all three on success. It never selects another job by title alone. To save fresh screenshots set `RELAY_CAPTURE_DIR` to an empty output directory. The [four-job benchmark](fleet-benchmark.md) separately tests overlapping dispatch and measures one versus two slots.

## Operator API

Every POST requires a new `Idempotency-Key` for a new intent. Keep the same key, target and JSON when retrying an uncertain response. Keys are unique per tenant across both endpoints. An accepted request returns HTTP 202 and `{"id":"run_…"}`. Read the job to find the actual outcome. The browser holds an unresolved intent in tab memory. Check the ledger before repeating an action after reload.

Fleet reserves the prefix `relay.ui1:<tenant>:<role>:<uuid>` for its browser requests. The server checks the tenant and role against the authenticated operator before accepting a retry. The tab locks on detecting a scope change. This guard does not identify two people with the same scope. API clients can continue using ordinary keys.

```sh
curl -fsS http://127.0.0.1:8744/api/jobs \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: tutorial-fee-01' \
  -d '{"title":"Cap daily charges","task":"fee","model":"recorded","budget":1,"deadline_seconds":900}'
```

| Request | Meaning |
| --- | --- |
| `GET /api/jobs` | Visible jobs, role, tenant, dispatch utilization and admission limits. Each job lists available actions, the confirmed `receipt_id` if present and `unresolved` for a sent reservation awaiting confirmation. A closed job may still have a hold. |
| `POST /api/jobs` | Queue a closed manifest. Title 1–64 characters, task `duration`, `fee` or `invoice`, model `fixture` or fee-only `recorded`, budget 1–2 synthetic effects, deadline 60–3,600 seconds from admission. |
| `GET /api/jobs/{id}` | Job, chronological events and [run snapshot](api.md). CI HEAD is a separate advisory read. Approval and commit independently recheck the base. |
| `POST /api/jobs/{id}/actions` | Send an `action` and only its binding fields below. Poll until completion or review. |
| `GET /api/runs/{id}/artifact` | Exact selected code file. Returns 404 for invoice jobs or until file selection. |

| Action | Other fields |
| --- | --- |
| `pause`, `resume`, `cancel`, `cleanup`, `grant`, `revoke`, `reconcile` | None. Lookup binds to the original sent publication. |
| `advance` | Paused invoice only. Send `base_revision` for R1. The independent receiver allows the fixed R1 to R2 change once. |
| `worker_loss` | `branch_id`, `generation` of a running branch before selection. One injection per job. |
| `select` | Same two fields plus `artifact_sha256` from a passing candidate. Permanent. |
| `approve` | Selection fields plus `policy_version` and `base_revision` from the live run and CI target. |
| `publish` | Approval fields plus the latest successful `approval_id`. Optional `simulate` is `normal`, `lost_ack` or `unknown`. |

For invoice review, send `task: "invoice"` and `model: "fixture"`. There is no file selection. Get `branch_id` and `generation` from the main branch. Use `branch.state.revision` as the base and `branch.state.sha256` as the artifact hash. The latter binds the full document and its reconciliation result. Compare the base to `run.invoice.revision` before approval. The synthetic exception register uses `po/exception` in place of `ci/publish`. Pause releases the slot while the Python process waits. Resume rereads the current PO. One process and zero Points are allowed per invoice run. On process loss, review the ledger and cancel the job. A new process cannot claim to hold the prior memory. A dispatched operation can still be reconciled by receipt.

Unknown paths, shell commands, user-supplied tests, expressions and model endpoints are outside the manifest. The server fixes the logical workspace, output, oracle and resource bounds. There is no checkout of a private repository. Fleet disables the lower-level run mutation endpoints. The [synthetic account file](agent.md) switches the launcher to a separate `.local/fleet-scoped/` ledger. Operators control their tenant. Readers can inspect it. Agents can queue fee jobs and inspect their tenant's fee runs. Roles are checked on retries too. Unknown or hidden resources return 404. Conflicting actions return 409, malformed bindings 422 and full admission 429 with Retry-After.

## Scheduling and interruption

* **Admission** counts all jobs through cleanup, including paused jobs, reviews and published jobs still holding resources. The limits are eight per tenant and 24 total. Each coding manifest allows at most three live machines, three Points, one simulated replacement and one operation in flight per run. An archived receipt lookup must also fit admission.
* **Dispatch** defaults to three operation slots, at most two per tenant. Choose the eligible tenant with the oldest last turn, then the least recently served job, breaking ties by creation time. A slot covers one operation or reconciliation attempt. A sleeping VM, operator review and pending retry timers occupy no slot. The displayed position is the order of waiting work visible to this tenant. Other tenants and retry timers can affect actual service order.
* **Coding placement** in the emulator starts on local-01. An injected loss fences the old generation under the same run lock used by authorization. The recovery path requires a verified, shared-ready simulated Point on the branch's current lineage. It validates ownership, contents and replacement identity on another simulated worker. A missing or changed Point blocks recovery. The graph retains the replay gap. A branch restored before its test edit runs that bounded edit again. Recovery time covers the recovery operation through verification, excluding the subsequent retest. Source drain remains unverified.
* **Restart** uses one local controller per data directory. PostgreSQL records each intended step, dispatch and outcome. Session locks release on disconnect. The next scheduler reconciles any pending operation before progressing. Never infer that a lost reply means a create or HTTP publication failed.
* **Cancel and deadlines** revoke publication, skip unstarted work and reconcile dispatched operations before resource removal. A deadline is checked at admission to the publication gate and again by the receiver under the run lock. It cannot reverse an acceptance. Cleanup is asynchronous and retains evidence. If the controller is down it resumes cleanup on restart. Unclear external outcomes retain their budget even after cleanup. Only a matching authoritative lookup can settle them. See the [receiver races](ci.md).

This mode schedules emulated machines and bounded local processes. It does not provision capacity, measure CPU or memory, run live inference, or demonstrate native failover. Slots count operations. They do not estimate cloud spend. History is retained without pagination or pruning. Shared production use would require independent tenant isolation, identity and credential brokerage, real repository-specific transactional guarantees, durable infrastructure monitoring and a tested HA design. The [read-only native observer](worker-observation.md) always leaves recovery to an operator. See [queue implementation](../server/fleet.py), [catalog and plan](../server/jobs.py), [schema](../server/fleet.sql) and [concurrency tests](../tests/test_fleet.py).
