# Review a public UI text change

A maintainer wants to replace jargon in a settings editor description. The request describes the intent. Separate checks specify a required phrase, a word to avoid and a maximum length. A person still reviews clarity, accuracy and licensing.

## Replay the recorded outcome

Run from the repository root with Python 3.10+ and Git. The [original browser download](../examples/catalog/draft.zip) contains the proposed PR text, the final patch and JSON file, the upstream notice and both attempts in `evidence.json`.

```sh
python3 -BS -m scripts.verify_catalog examples/catalog/draft.zip
```

The [offline verifier](../scripts/verify_catalog.py) checks the export, applies each patch to a separate copy of the embedded original with Git, and independently recomputes the field changes and rules. The digest is unsigned. Replaying it cannot prove the source host, authorship, actual cost or upstream acceptance.

| Attempt | Observed output | Independent result | CLI time | Input / output tokens |
| --- | --- | --- | ---: | ---: |
| 1 | 176 characters | Changed and avoided “capabilities”. Missed “edit settings.json” and exceeded 86 characters. | 5.463 s | 16,226 / 141 |
| 2 | 83 characters | Passed 4/4, including the required phrase and length. | 11.193 s | 17,432 / 1,135 |

> Helps you edit settings.json and config files with suggestions and automatic fixes.

The two calls used Mistral Vibe CLI 3.2.9 with `mistral-5-0-flash`. The CLI reported $0 incremental cost for each under the existing subscription. No billing statement was checked. Timings exclude import, human confirmation, UI and acceptance. [Compare the pinned VS Code source](https://github.com/microsoft/vscode/blob/138f619c86f1199955d53b4166bef66ef252935c/extensions/configuration-editing/package.nls.json) and its [MIT notice](https://github.com/microsoft/vscode/blob/138f619c86f1199955d53b4166bef66ef252935c/LICENSE.txt). Only `description` changed. No PR was posted.

## Pick a repository from GitHub

The local preview is for a trusted single-user computer with an existing GitHub CLI sign-in. The account picker binds to one expected username in one sample workspace. Select only public, non-sensitive projects. The workspace profiles are switchable local fixtures. Do not expose this controller to other users.

```sh
login=$(gh api --hostname github.com --method GET user --jq .login) &&
RELAY_PUBLIC_IMPORT=1 RELAY_GITHUB_ACCOUNT="atlas:$login" ./demo --cloud --port 8751
```

1. Open [Projects → Connect GitHub](http://127.0.0.1:8751/?profile=atlas-owner#/projects/catalog). **Show my repositories** checks the CLI login and lists public repositories owned by that user, 50 at a time. Search filters loaded names. Use **Load more repositories** for older ones. **Public URL** accepts a public GitHub repository link or owner/name. For anonymous use omit the account variable.
2. Choose a repository and a branch. **Review revision** resolves the commit and scans file names in its tree. The picker offers the default branch, up to 30 suggestions and a custom branch. It shows up to 300 matching paths and flags partial results. **Save revision** checks the branch head again. A change blocks saving until you review it. The bookmark appears under Projects and points to that exact GitHub tree. Remove a bookmark locally from the GitHub page. Each workspace can retain 32 bookmarks.
3. A bookmark stores only repository, branch and commit metadata. For a supported UI text change, choose a file, inspect the GitHub link, then separately authorize **Import file**. The controller fetches the pinned file and license anonymously. Changing the path or branch clears consent. Removing a bookmark leaves imported snapshots and past runs untouched. Agent generation remains disabled unless you follow the separate instructions below.

The [account list](https://docs.github.com/en/rest/repos/repos#list-repositories-for-the-authenticated-user) uses fixed read-only GitHub CLI requests with the local CLI sign-in. The controller does not ask for a token or forward one to the browser, model or guest. Repository, branch, tree and file reads are anonymous and subject to [GitHub’s limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api). A saved revision does not authorize arbitrary execution or GitHub writes. This is a local adapter, with no OAuth installation, private import, branch creation, push or remote PR creation.

## Run a fresh request

Use a trusted single-user computer and the [local prerequisites](../README.md#run-locally). For generation, check your existing Vibe Pro session, remaining allowance and disabled pay-as-you-go setting first. Do not use a paid key. The CLI price limit and metadata checks do not establish billing eligibility. Leave both flags unset for the offline UI. Set only `RELAY_PUBLIC_IMPORT=1` for read-only imports without generation.

```sh
RELAY_PUBLIC_IMPORT=1 RELAY_PUBLIC_AGENT=confirm ./demo --cloud --port 8744
```

1. Open [Relay](http://127.0.0.1:8744/) and choose **Open projects → Connect GitHub → Enter a commit and file manually** as the Atlas sample owner. Enter `owner/repo`, a full lowercase 40-digit commit and the relative file path, or choose **Use VS Code example**. Confirm the public read. Compare the file and notice with upstream before sending any text to the agent.
2. Choose a field. For the recorded example choose `description` and enter “Explain how this extension helps people edit configuration files. Use plain English.” Require `edit settings.json`, avoid `capabilities` and set a limit of `86`. Enable **Repair once if checks fail** to authorize up to two proposals.
3. Choose **Connect compute → Inspect Atlas Linux**, select the simulated worker and allow dispatch, then **Link compute**. Select the ready pool if needed. This is a local permission check. The Vibe CLI runs on the controller. It does not run in Virtax.
4. Check the scope, consent to sending public data, then **Prepare run**. At the waiting Relay terminal, compare the exact workspace, pool generation, pin, text, criteria and attempt cap. Type `RUN` followed by a space and the full run ID. Anything else declines. Only one new request across both public workflows can be confirmed per controller start.
5. Inspect each attempt and diff. **Export PR draft** always selects the passing patch, even when the failed draft is in view. Verify the downloaded ZIP with the command above, substituting its path. Disconnect and unlink the synthetic pool in **Compute** when done. Saved imports and runs remain in local PostgreSQL. Restarting the controller does not resubmit prior work.

## Scope and failure handling

- The [reader](../server/catalog_source.py) performs anonymous HTTPS GETs only to the raw GitHub host, with no redirects, credentials or user-supplied URL. Supported names are `en.json`, `en-US.json`, `messages.json` and `package.nls.json`. Require a UTF-8 flat string map up to 32 KiB with a trailing newline and a recognizable root MIT notice in `LICENSE`, `LICENSE.md` or `LICENSE.txt` up to 4 KiB. Pattern matching is only an initial filter. Check your rights to reuse the file. Up to eight distinct pins per workspace are retained. An identical pin reuses its snapshot.
- Only short plain ASCII English text is editable. Use 20–200 letters, digits, spaces, commas, hyphens or periods for the request. Each rule uses 1–36 letters, digits, spaces, hyphens or periods. Phrases are case-insensitive literal matches. Pick a 10–180 character limit. The [assessor](../server/catalog_checks.py) also requires an actual change and preserves all other source bytes. No imported code runs.
- The [agent](../server/catalog_agent.py) receives the field name, current value and request, plus fixed instructions and a temporary output path. A permitted correction additionally receives the first proposal, rules and failed checks. Each call gets a fresh working directory and only the Vibe file-writing tool. The directory is not an OS sandbox. Use only trusted public examples. Never paste secrets or private instructions. Vibe may retain its own session history.
- The [controller](../server/catalog_flow.py) binds the source, request, limits and pool generation to a durable intent. It checks authority before and after every call, reserves the attempt before sending it, and saves the outcome before another attempt. Only an assessed failure can trigger the optional correction. Decline, uncertain response, malformed proposal, restart or stale authorization holds the run. A held or rejected run cannot export. Previously recorded failures remain available. An in-flight call may finish after revocation.
- Local sample roles can be switched by anyone on the machine. This is a preview for trusted operators. No private repositories, arbitrary source editing, native checkpoint/fork, GitHub publication or unattended retries are available here.

For offline regression use `./demo --test tests/test_catalog*.py`. With both flags unset on a fresh ledger, run `node scripts/browser-catalog.cjs http://127.0.0.1:8744` in another terminal to check consent, navigation and profiles using loopback GETs only.
