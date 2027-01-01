# One run across the terminal and browser

Start a synthetic invoice job from the terminal. A person reviews it in Fleet. Use the same run ID to check what changed while the worker waited and which receipt survived cleanup.

## Try it locally

Use the [local prerequisites](../README.md#run-locally). In a new checkout leave `RELAY_OPERATORS_FILE` and `RELAY_DATABASE_URL` unset. Start the private controller in terminal 1.

```sh
./demo --fleet --port 8744
```

In terminal 2, from the same project directory, pick a public label for this exercise. Keep it unchanged for a retry. Choose another label for an independent run.

```sh
intent=po-demo-01
id=$(./relay run invoice --key "$intent-create" --wait 15)
./relay status "$id"
```

Open the printed URL. The path ends with `#/fleet/` and the full run ID. Check the $25 quantity difference, then choose **Approve R1**. Wait for **Record exception** to appear. Leave it untouched.

```sh
./relay pause "$id" --key "$intent-pause" --wait 15
```

Choose **Change PO to R2** in the browser and wait for **Current PO · R2**. Check the paused worker and the independent destination before resuming.

```sh
./relay status "$id" --json
./relay resume "$id" --key "$intent-resume" --wait 15
./relay logs "$id" --json
```

The worker version changes from 1 to 2. The invoice remains at $180. The variance falls from 2,500 to 600 cents. Look for `stale_approval`. The UI withholds submission. There is no receipt, spent unit or held unit at this step.

Review the changed line, choose **Approve R2** and keep **Drop response · lookup** selected. Choose **Record exception** once. After the lookup confirms the receipt, choose **Clean up** and confirm.

```sh
./relay status "$id" --wait 15 --json
./relay logs "$id" --json
```

Expect `status=completed`, `outcome=confirmed`, `receipt_by_lookup=true`, one spent unit and zero held. The same receipt and ordered events remain available. Ctrl+C stops the launcher. Local history stays under `.local/fleet/`.

## Try workspaces and compute pools

Stop the first launcher and start `./demo --cloud --port 8744` with the same local prerequisites. This simulation uses a separate history in `.local/cloud/`. Atlas and Cedar each have three selectable identities. Anyone with local access can choose any enabled profile. Keep the demo on a trusted machine. It makes no connection to a cloud account or worker.

In the second terminal, check which workspace you selected and open the compute URL printed by the second command.

```sh
./relay --profile atlas-owner workspace
./relay --profile atlas-owner pools
```

On first use there are no linked pools. As owner, link the Atlas cluster in the browser and choose at least one node. The owner manages compute and operator access there. Once `cluster` is ready, submit as operator and inspect as viewer.

```sh
./relay pools --profile atlas-operator --json
id=$(./relay --profile atlas-operator run invoice --pool cluster --key atlas-po-01 --wait 15)
./relay --profile atlas-viewer status "$id"
./relay --profile atlas-viewer logs "$id" --json
```

Each printed link preserves the selected profile, for example `/?profile=atlas-viewer#/fleet/<run_id>`. The owner and enabled operator can pause and resume. A viewer has read-only access. These two checks should fail with exit code 3, first HTTP 403 for a write, then HTTP 404 for a run outside Cedar.

```sh
./relay --profile atlas-viewer pause "$id" --key viewer-test-01
./relay --profile cedar-owner status "$id"
```

Use `atlas-owner`, `atlas-operator`, `atlas-viewer`, `cedar-owner`, `cedar-operator` or `cedar-viewer` on **every** command. The CLI sends that literal `X-Relay-Profile` selector on every request, including polls. It never saves a profile. On `run`, pair it with one explicit `--pool cluster` or `--pool linux`. Keep the profile, pool, key and task unchanged for a retry. A new submission to an absent or offline pool returns HTTP 409. Existing jobs stay bound to the chosen pool.

`workspace` reports operator access and ready pool IDs. `pools` shows the current generations, active jobs and dispatch slots in use. An idle slot can coexist with a paused job. The job's `placement` shows the last dispatched node and generation, or a null node and admission generation before first dispatch. Its pool status reflects the current connection. The `actions` list shows what Fleet currently permits for that role.

## Check the outcome independently

| Evidence | What it tests |
| --- | --- |
| [CLI and Chrome run](../results/cli/browser.json) | Run `b647a8ee` was submitted twice with the same key. The UI opened that one run. A test-only read of the independent SQLite store found R2 with zero exceptions before reapproval. After cleanup it held one exception and receipt `po_c0e5f230…`. All 45 events matched the API. |
| [Separate API trial](invoice-proof.md) | The harness deliberately submits the stale binding. Fleet denies it before any exception POST. In a second case an unsupported lookup leaves a unit held even after cancellation. |
| [Saved trial checks](../results/cli/offline.json) | `./relay verify` runs the nine original checkers offline. Four use recorded native measurements and five use local records. These unsigned records establish internal consistency. No VM starts. |

![Same synthetic invoice run with its exact R2 receipt expanded after a lost reply](cli-receipt.png)

For the [browser acceptance](../scripts/browser-cli.cjs), use a **fresh extraction** with Chrome installed. Start Fleet as above and run `node scripts/browser-cli.cjs` in the second terminal instead of the manual steps. The harness requires an empty local queue in the same directory. It writes through the CLI and UI, opens the receiver database read-only for the two independent checks and releases the worker. Use `RELAY_CAPTURE_DIR` for screenshots.

For a fresh no-key test without a browser or running controller, this command exercises real Fleet admission after a lost acknowledgement and runs both [invoice trials](../scripts/invoice_trial.py) with [verification](../scripts/verify_invoice.py). It uses temporary stores and synthetic data.

```sh
./demo --test tests/test_cli.py::test_real_fleet_lost_creation_ack_and_replay tests/test_invoice_trial.py::test_fresh_local_invoice_cases
```

## CLI contract

- `./relay [--port 8744] [--profile PROFILE] COMMAND` talks directly to the existing [Fleet API](fleet.md#operator-api) at `127.0.0.1`. No redirects, proxy, token input, local inference or cloud calls. Omit `--profile` and `--pool` for ordinary `--fleet`. Ordinary Fleet with `RELAY_OPERATORS_FILE` requires the authenticated UI. Protected cloud mode is API-only. The CLI only supports the trusted local demos.
- `run invoice`, `run fee` and `run duration` submit fixed fixtures with one synthetic effect unit and a 900-second deadline. `pause RUN_ID` and `resume RUN_ID` use Fleet's existing actions. The scheduling policy creates coding Points automatically in the emulator. Invoice pause waits in a live local process with zero Points. Selection, approvals, submission, receipt lookup and cleanup stay in the UI.
- Writes require `--key` with 8–128 ASCII letters, digits or `._:-`. This is a public idempotency label. Never put secrets in it. Each intent sends one POST. For an unknown acknowledgement inspect the original ledger first. Reuse the same key, arguments and workspace for an explicit retry. A different key can create another job. A replay may return an existing run in a later state.
- Without `--wait`, HTTP 202 gives an ID and `outcome=unobserved`. `status` and `logs` read one snapshot. With `--wait SECONDS` the CLI polls GETs until review, pause, blockage or settlement. A write waits for its expected state and reports a conflicting observation. The read window starts after admission, up to 120 seconds. Each request has a five-second ceiling. Polling never sends another command.
- Successful writes print the ID to stdout. Human diagnostics, links, status and event text go to stderr. `--json` returns one object on stdout including on failures. When the ID is known, failures retain it and the URL. `review` calls for a human decision. `pending` is an in-flight delivery. `unknown` requires operator review. `confirmed` means the ledger holds a matching receipt. Check the separate job status for cleanup.
- Exit codes are **0** for accepted or observed, **1** for failed offline checks, **2** for usage, **3** for HTTP refusal, **4** for timeout, **5** for transport or invalid response and **6** for unknown effect, blockage or unexpected settled state. `accepted=null` means the POST acknowledgement was unavailable. A later read failure retains `accepted=true` after a valid acknowledgement.

The [native adapter](native.md) requires an explicitly configured Linux worker. Neither this local flow nor `verify` exercises a live cluster.
