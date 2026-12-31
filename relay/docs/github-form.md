# From a public GitHub form to a reviewed patch

Use this workflow to make an HTML input required or restrict its characters and length. Relay reads a public GitHub file at a fixed commit. You decide which examples must be allowed or blocked, approve the plan and review the final change. The sample workspace and compute grant are simulated. GitHub reads, the coding and QA model calls, and Chrome are real when you run the private broker.

## Choose the agent CLI

For a different CLI, use [two local adapter profiles](agent-cli.md). Replace `--confirm-vibe-pro` in the example with `--agent-config /absolute/path/to/profiles.json`. Review the coding and QA assignments, the zero-cost restrictions and the exact plan before granting a run. No Vibe installation is required for custom adapters. Provider-specific instructions below apply to the built-in example.

## Start in your own terminal with the built-in Vibe adapter

Use a private, trusted computer with [Relay's local prerequisites](../README.md#run-locally), Git, Chrome and the signed-in Mistral Vibe 3.2.9 CLI. This broker checks for included individual plan access, disabled pay-as-you-go and remaining allowance before each model call. It has no alternative provider. Leave `RELAY_DATABASE_URL`, `RELAY_OPERATORS_FILE` and `RELAY_PUBLIC_AGENT` unset. The default demo has no live form broker.

From the Relay directory, run `./demo --cloud` once to install dependencies and build the UI, then stop it. For an existing checkout, rebuild with `npm --prefix web run build`. Use a new interactive terminal for the following commands. Skip the first line if you only want the public URL picker.

```sh
login=$(gh api --hostname github.com --method GET user --jq .login) && export RELAY_GITHUB_ACCOUNT="atlas:$login"
PYTHON=.venv/bin/python
"$PYTHON" -I -c 'import sqlite3' 2>/dev/null || PYTHON=.venv-sqlite/bin/python
"$PYTHON" -m server.form_broker --port 8792 --confirm-vibe-pro
```

Open [Relay on port 8792](http://127.0.0.1:8792/). Keep the terminal open. The standard launcher owns its local ledger under `.local/form-agent`. Use the Atlas owner sample profile. Profiles are switchable test identities, so keep this service on loopback. An existing preview on another port can have a different ledger. Each grant belongs to its own broker process.

1. Choose **Open projects → New GitHub task**. Under **My repositories**, click **Show my repositories** to request public repos owned by your current personal GitHub CLI account. Alternatively choose **Public URL**, then paste an owner/repo or choose **Try Clean Blog**. The picker does not enumerate private repositories.
2. **Find branches → Review revision**. Choose a page such as `dist/contact.html`, check the exact commit and consent to **Import form**. A saved bookmark alone grants no model or execution access. If the branch moved, review it again.
3. Choose a field, for example `#phone`. Write a one-line English or Chinese requirement, 12–280 characters. Edit the two to eight distinct synthetic inputs, including both an allowed and a blocked case. Blank tests the empty field. Use synthetic data only, with email examples at example.com. Never enter personal data or secrets.
4. If no pool is ready, choose **Connect compute → Inspect Atlas Linux**, select the local sample node, consent to simulated dispatch, then **Link compute**. Select the intended pool and **Create task**.
5. **Approve plan** checks the original field in Chrome. If every expectation is already satisfied, edit the plan instead of using the model. Copy the authorization line into the running form broker, check the exact public tag, brief, examples and revision, and type `CONFIRM PUBLIC` only if correct. Click **Start agent run** within five minutes. The task and plan digest bind the single-use grant.
6. Watch **Agent activity**. A fresh QA session picks which case to run first. A constrained Playwright driver fills the field and tabs away in offline Chrome. QA judges the raw observations against every approved example, without seeing the proposed code. The first coding session sees the request and public input tag without the test examples. If its change fails, a fresh coding session receives the previous change and failed observations. The browser then runs the complete plan again. Maximum one repair and six model sessions. A disagreement with deterministic checks or an uncertain call stops the run for review.
7. Open **Reviews** to inspect the comparison, full diff and SHA-256. **Try another value** applies the type and constraints locally without sending or scoring the input. **Revise plan** starts another version for the same snapshot and field. A different source or field needs a new task. Only an owner can **Approve patch for export** on the exact passing result. **Download PR draft** then returns a local ZIP with a patch, notes, evidence and license. Relay never opens a pull request.

## Replay without a model

With the web dependencies, Git and Chrome installed, run from the Relay directory.

```sh
node scripts/replay-form.cjs
```

The [record](../examples/github-form/record.json) includes the public [Clean Blog contact page](https://github.com/StartBootstrap/startbootstrap-clean-blog/blob/1ebc4f8f3b6194335df237a2a7837955a5a4a9aa/dist/contact.html) and [its MIT license](../examples/github-form/LICENSE). The verifier checks archived bytes and both diffs, applies each to the original with Git in a temporary directory and independently types inputs into isolated Chrome pages. It compares the browser's validity state with both the recorded observations and the independent verdicts. This checks reproducibility of a saved trial. It cannot authenticate provider logs or guarantee identical future model output.

| Recorded step | Matched | Observation |
| --- | ---: | --- |
| Original | 2/8 | Native validation accepted all six inputs expected to fail. |
| Vibe patch | 7/8 | Required ten digits. Chrome rejected the allowed eleven-digit example `12065550123`. |
| Automatic repair | 8/8 | Required ten or eleven digits. QA confirmed each approved case. Awaiting human approval. |

The trial took 78.37 seconds from queued to tested. Six sessions reported 38,346 total tokens and zero incremental model cost. No production account, native Virtax machine or GitHub write participated. A local POSIX fork checks isolation of the source versions after QA. The replay also tries `92065550123` outside the plan. The repaired field allows it. The rule does not enforce a country prefix, validate a working phone number or implement a full US numbering plan.

## Boundaries

Only public pages with a recognized root MIT license are eligible. HTML must be UTF-8, at most 24,000 bytes, with LF line endings and a final newline. The selector filters the returned tree, then checks the chosen document. Use a uniquely identified text, email, tel or search input inside a form with native validation. Existing constraints, unsupported attributes, duplicate IDs and complex templates can make a field ineligible. The model can add a bounded combination of `required`, one simple character class and length range in `pattern`, `inputmode` and `title`.

The browser checks the pinned page with scripts, remote assets and submissions disabled. It cannot validate a JS application, server-side behavior or deployment. For compiled output such as `dist/contact.html`, check whether the project also needs a source-template change before adopting the patch. The CLI receives the selected public tag and brief or synthetic QA inputs, proposals and observations as appropriate. The browser driver receives the page and input values without expected results. The full document stays local during model inference. No repository install, arbitrary command, private checkout or cloud host is supported here.

For regression checks run `./demo --test tests/test_form_loop.py`. Those tests use scripted model replies and include the separate owner selection and ZIP path. The [live UI driver](../scripts/browser-form-agent.cjs) has read-only review, browse, plan and start phases. Only start dispatches the separately authorized public example. It never approves the final patch.
