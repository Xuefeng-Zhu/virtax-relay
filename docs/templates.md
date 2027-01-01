# Review a template, then validate a delivery

A workspace owner sets inventory rules once. An operator supplies synthetic order and delivery counts. Relay saves half the reconciliation, pauses, and uses the original rules after an explicit resume. A completed computation can report a failed business check.

**Local workspace preview only.** Python computes and verifies real JSON reports. The pool, node assignments and identities are simulated. The checkpoint is a PostgreSQL record of partial work. It has no VM memory or provider Point. For the separately recorded native trials see [evidence](evidence.md).

## Try it

Start [Relay locally](../README.md#run-locally) with `./demo --cloud --port 8744`. Open [Try sample](http://127.0.0.1:8744/?profile=atlas-owner#/fleet). If needed, choose **Add compute → Atlas cluster**, select one worker, allow simulated dispatch and **Link compute**. Leave the pool connected.

1. As **Atlas owner**, open **Search → Templates → New template**. Name it `office-stock`. Use the defaults of at most 2 short, 0 extra and 1 mismatched item. Choose **Save draft → Review draft → Activate version**. Revise an incorrect draft before activation. A revision saves a new version and invalidates the previous draft.
2. **Switch workspace → Atlas operator → Search → Templates → Run template**. Keep PAPER at 20 ordered, 18 received and PENS at 12 and 12. Inspect the selected pool, then **Start run**. The first item is checkpointed. Leave the run paused.
3. Switch to **Atlas owner**. In **Templates → New version**, set **Total shortage** to 1. Save, review and activate v2. Return as operator and open the original run in **Templates → Recent runs**. Choose **Resume → Download report**.
4. Use **Restore checkpoint → Confirm restore → Resume**. The same run ID now has generation 2. Download again and compare the SHA-256 values. The report intentionally omits volatile metadata. Placement, deadline, generations and events stay in the run record.
5. From the library, start v2 twice. Resume each run and inspect its report. Change only PAPER received on the last run.

| Version | PAPER received | Shortage / limit | Expected report |
|---|---:|---:|---|
| v1, including replay | 18 | 2 / 2 | Pass |
| v2 | 18 | 2 / 1 | Fail |
| v2 | 19 | 1 / 1 | Pass |

Viewers can read the catalog, inspect runs and download verified reports from their own sample workspace. The CLI has two read-only commands. Copy the full `tr_…` ID from the list or run page.

```sh
./relay --port 8744 --profile atlas-viewer templates --json
./relay --port 8744 --profile atlas-viewer template-status "$RID" --json
```

A report contains the engine, local runtime, version, template digest, input hash, lines and observed checks. The server checks row balances and independently recomputes totals. The browser checks the exact bytes against the run's SHA-256 before saving. A failed limit remains visible and downloadable. A failed integrity check blocks release.

## Boundaries

- One fixed engine, `inventory-v1`. Choose 2–8 unique SKUs from PAPER, PENS, FOLDERS, LABELS, TAPE, BOXES, CLIPS and NOTES. Each order is 1–10,000 units, received 0–10,000, all integers. Shortage and surplus are summed separately. Choose 1–3 unique checks. No uploads, expressions, paths, remote calls, model or external effects. JSON input is capped at 8 KiB and output at 4 KiB.
- Owner review binds the normalized checks, engine, workspace, name and version. Owners may review their own drafts. Only the currently active version accepts new work. Changing a version keeps old runs pinned. Rows sort by SKU before hashing. An immutable checkpoint binds the run, template digest, normalized input hash and computed prefix.
- Same Fleet slot and node selector as the sample jobs. Each short CPU turn commits with its events under Fleet's placement lock. There is no slot held during a pause. Template admission checks ordinary queue pressure and has its own limit of two active runs per workspace. The catalog allows 100 saved versions and lists the last 50 runs. The deadline is 15 minutes from launch including pauses, with at most 16 generations. Expiry prevents further execution. Completed reports stay in the local ledger.
- Operator revocation or pool grant changes block affected pending runs. Restoring requires a saved checkpoint, current authority and an explicitly reviewed ready generation of the same pool. Resume is separate. Without a checkpoint, cancel and start a fresh run. An operator who lost access needs an owner to act. Profile switching is trusted local testing. It provides no production authentication.
- Only the sample controller registers these routes. Use the existing workspace profile and a stable Idempotency-Key for each POST. GET `/api/templates` lists the catalog and runs. POST `/api/templates/draft` or `/activate` creates or activates a version. POST `/api/templates/runs` pins the version, inputs and linked pool. GET `/api/templates/runs/{id}` returns progress. POST its `/actions` for resume, restore or cancel. GET its `/artifact` for the current completed generation. After an ambiguous reply, check history before any new intent. Reusing an accepted key with different content fails.
- Cancel active work before disconnecting a sample pool. Stop the launcher with Ctrl+C. Keep or discard the isolated test copy as needed. No cloud host is involved.

## Fresh browser acceptance

In a clean extraction with Chrome installed, start `./demo --cloud --port 18766`. From the same directory in a second terminal run `node scripts/browser-templates.cjs 18766`. Use an empty sample ledger. The script exercises the web UI, downloads JSON, checks actual hashes with the read-only CLI and tests two workspaces. For the API and rule tests run `./demo --test tests/test_templates.py tests/test_template_rules.py tests/test_cli_templates.py`.
