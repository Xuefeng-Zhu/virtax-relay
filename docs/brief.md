# From a public GitHub URL to a local PR draft

Use this private macOS launcher when you want to choose a project in the browser. No repo registration, project-specific adapter, predetermined selector or bug scenario is required. Each session is limited to one reviewed public task. Existing offline demos and the [explicitly pinned list launcher](public-next.md) remain separate.

[Virtax is the default for new GitHub tasks](virtax-tasks.md). The private operator binds an allocation before startup. Without one the controller shows setup and blocks new work. The following command explicitly opts into a local development session.

## Start a clean development session

Use a trusted single-user Mac with Chrome, Node 24, npm, Git, Python 3.13 with sqlite3 and an approved agent CLI. Run commands in the repository root. For a clean extraction, install the controller and web dependencies first.

```sh
uv venv --managed-python --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
(cd web && npm ci && npm run build)
```

Prepare the [locked build kit cache](public-next.md#start-a-private-session-on-macos) once. This installs only Relay's kit with scripts disabled. A ready development checkout can skip installation and cache preparation.

```sh
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
LEDGER="blind-$(date +%s)"
env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 TMPDIR=/tmp \
  "$PYTHON" -Bu -m server.brief_launcher --local-development --allow-one-run --confirm-vibe-pro \
  --ledger "$LEDGER" --port 18993
```

Run in an interactive terminal. Keep this process alive. Choose a fresh ledger slug and free port for each independent test. Local PostgreSQL data remains under `.local/brief/<slug>/`. Do not share that directory or the one-time code printed in your terminal. Closing a browser tab is supported. Stopping the controller can interrupt the work. Do not restart a run whose last operation is uncertain.

Use the built-in adapter only with existing included Vibe Pro access and pay-as-you-go disabled. Its probe checks before each call. For another approved provider replace `--confirm-vibe-pro` with `--agent-config /absolute/path/to/config.json` using [the CLI adapter protocol](agent-cli.md). Both roles respond with bounded JSON. The operator is responsible for the executable, authorization and billing, which Relay cannot independently audit for custom adapters.

## Using the web app

1. Open [Relay](http://127.0.0.1:18993/), choose **Open projects → New GitHub task** as Atlas owner. Choose **Connect compute → Inspect Atlas Linux**. Select a node, allow simulated dispatch and link it. Return to **Projects** if needed.
2. Enter a public GitHub URL, a `/tree/<branch>` link or owner/repository. **Inspect repository** reads the default branch and up to 30 GitHub branches. **Check compatibility** resolves the selected branch to a commit, inspects a bounded archive by hash and lists editable files. No model calls yet.
3. Review the linked revision yourself. Only use a trusted public MIT example with no personal information, credentials, customer data or services. Enter one sentence about observable behavior. Confirm the sharing scope and enter the launcher code. **Prepare plan** sends the requirement and limited public excerpts to the QA adapter once. The terminal grant expires 30 minutes after launch.
4. Check the proposed goal, acceptance checks and exclusions. If asked, choose a behavior. **Edit acceptance criteria** can defer extra checks or add an observable requirement. Keep at least one original check. **Save new version** supersedes prior approval. A recommendation is never your answer. If the plan cannot cover the requirement, leave it unapproved.
5. **Approve plan** locks the revision, agent pair, policy, checked behavior and pool generation. **Start unattended run** is separate. Re-enter the same code after a refresh. Once queued you may close the tab and return through **Tasks**. An approval alone cannot start execution.
6. Compare the original and rebuilt behavior, jump from individual requirements to screenshots, inspect the patch and preview the local draft. **Approve patch for export** is the final owner decision. Only then can the ZIP be downloaded. Nothing writes to GitHub.

## Review browser evidence

New plans use `scoped-v3`. Each option can name the original check numbers it replaces. **Required behavior** shows the retained checks, the selected rule and your amendment in that order. Saving and approving validate the same scope. A decision cannot borrow the prior approval. The original request remains available for context. The contract detects some direct contradictions in English, including change versus constancy and some incompatible literal answers. Review the wording yourself, especially in other languages.

In **Business checks**, choose a row to inspect the corresponding browser step. Each assertion references one unique named region in the same frame on both sides. A definition term and its value can span lines. A number in another section or inside a control does not count. Relay compares the route, replay target and selected control state. Visible rows and page text share a digest. This checks internal consistency and does not authenticate a remote page.

Every regression check must already pass on the original. The original also needs a positive control and a failing requirement. Invalid diagnostics can use the existing single extra QA turn. For another implementation attempt, the executable and independent QA failures must support one another at the same step and requirement. A failed control, ambiguous target, missing evidence or contradictory verdict blocks the decision. New regions with no corresponding original evidence and layouts without reliable visible grouping may be unsupported. Historical runs retain their original comparison rules.

With dependencies installed, run `node scripts/verify-scoped-ui.cjs` from the repository root for a local Chrome check. Run `python -m pytest -q tests/test_brief_choice.py tests/test_brief_literals.py tests/test_brief_scoped.py tests/test_brief_retry_guard.py` with the project Python environment for the protocol checks. These use synthetic fixtures without contacting a model.

## Scope and failure handling

- A root MIT LICENSE, one npm package with package-lock.json, Next.js 15 or 16, React 18 or 19, one static router entry (TSX, JSX or JS). App Router needs page and layout in app or src/app. Pages Router needs index in pages or src/pages. Mixed roots, server data hooks, API routes and multiple entrypoints for the same route are rejected. One nested npm root is allowed. Runtime dependencies are limited to next, react and react-dom. Up to 60 source files, 190 KiB of selected code and 38,000 editable characters. Archive caps are 6 MiB compressed, 20 MiB expanded and 450 entries. File screening may reject a project earlier.
- Frontend-only static export uses Relay's Next.js 16.5.1 and React 19.3.1, offline npm cache, isolated working directories and local fonts. Upstream scripts, config, lock resolution and tests do not run. This cannot establish compatibility with arbitrary code, private repositories, APIs, dynamic routes, production CI or authentication. Never expose this development launcher. Profiles and compute grants are local fixtures.
- Planning may ask one question with two outcomes. Execution requires an observable baseline failure and a passing control. QA chooses two rounds of up to six actions each in Chrome using visible text and controls. Supported interactions are fill, select, click, Enter and reload. Assertions check text presence, absence and order. A batch refers to controls on its starting screen. Relay resolves targets by kind and name, using context for ambiguity, then checks the live element again. One extra QA turn can replace an unsafe unsent tail or revise an invalid diagnosis on the same evidence. An unresolved action stops the run. Images are retained for people. No guarantee of coverage beyond this one journey.
- A coding session receives the observed problem. One permitted source file can change. Relay guards the patch, rebuilds and repeats the observed actions before QA evaluates the new frames. At most two candidate builds, with at most one rejected-edit correction per attempt. The maximum is one planning call and nine run calls. The extra QA turn shares the nine-call limit and may consume the second edit correction slot. A confirmed first failure can return to coding. Incomplete evidence, ambiguity or unknown tool outcomes block approval. Each dispatch intent is recorded before the call. A terminal restart cannot silently resume an old authorization.
- The POSIX fork validates file isolation after evaluation. Browser and server memory are not checkpointed by this path. No native Virtax host is required. The recorded trials can be checked offline.

## Recorded trials

The recordings stay on the machine that captured them. If you have the evidence directory, see `output/brief/README.zh-CN.md` for the timer and board walkthroughs. From the repository root, use the project Python environment to check both reports.

```sh
for trial in timer-live board-live; do
  RELAY_BRIEF_PROOF="$PWD/output/brief/$trial/report.json" python -m pytest -q tests/test_brief.py || exit 1
done
```

