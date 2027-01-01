# One shipment export, two independent reviews

The shipping team downloads the filtered order list for reconciliation. The current exporter only includes the visible page. Relay can take a short requirement, reproduce the loss in Chrome, send the missing orders to a coding agent and test the resulting code before asking a person to approve it.

## Choose the agent CLI

For a different CLI, use [two local adapter profiles](agent-cli.md). Replace `--confirm-vibe-pro` in the example with `--agent-config /absolute/path/to/profiles.json`. Review the coding and QA assignments, the zero-cost restrictions and the exact plan before granting a run. No Vibe installation is required for custom adapters. Provider-specific instructions below apply to the built-in example.

## Start a private trial with the built-in Vibe adapter

Use a trusted Mac or Linux development account with [Relay's prerequisites](../README.md#run-locally), Chrome, Python with SQLite, and an already signed-in Mistral Vibe Pro CLI with included allowance and pay-as-you-go disabled. This route uses the installed Vibe 3.2.9 billing adapter and CLI. It stops if eligibility cannot be verified. Leave `RELAY_DATABASE_URL` and `RELAY_OPERATORS_FILE` unset. Use the [fixed comparison](order-acceptance.md) if you want to run entirely offline.

Run `./demo --cloud` once to install the local dependencies and build the web UI, then stop that server. From the repository root, in an interactive terminal, use the Python environment selected by the launcher.

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
"$PYTHON" -m server.order_broker --port 8788 --confirm-vibe-pro
```

1. Open [Relay](http://127.0.0.1:8788/). Choose **Open projects → Create order task → Live coding agent** in Atlas as the sample owner.
2. Describe a filtered CSV export in one line of 12–260 characters. Use public synthetic content only. For example, “Reconcile all filtered shipments from any page. Put Order ID, Total, City and Customer in that order. Keep Chinese names and quotes intact.” Adjust the required columns to match. The displayed contract governs the test. It cannot check requirements outside this scope.
3. In a new workspace, choose **Connect compute → Inspect Atlas Linux**, select the sample node, consent to simulated dispatch, then **Link compute**. Save and approve the spec. No model has run yet.
4. Copy the displayed authorization line into the same running terminal. Inspect the task, columns and allowance. Type `CONFIRM SYNTHETIC` only if they are correct. Within five minutes, click **Start agent run**. The grant is specific to that task and spec digest. Restart the broker for another grant.
5. **Agent activity** shows the QA probe, the browser observations, the shortfall, the feedback handed to the coder and each model session. **Review** compares actual checks. **CSV files** contains the captured downloads. The preview replays the validated export settings with a local adapter. **Changes** shows the patch.
6. The owner can approve a passing exporter for local export. Only then is **Download PR draft** available. It contains the source, runnable local app, exact diff, evidence and sample CSVs. Nothing is submitted to GitHub. The offline verifier for the two fixed alternatives has a different contract.

## What runs

* The QA planner chooses one of three additional paginated journeys. A separate Playwright runner starts the Python/SQLite app on loopback, downloads five CSVs, checks list pagination, tests the viewer UI and verifies HTTP 403. Only the bounded browser program can operate the app.
* A fresh QA session receives the synthetic reference orders, requested fields, browser files and viewer status. It gets no candidate code or pass flag. It reports pass or repair, missing order IDs and the first shipped file's shortfall in cents. Relay recomputes the result from independent expected rows and exact CSV bytes. Disagreement stops the run.
* The coding session gets the requirement, previous synthetic exporter and observed failures. Only a three-line Python edit is allowed. Relay parses the header, pagination argument and field projection and emits canonical Python from those choices. A new app runs that exporter. If the first patch still fails business checks, the same loop allows one more edit. Invalid model output or unclear execution stays held for inspection.
* The baseline, first patch and optional repair each have a durable attempt reservation. One planning call, up to three separate QA reviews and up to two coding calls give a maximum of six included sessions. Each model invocation has a recorded intent, a fresh allowance check and a one-turn tool-disabled CLI process. No raw CLI history is included in the report. Returned cost fields are CLI observations, not billing receipts.
* The broker uses a separate local ledger under `.local/order-agent`. The linked node, workspace roles and six Northwind orders are synthetic. Browser execution and code changes are real and local. A POSIX fork checks source isolation **after** QA. No native VM or Virtax Point is used. The development owner is a switchable sample profile. Use a private machine and keep the loopback server private.

## Recheck without a model

Run `./demo --test tests/test_order_loop.py` with Chrome installed. These tests use scripted model responses, including a second coding attempt and an incorrect QA pass. They run the browser, PostgreSQL ledger and approval gates. The [browser walkthrough](../scripts/browser-order-agent.cjs) has separate `prepare`, `start` and `review` phases. Only `start` dispatches an authorized live request. It never selects the resulting patch.
