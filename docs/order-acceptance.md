# Which orders should an admin receive?

An admin filters orders by **Shipped** and clicks **Export CSV**. The list shows two orders on the first page and a third on the next. Someone using the file to reconcile every shipment will miss $55.00 if it only contains page one. Someone exporting one page for a spot check would receive an extra order if it contained all three.

For a fresh Vibe patch and separate QA sessions, use the [live order broker](order-agent.md). The steps here exercise the two fixed exporters offline.

## Run the review

1. With [the local prerequisites](../README.md#run-locally) and Chrome, run `./demo --cloud --port 8744`. Open [Relay](http://127.0.0.1:8744/) and choose **Open projects → Create order task** in the sample Atlas owner workspace.
2. **Project** is already set to Northwind Orders. Enter “Export all matching shipped orders as CSV” in **Requirement** and choose **Create task**. Review the **All matching orders** default and [default compute](cloud.md#default-compute-for-new-tasks). The text is saved for review. To change which rows qualify, use **Edit plan**. Choose **Approve spec** to record the requirement, scope, source pins and grant generation. Click **Run candidates** separately.
3. Open both previews. Compare the files downloaded from page one, then click **Next** and export again. The shipped CSV contains a comma in a customer name. Switch to **Pending** to inspect Chinese characters and embedded quotes. Switch to **Viewer** to check that the list remains readable and export disappears. The automated browser also requests export as a viewer and verifies HTTP 403.
4. Read **CSV files** for the actual downloads captured during evaluation and **Changes** for the proposed patches. Select **B** and download its local PR draft.
5. Choose **Revise spec → Current page only → Save new version** on that same task. Approve again, run again and select **A**. The previous selection and draft remain under **Runs**.

| Required scope | Shipped page 1 | Shipped page 2 | Eligible exporter |
| --- | --- | --- | --- |
| All matching orders | 1101, 1103, 1105 | 1101, 1103, 1105 | B |
| Current page only | 1101, 1103 | 1105 | A |

An empty filter still produces headers. The browser checks the complete file contents including line endings, item counts and prices. Both versions share the same viewer restriction and list pagination. Those are regression checks. The patch changes the exporter's row selection.

## Review a change before starting work

1. Create a fresh Northwind task as above. Before approving, choose **Edit plan → Decide later → Save new version**. This creates v2 with an open question that prevents approval. In **Home → Needs you**, open **Answer question**. The owner or an operator can choose **All matching orders**, explain why and save v3.
2. As owner, approve v3. Approval does not run anything. Choose **Edit plan**, turn on **Require byte-identical downloads from both pages** and record the reason. Saving creates v4. The previous approval stays in history and cannot start v4. Changing nothing cannot create a revision. Unsaved changes stay in the same tab for this user, task and version until canceled, replaced or reloaded. There is no separate assignment or notification.
3. Check the highlighted change and approve v4, then click **Run candidates**. This example uses a simulated compute grant, two local processes and real Chrome downloads. The optional equality rule compares the exact files. It uses the two existing observations and consumes no extra branch attempt.
4. Open **Reviews → Choose result**. For page one, A is missing a shipment worth $55. Select **File** next to the failure to find the missing ID and the corresponding row in B. In **Plan**, follow **File equality** to the comparison. A missing check, unreadable required CSV or mismatched selected digest blocks delivery.
5. Open **File equality → Match both files**. Each branch shows its own two downloads with byte counts and SHA-256. This comparison is derived from the six browser checks. Select B and download the ZIP. No network publication occurs. A subsequent revision to **Current page only** shows both the changed scope and the removed equality rule. A review link ending in `?v=4` becomes read-only when a newer plan exists. The unversioned task link always opens the current version.

This question and the extra rule are specific to the fixed Northwind export. The private coding-agent flow retains its existing review and authorization contract. It shares the file comparison view. Other project tasks keep their own checks. To exercise the guided flow with a disposable empty local workspace, run `node scripts/browser-plan-review.cjs http://127.0.0.1:8744 /tmp/relay-review-new` from the repository root with a fresh output directory. The test creates a synthetic task and changes its approval state. It also substitutes incomplete browser responses and exposes the Live toggle for a contrast check while blocking mutations. It does not contact a model.

## Reproduce a downloaded draft

The ZIP contains a runnable local app, a baseline, `change.patch`, `PR.md`, `evidence.json` and the four CSV samples. Guided plans also include `review.json`, binding the answer, reviewer note, acceptance criteria, version, source and sample hashes. Older drafts still use the original format. From this matching Relay checkout, with Git, Python 3.12+ with SQLite, Node, installed web dependencies and Chrome, run

```sh
python3 -I -B scripts/check_order_draft.py /path/to/downloaded.zip --invert
```

The check compares the app to reviewed files, recomputes the plan digest, applies the selected patch to the baseline, replays both apps in Chrome and compares the downloads. The optional inverted scope must fail three checks on the selected app. No archive paths are extracted. The check establishes reproducibility, not who approved a plan or how a proposal was authored. To inspect a trusted local export interactively, unzip it in an empty directory and run `python3 serve.py` there. Open the printed loopback URL.

For a full automated walkthrough use an **empty, disposable** Atlas sample with no linked compute. Run `node scripts/browser-orders.cjs http://127.0.0.1:8744 output/orders-review` with a new output folder. This creates a grant and a two-version task in that sample. It leaves them available for review. Disconnect and unlink the sample pool under Compute when finished.

## Scope

The [two table definitions](../server/order_app/schema.sql) come from [Cloudflare's MIT-licensed Northwind example](https://github.com/cloudflare/d1-northwind/tree/766fd0d8b454b6eadd3323f9188a5ac1f8dfab64) with its [license](../server/order_app/LICENSE). Relay supplies a six-order fixture, a local web app and two reviewed exporter alternatives written with Vibe 5 Flash. The patch targets this local adaptation. No upstream repository is modified.

The existing task scheduler uses a simulated grant. Real local process forks separate the source changes. Each read-back candidate runs in its own disposable Python/SQLite application under browser automation. A separate controller check validates its recorded rows before selection. The embedded preview uses the same client and read-only local adapter. Test roles are switchable and have no production identity guarantees. This workflow does not generate fresh code, repair failures automatically, provision Virtax machines or publish to GitHub. The [recorded parser repair](workstreams.md#two-reviews) remains available separately.
