# Follow a reopened task across two pages

Start with the real [MIT Next.js todo app](https://github.com/mee-akankshaa/nextjs-todo-app/tree/f61a7f23295c8ec18fe86479ce2e1327d0f7cc3c). The original has a single task list. The feature adds a page that opens completed work and lets a user return a task to active work.

## Start a private session

Use a Mac with the [local prerequisites](../README.md#run-locally), Node 24, Chrome, macOS sandbox-exec, npm and the Relay Python environment. This launcher uses a separate local ledger. Its workspace profiles are demo identities. Keep it on loopback.

```sh
npm --prefix web run build
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
"$PYTHON" -m server.pages_broker --port 8797 --agent-config /absolute/path/to/profiles.json
```

Configure two [reviewed CLI profiles](agent-cli.md) that understand these JSON requests. A duplicate-title or order fixture cannot answer this protocol. To use the existing signed-in Vibe Pro adapter instead, replace the entire `--agent-config …` argument with `--confirm-vibe-pro`. It checks allowance and rejects paid fallback. Review the actual adapter, its permissions and data policy before each run. Custom profiles are trusted local executables and must enforce their own billing limits.

1. [Open Relay](http://127.0.0.1:8797/) as Atlas owner. Choose **Open projects → New GitHub task → Try Next.js → Find branches → Review revision**. Confirm the branch, exact revision and license before **Verify app**. GitHub throttling can interrupt anonymous discovery. Wait and retry the read. Never replay a running or held job.
2. Choose the completed work workflow. Describe what should happen, pick the order by creation time and decide whether QA should reopen one or both tasks. For instance, ask to show only completed tasks, newest created first, and preserve changes after a refresh. The structured choices are authoritative. Connect simulated compute if needed. Builds and Chrome actually run locally.
3. Create the task and approve the plan. Verify the exact request, public data, file scope and two CLI identities in the terminal before using the displayed one-time authorization and typing `CONFIRM APP`. Click **Start agent run** separately. Do not send secrets, personal data or private source.
4. Compare **Original**, **Patch** and any **Repair**. Select a browser action for the URL, visible tasks, saved data and available capture. Inspect the diff. Selecting a passing result and downloading a PR draft are separate owner actions. Neither pushes nor opens a GitHub PR.

## What is verified

The reviewed manifest fixes 24 inputs including the lockfile and MIT notice. The runner rechecks each byte before a fresh install with lifecycle scripts disabled. It builds the complete production static app with the pinned Next tooling. It serves only the reviewed routes and assets to an isolated loopback browser. No arbitrary repository build scripts, uploads, server-side routes, authentication or remote database access are enabled.

The QA CLI first sees observed home controls and plans three task names, creation and completion actions. The original must actually lack the requested link. The coding CLI proposes real TypeScript expressions, navigation JSX and copy within a small grammar. A trusted renderer supplies the component shell for `app/page.tsx` and `app/completed/page.tsx`. The original reducer and storage hook stay pinned.

QA inspects the new route and chooses follow-up actions using the visible rows. The browser repeats the resulting journey from clean storage. A separate judge sees observations, never the coding transcript. Deterministic checks compare the page, order, identities, timestamps and persisted completion flags after each action. Key steps require valid PNGs. A failed evaluated patch sends differences back for at most one repair and a repeat of the same actions. Missing or malformed evidence, interrupted calls and unknown outcomes cannot be approved. A held run requires investigation. There is no automatic model retry.

The local source fork checks isolated source copies after evaluation. It does not show parallel guest execution, native Virtax Point continuity or deployed production behavior. The workflow supports this reviewed Next.js app and byte-compatible forks. Other projects remain subject to the existing [app](github-app.md) and [form](github-form.md) boundaries.

