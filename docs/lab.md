# More local experiments

Use the [local prerequisites](../README.md#run-locally). All commands below use synthetic workloads. Start launchers separately and stop each server with Ctrl+C. Keep the default loopback binding.

## Compare code changes

In [Fleet](../README.md#run-locally), queue a duration job and pause it. Queue two parking jobs. On the **Recorded model replay** job compare the tests and diff. **Test worker loss** on candidate B, then **Select result** and **Approve exact revision**. Drop the response to **Publish to test CI**. Check the receipt, clean up the job and download the verified file.

The queue schedules independent synthetic workspaces on the local emulator. It runs the actual Python tests. The recorded mode reuses two archived DeepSeek proposals and makes no network request to a model. A separate HTTP receiver owns its own SQLite transaction. No real repository is modified. The automatic loss test fences generation 1, restores CP 03, replays one edit and checks generation 2 before selection.

[Five-step walkthrough and API](fleet.md) · [Mobile](fleet-mobile.png) · [Four-job benchmark](fleet-benchmark.md) · [175-second demo guide](demo.md)

![Two candidate branches share a starting Point. The tested patch caps the daily fee.](fleet.png)

## Failure experiments and saved controls

| Goal | Command | Recorded outcome |
| --- | --- | --- |
| Verify the changing PO and both lost replies offline | `python3 -I -S scripts/verify_invoice.py` | [Two local trials](../results/invoice/trial.json). Each recorded one R2 exception. Only a matching lookup settled the reservation. |
| Verify the live native coding agent offline | `python3 -I -S scripts/verify_agent_point.py` | [37 host events](../results/agent-point/host.jsonl) matched the [controller journal](../results/agent-point/trial.json). All trial resources were released. |
| Crash the controller after the HTTP service commits | `./demo --proof` | [8 checks](../results/ci/trial.json). PostgreSQL and a separate SQLite receiver reconciled one acceptance and one charge. A different run with lookup disabled stayed held. |
| Change the target after approval and delay delivery beyond timeout | `./demo --races` | [Four local races](ci.md#race-a-repository-writer-and-a-delayed-publication). A stale base was refused. One late request committed after an empty read. Two unresolved denials stayed held. [Trace](../results/ci/races.json) |
| Try approval and recovery in the console | `./demo --ci --port 8743` | [Open locally](http://127.0.0.1:8743) · [Walkthrough](ci.md). The local emulator fences the failed generation, recovers a verified Point or blocks if none qualifies. |
| Exercise one resident coding process and its cold control | `./demo --resident --output output/my-resident` | Fixture edits by default. [The recorded live run](resident.md) used free DeepSeek over OpenCode, reached 9/9 test groups and distinguished the original process from a new one opening the same session. |
| Measure five local restarts alongside prior native observations | `python3 scripts/benchmark.py --samples 5` | [Bounded benchmark](../results/benchmark.json) · One run per checkout, 1–10 samples, 30 s default deadline. |

**Evidence boundary.** The native agent ran inside a single-worker Virtax guest. OpenCode brokered the model calls on the Mac. The console uses a separate emulator for the agent replay and automatic worker-loss recovery. The cross-worker tests used distinct workloads. External actions use synthetic accounts only. The CI receiver runs in a real second process with a private HTTP socket and its own database. No real repository is published.

[Desktop recovery](ci.png) · [Phone](ci-mobile.png) · [Blocked recovery](ci-blocked.png) · [175-second demo guide](demo.md)

## Try the agent task

Run `./demo --agent --serve` to replay two recorded OpenCode / Sybil DeepSeek patches against a fresh private PostgreSQL ledger. Open the printed address and sign in using the temporary operator token file shown in the terminal. Compare **main** and **capped**, inspect the failed full-day test and download `fee.py`. Ctrl+C closes the private review environment. The replay uses an emulator and makes no model calls.

[Agent walkthrough and permissions](agent.md) · [Live model evidence](../results/agent/trial.json) · [Phone](agent-mobile.png) · [Recording plan](demo.md)

![Recorded proposals replayed locally](agent.png)

The single-run emulator repairs a duration parser. The baseline reads `250ms` as 15,000,000 milliseconds. A partial patch fixes that case but rejects `1m30s`. The full fix handles both.

![Relay local emulator showing three branches, test outcomes and a shared run policy](console.png)

## Single-run console

Run `./demo` and open [the console](http://127.0.0.1:8741). The default sample starts on a new ledger. Use `./demo --empty` to skip seeding. History persists under `.local/emulator/`. Use one controller per data directory. Clean up each run to release its machines and Points.

## Try the failure case

1. In the sample, select **quick-fix** in the graph. Compare the failing compound inputs with **full-fix**. Open **Patch** to see changed lines and **Machine** for the memory marker, progress and file hash. On a phone, tap a branch to switch the result column.
2. Under **Run policy**, turn off **Allow mock reports**. The existing report has consumed one of two units.
3. Select **Restore**, choose **CP 01** and confirm. The branch returns to 3/8 tests in generation 2. **View evidence** shows what matched and the policy, budget and receipt count observed during restore.
4. Choose **Send mock report**, enter a new key and send. Relay denies delivery. The earlier receipt stays in **Effect receipts**. Turn reports back on and reuse `build-report` to see the original receipt without another charge.
5. Try **Unknown outcome** with a fresh report key to hold the remaining unit for manual review. A new report on another branch will then exhaust the shared budget. All deliveries are synthetic.
6. Choose **Select result** and pick **full-fix**. Relay reinspects the candidate, checks it against the trusted fixture and pins the exact passing `duration.py`. Download it or use **Export JSON** to inspect the full run. No VM state is merged.

For a blank run choose **New run**, then **Checkpoint**, **Fork** and **Apply patch**. Fork the same Point twice to compare the quick and full fixes. Selection is permanent within a run. [Mobile restore example](restore-mobile.png)

## Keep the same machine through a break

Open **Machine → Hibernate** on a running branch. Reload the page. The sleeping branch keeps the last test observations, loses its worker assignment and cannot run new commands or send reports. Other branches can still work. Revoke reporting in **Run policy**, then choose **Wake branch**. Open **Machine → Wake evidence** to compare the machine ID, progress, file hash and current policy. Wake keeps the generation. Restoring a checkpoint creates a new machine and advances the generation.

[Asleep on mobile](asleep.png) · [Verified wake in the emulator](wake.png) · [Stale restore denial](denied.png)

## Regression tests

From the project root run `./demo --test`, then `npm --prefix web test`. For Chrome checks, see [CLI and Fleet](cli.md#check-the-outcome-independently) and [operator acceptance](ui.md#local-acceptance).

The [browser recovery checks](../results/browser-recovery.json) inject a lost acknowledgement and delayed HTTP responses in one Chrome tab. They verify request identity, fork selection during revocation, live operation details and policy freshness.

To repeat the UI checks with Chrome installed, run these commands against the default local emulator. They create synthetic runs. The recovery script deliberately injects one HTTP 503. Each successful result lists the checks and the resulting URL.

```sh
web/node_modules/.bin/playwright-cli -s=relay-check open http://127.0.0.1:8741 --browser=chrome
web/node_modules/.bin/playwright-cli -s=relay-check run-code --filename scripts/browser.js
web/node_modules/.bin/playwright-cli -s=relay-check run-code --filename scripts/browser-recovery.js
web/node_modules/.bin/playwright-cli -s=relay-check close
```
