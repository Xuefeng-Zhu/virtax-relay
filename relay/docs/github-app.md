# Review a change to a real React or Next.js app

Change which task titles count as duplicates when someone adds a task. The same policy can have different consequences. For example, should a completed delivery block someone from adding the next delivery with the same name? Describe the intended result, then set the rules QA should enforce. Relay requires approval for the plan, a one-use terminal grant for model calls and a separate decision on the resulting patch.

## Choose the agent CLI

For a different CLI, use [two local adapter profiles](agent-cli.md). Replace `--confirm-vibe-pro` in the example with `--agent-config /absolute/path/to/profiles.json`. Review the coding and QA assignments, the zero-cost restrictions and the exact plan before granting a run. No Vibe installation is required for custom adapters. Provider-specific instructions below apply to the built-in example.

## Run on this Mac with the built-in Vibe adapter

This path uses the [Relay local prerequisites](../README.md#run-locally), macOS with `/usr/bin/sandbox-exec`, Node 24, npm, installed Google Chrome and a signed-in Vibe 3.2.9 CLI. Run `./demo --cloud` once for setup if needed, then stop it. Leave `RELAY_DATABASE_URL`, `RELAY_OPERATORS_FILE` and `RELAY_PUBLIC_AGENT` unset. The normal demo never enables this app broker. From the Relay directory in an interactive terminal, run the following commands. The optional GitHub line enables the account picker for your signed-in personal account.

```sh
npm --prefix web run build
login=$(gh api --hostname github.com --method GET user --jq .login) && export RELAY_GITHUB_ACCOUNT="atlas:$login"
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
"$PYTHON" -m server.app_broker --port 8794 --confirm-vibe-pro
```

Open [Relay](http://127.0.0.1:8794/) with the Atlas owner profile. The standard broker uses its own ledger under `.local/app-agent`. The local demo profiles are switchable test identities. Keep the broker private on loopback. Do not enter private requests, customer data or credentials.

1. **Open projects → New GitHub task**. Choose **Show my repositories** for public projects from GitHub CLI or **Public URL** for the two quick picks. Choose the branch, then **Review revision** and the reducer file.
2. Check the commit, consent and choose **Verify app**. The import checks each file used for the build against the approved manifest. An incompatible branch or changed file blocks the import. Saving a revision alone authorizes nothing.
3. Write a one-line request in English or Chinese, 12–280 characters. For example, “Ignore case when preventing duplicate open tasks. Let customers add a new one after completion.” Choose the expected behavior for case, repeated internal spaces and completed titles. Exact open duplicates must always be rejected.
4. **Connect compute → Inspect Atlas Linux**. Select the sample node, consent to simulated scheduling and **Link compute**. Select the intended grant. **Create task → Approve plan** locks the request, checks, commit, controller inputs and compute generation. The scheduler and budget ledger are real local services. The pool and identity are simulated. All builds and Chrome runs use this Mac.
5. Copy the exact authorization line to the app broker terminal. Check the details, then type `CONFIRM APP` if correct. Choose **Start agent run** within five minutes. Vibe must have remaining included individual allowance with pay-as-you-go disabled. No paid or local fallback. If a run stops with an uncertain outcome, inspect the events instead of retrying it.
6. In **Reviews**, expand an action to compare actual and expected titles. Switch between original, patch and repair screenshots, inspect build timings and the diff. Only a passing final change with an independent QA verdict is eligible. **Approve patch for export** unlocks a local PR draft ZIP. No branch, PR or commit is created on GitHub.

## Supported sources

| Project | Reviewed tree | File |
| --- | --- | --- |
| [Next.js Todo App](https://github.com/mee-akankshaa/nextjs-todo-app/tree/f61a7f23295c8ec18fe86479ce2e1327d0f7cc3c) | Next.js static export | `lib/todoReducer.ts` |
| [TodoMVC](https://github.com/tastejs/todomvc/tree/ff43b02e59dfa604386bb382034b2cd07c2bcd8a/examples/react) | React with Webpack | `examples/react/src/todo/reducer.js` |

Public forks work when the same reviewed files are byte-identical. Relay reads only [the pinned manifest](../server/app_pins.json) for execution. Each task is bound to the chosen repository and exact commit. Adding a new app requires reviewing its license, source, dependencies, build and supported browser actions. There is no generic repository execution or private repository support. The [two offline test inputs](../examples/github-app) contain the upstream reducer and license from those revisions.

## What happens during a run

- Relay rechecks the reviewed bytes, validates the npm lock and runs `npm ci --ignore-scripts` with a private home and a shared local package cache. Network access is needed for GitHub, package downloads and any remote model used by the configured CLI. An OS profile restricts the build process, including network access. This is a constrained local prototype, unsuitable for arbitrary code.
- A fresh QA planning session picks a dataset from three choices. Relay builds the original, then each candidate in turn, clearing previous outputs. A temporary loopback server serves the production export. There is no development server, SSR, database or remote API. Chrome runs with external requests blocked. The temporary build directory and server are removed after the run.
- A fixed Playwright driver enters duplicate and similar titles, edits a task, completes one, checks both filters, tries to add a finished title again, clears completed items and deletes the edited task. Next.js also checks reload persistence. The driver never receives the expected outputs. A fresh QA session compares observed titles against the approved expectations without the patch. A deterministic check must agree. The planner and judge use the same model as the coder in separate sessions. QA does not explore arbitrary interfaces.
- The configured coding agent receives the request and a short public reducer excerpt. It writes a single constrained JavaScript or TypeScript guard for task addition. It has no command tools. If its first patch fails, it receives the rejected code and exact mismatches for one repair. All browser actions then run again. Maximum six model calls. Other feature requests, edit-time duplicate handling and arbitrary code changes are outside this workflow.
- The branch records retain the original and attempts. Local POSIX fork evidence checks source isolation after browser QA. It does not represent parallel builds or native Virtax Points. GitHub, registry and provider reads are real even though the target app has no external service dependencies. Approval applies only to the final source hash and current grant.

For an archived, pre-approval run of either of the two exact upstream commits, use `node scripts/check-react-run.cjs /path/to/record.json`. It independently checks the recorded source, edits, observed titles, verdicts and approval state, including a changed-observation negative control. This offline check does not rebuild the app, call the model, or authenticate external provenance.
