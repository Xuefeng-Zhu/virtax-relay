# Test a form change from a public repository

A visitor needs to enter a delivery address. Should a blank address be allowed? A minimum length alone still permits a blank optional field. Relay asks the reviewer to make this decision, checks both the empty and filled cases in Chrome, and shows the patch alongside the observations.

## Start

Use a trusted local Mac with Chrome, Node.js, Playwright and the Relay Python environment. Complete [local setup](../README.md#run-locally), then stop the setup preview. From this directory's parent, run `./journey-demo` in an interactive terminal. Wait for Uvicorn to start, then open [Relay on loopback](http://127.0.0.1:8794/). Ctrl+C stops the launcher. This standard path needs a free PostgreSQL shared memory slot. It keeps the ledger in `.local/journey`. Roles and pool admission are local fixtures. No key or model account is needed.

The launcher temporarily binds **coding** and **QA** to two roles of the same deterministic test executable. The executable runs as separate processes. The public GitHub reads require internet access. There is no remote write. The original Orders, reviewed app and form launchers remain separate.

## First task

1. Choose **Open projects → New GitHub task** as the Atlas owner. Enter `https://github.com/yegor256/tacit`, choose **Find branches** and **Review revision**. The existing account directory is optional and depends on prior [read-only configuration](catalog.md#pick-a-repository-from-github). This example uses the public URL.
2. Review the commit, choose `index.html` and explicitly allow import. Choose the address field. Enter `For local delivery, collect at least 8 characters of the customer address.` Choose **Clarify requirement**. Review the direction and number, then choose **Allow blank**. Connect a simulated pool if needed. Keep one repair enabled.
3. **Save plan → Approve plan**. To see a change of mind, choose **Revise plan → Require an entry → Save new version**. Compare both plans. A new approval is required. Nothing runs just because the plan was approved.
4. After approving the new plan, copy the exact `authorize` line shown on the task into the launch terminal. Verify the revision, field, rule, examples and both fixture identities. Type `CONFIRM PUBLIC` only for this reviewed version. Return to Relay and explicitly **Start agent run**.
5. Inspect **Original**, **Patch** and any **Repair**. Click a result to compare the entered value, browser validation and local form data. Check the written QA feedback, new probes, screenshot and diff. Empty values can fail even when short nonempty values already fail correctly.
6. Only a verified passing final file can be approved. Choose **Approve patch for export → Download PR draft**. The archive includes `PR.md`, `change.patch`, the license, screenshots and `evidence.json`. No branch, fork or PR is created on GitHub. Check a patch in a separate clean checkout at the exact recorded revision with `git apply --check /path/to/change.patch`.

For a different layout, use `picocss/examples` → `v2-html-classless/index.html` → first name. Try `For the subscriber badge, accept at most 12 characters in the first name.` and require an entry. Chrome can clip longer values to 12 characters. The shorter text is valid but the original input cannot pass intact. The UI distinguishes this from invalid input. Public branches can move. Always review the current commit and the imported control.

## What runs

| Step | Capability and limit |
| --- | --- |
| Discovery | Read-only Git tree, framework/config and lockfile hints. No install, build or start commands. Missing eligible HTML, incomplete trees and unsupported licenses stop the workflow. |
| Import | Reviewed public UTF-8 HTML up to 48 KiB with a recognized root MIT notice. Up to 100 candidate pages. One eligible native control from a plain form. No prefilled or disabled controls. No private repository import. |
| Clarification | Bounded English/Chinese patterns suggest one limit. The reviewer verifies it and chooses whether the field is required. Text, textarea, search and tel allow one length rule from 2 to 40. Number allows one min or max from 1 to 1000. A conflicting existing rule is unsupported. |
| Execution | The controller binds the snapshot, revision, answer, examples, agents, pool generation and repair allowance. Only an approved version with a current grant and an explicit one-use terminal authorization can start. Missing or ambiguous replies must be investigated. |
| QA | Four required cases plus a CLI-proposed case and follow-ups after failures. QA sees a field description and browser observations. It may propose type, replace or inserted text, never scripts. The server recomputes all outcomes and checks the evidence. Coding proposes typed attributes. Relay creates the actual source edit. No free-form code is accepted. |
| Browser | Chrome recreates the native control with allowlisted attributes. It checks validity and local FormData. An unnamed control uses a marked synthetic key. No repository scripts, full layout, app routing, real submissions or server-side validation. Inserted text uses the browser input API. |
| Runtime | The local controller uses PostgreSQL and the existing scheduler. Local process forks replay and verify the resulting file variants after the browser trials. They do not host the CLI sessions. This path provides no native Virtax Point or worker recovery measurement. |

For your own approved [CLI adapter](agent-cli.md), use `python -m server.journey_broker --agent-config /absolute/path/to/profiles.json` with a suitable Relay Python environment. Executables must be trusted and implement the protocol. The demo fixture uses no LLM. Never paste secrets or private data into a request. A trusted workstation and local test identities do not provide production tenant isolation.
