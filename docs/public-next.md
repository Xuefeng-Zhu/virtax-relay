# From a public Next.js repository to a reviewed fix

Use this lane to test an observable behavior of a small client app. The operator controls which public revisions may be built and shared. The owner chooses one in Relay. A new repository needs no Python adapter or scripted business scenario.

## Start a private session on macOS

Complete [local setup](../README.md#run-locally) including PostgreSQL, Chrome, Node 24 and the Python environment. Run `npm ci && npm run build` in `web`. The launcher requires a private interactive terminal, an available loopback port and a working macOS sandbox. Prepare the fixed build cache once from Relay's kit using npm network access, or reuse the already prepared Shopfront cache. Do this from Relay's root.

```sh
(
  set -eu
  CACHE="$PWD/.local/shop-cache"
  WORK="$(mktemp -d)"
  trap 'rm -rf "$WORK"' EXIT
  cp server/flow_kit/package.json server/flow_kit/package-lock.json "$WORK/"
  cd "$WORK"
  HOME="$WORK" npm ci --ignore-scripts --no-audit --no-fund --cache "$CACHE"
)
```

Read and review any proposed public revision first, including the right to send its app source to your approved agents. Do not supply private, untrusted or credential-bearing projects. Repeat `--project OWNER/REPO@SHA40` for up to ten reviewed sources. The following starts the local service and reads public archives anonymously. It does not dispatch a task.

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 TMPDIR=/tmp \
  "$PYTHON" -Bu -m server.flow_launcher --allow-one-run --confirm-vibe-pro \
  --project vancyferns/calculator@e8d2c444c79981f2631948bf52de92ed349330ca \
  --project oleg-nazarov/kanban-board@4f5bc5a5e3cdf60ebb6fd3ec503e562aefcdd99a
```

The built-in pair needs existing Vibe Pro allowance with pay-as-you-go off. Replace `--confirm-vibe-pro` with `--agent-config /absolute/path/to/config.json` to bind separate approved local CLI executables using the [JSON agent protocol](agent-cli.md). Review executable fingerprints and their cost controls. No agent binary, command or credential is selected in the browser.

1. Open [Relay](http://127.0.0.1:18974/), then **Open projects → New GitHub task** as Atlas owner. Link the simulated Atlas Linux allocation if necessary. Pick a repository and describe a user interaction and the outcome you expect. No private inputs.
2. Create the task. Review its exact revision, allowed files, grant and agents. Approve the plan. Use the private one-use terminal code and click **Start unattended run**. The launch permit expires in 30 minutes. Keep the service running. You may close the tab.
3. Return to **Tasks**. Inspect QA's interactions, original and repaired screenshots, assertions and patch. Only a verified result is eligible for the owner’s second decision. Approval unlocks a local PR draft ZIP. Nothing creates a PR or pushes code.
4. An ambiguous result stops for inspection. A failed build, unresolved observation or rejected final QA cannot be approved. Never retry an uncertain dispatch. For another independent task after a completed run, stop this launcher with Ctrl-C and restart it with the same settings. The local ledger is retained. A new plan and permit are required.

### Two example requirements

- [Calculator](https://github.com/vancyferns/calculator/tree/e8d2c444c79981f2631948bf52de92ed349330ca) — After calculating a bill with a nonzero tip for a group, changing the number of people must immediately reset the displayed Tip per Person, Total per Person and Grand Total to $0.00 until Calculate is pressed again. Verify the initial calculation, cleared amounts and recalculated totals for the new group size.
- [Kanban](https://github.com/oleg-nazarov/kanban-board/tree/4f5bc5a5e3cdf60ebb6fd3ec503e562aefcdd99a) — Put newly created cards at the top of Todo, newest first. Add two distinct short task titles and reload the board. Both new cards and the original cards must still be visible, with the newer title before the older title after reload. Keep the other columns unchanged.

## Execution contract

One public MIT-licensed repository with a root LICENSE, one npm app, a package lock and an App Router TSX entry under `app` or `src/app`. Nested app roots work. Next.js 15 or 16 with only React, React DOM and Next runtime dependencies. At most 60 source files, 190 KiB total and 38 KB of editable context. Server actions, API backends, dynamic routes, networked flows, custom plugins and arbitrary monorepos are outside scope. The loader may reject a source before a session opens. Static checks cannot prove arbitrary code safe.

The original lock is fingerprinted. Relay compiles the application source with its own pinned Next 16.5.1 and React 19.3.1 toolchain, static export and local font substitution. It ignores upstream lifecycle scripts, configuration and test commands. This does not reproduce upstream CI or its original package versions. Source inspection, sandboxed local builds, offline npm installs and loopback-only browser navigation are layers for reviewed examples. No remote VM is involved. The scheduler allocation and identities are local fixtures. The recorded POSIX fork checks source isolation after browser evaluation. It does not snapshot Chrome or a running Next server.

QA chooses two successive groups of browser actions from visible text and controls. The second sees the first observations. The supported operations are fill, select, click, Enter and reload. QA proposes two to eight literal presence, absence or order checks. At least one must reproduce a failure and one positive observation must hold. An independent coding session proposes exact edits in one allowed file. A rejected edit can receive one correction before building. There is one candidate build, no unlimited loop. The candidate repeats the same interactions in a clean browser. The replay resolves the observed control by kind, name and unique context when necessary, refusing ambiguous targets. All assertions and a separate QA verdict must pass. Screenshots are for human inspection. The agent receives observations, not image pixels. The scope of the checks and any untested cases remain part of human review.

Five CLI calls in the normal path, six at most. The same Fleet ledger records two attempt reservations, per-call intent and outcome, immutable input and response digests and the report seal. The browser cannot approve or launch on behalf of another tenant. Local fixture identities are not production authentication. Keep the service on loopback.

