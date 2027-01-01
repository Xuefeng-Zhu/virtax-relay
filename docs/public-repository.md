# From a requirement to a local PR draft

A maintainer wants a duration parser to accept fortnights without breaking existing callers. The controller fixes the baseline, the operator decides what can leave the machine, and the reviewer gets a portable patch. No GitHub installation or repository write permission is required.

This page describes **One draft with examples**, the default. For a held-out example and automatic corrections, see [Test feedback](code-repair.md). The two modes have separate offline verifiers.

## Inspect the saved result

Run `python3 -m scripts.verify_repository examples/ms/draft.zip` from the repository root with Python 3.10+, Git and Node 24. No pip install or network is necessary. Open `PR.md` inside the ZIP. The download also contains `change.patch`, `index.js`, the MIT notice and `evidence.json`. Review it before using it anywhere.

| Requested input | Original result | Result after patch |
| --- | --- | --- |
| `2 fortnights` | undefined | 2,419,200,000 ms |
| `-0.5fn` | undefined | −604,800,000 ms |

Run `ra_79bab1f446084d398773ef378d4c8308` has two requested examples, 14 independent parsing checks and 26 regressions including formatting. The downloaded file's SHA-256 is `76634e8f1c7cd80270cb034e297bc012f1afea9da39874be7181f3b209edc0b7`. The ZIP's SHA-256 is `5a5cb0507b901c7613c62f040112596aa5140604b5c3963588a9b48ba5744ed6`. Replaying this archive makes no new model calls. It does not populate a fresh workspace.

The verifier checks paths, sizes, provenance fields and the code boundary, reruns the assessment, compares the report, and uses Git to apply the diff to an independent pinned copy. It compares bytes and runs 10 additional cases including `-2.75FN`, a mixed-case fraction and invalid suffixes. It cannot authenticate unsigned metadata. The acceptance team also ran the upstream revision's unchanged `tests.js` with Mocha 4.0.1 and expect.js 0.3.1 in an isolated test directory. All 49 passed before and after. Those old development dependencies are outside Relay.

## Run the agent

Use a trusted single-user computer and a **public, synthetic request only**. Install the [normal prerequisites](../README.md#run-locally) and Node.js 24. The live trial used the existing Mistral Vibe CLI 3.2.9 with `mistral-5-0-flash`. Verify your own Vibe plan and available quota using `/usage`. For the tested no-extra-spend path, pay-as-you-go must be off. If you cannot verify those conditions, use the offline archive. The CLI price parameter does not guarantee billing. Nothing in Relay creates or collects credentials.

```sh
RELAY_PUBLIC_AGENT=confirm ./demo --cloud --port 8744
```

1. Open [Relay](http://127.0.0.1:8744/), then **Open projects → vercel/ms exercise** as the local Atlas owner. Choose **vercel/ms** and **1c6264b**. This parser exercise only supports that pair. For public UI text files use [Connect repository](catalog.md). The form accepts an English description of the fortnight and fn feature and two to five numeric examples. For the recorded run the request was “Parse fortnight, fortnights and fn as 14 days each. Preserve formatting and existing units.” Enter the two rows above without thousands separators.
2. Choose **Connect compute → Inspect Atlas Linux**. Select the sample node, allow simulated dispatch, then **Link compute**. Check the displayed generation or explicitly choose a ready grant. This local grant exercises Relay's authorization rules. The agent runs from the controller using a cloud model. The simulated node does no computation.
3. Review the disclosure. **Prepare run** persists the request. The terminal now displays the workspace, pool, generation, commit, exact text and examples. Verify these against the page. Type `RUN` followed by a space and the full displayed ID only if correct. Any other answer declines. The web profile alone cannot launch inference.
4. Wait for the result, inspect **Diff** and **Checks**, then **Export PR draft**. Recheck the downloaded ZIP using the command above with its actual path. **Compute → Disconnect → Unlink** retires the sample grant. Stop the server with Ctrl-C. History stays in the local ledger under `.local/cloud`.
5. For another intentional attempt, relaunch the controller and start a new request. A controller accepts at most one new intent. An interrupted or unclear attempt stays held for investigation. It never retries itself. No automatic PR, merge, CI write or model fallback occurs.

The successful Vibe session reported 18,133 ms for the CLI call, 2 agent steps, 20,231 input tokens (12,800 cached), 2,114 output tokens and $0 incremental cost. That duration excludes UI, human confirmation and test time. No invoice was independently checked. An earlier four-step trial ended without a candidate after the agent tried to inspect the workspace. Its status was **Held**. The next run used a new ID and explicit consent, an eight-step ceiling and instructions to write the supplied source directly. No extra tool permissions were granted. The held attempt produced no rejected patch.

## Boundaries

- The [public upstream](https://github.com/vercel/ms/tree/1c6264b795492e8fdecbc82cb8802fcfbfc08d26) is represented by three unmodified Git blobs under [fixtures/ms](../fixtures/ms), including the [MIT notice](../fixtures/ms/license.md). The controller verifies all three SHA-256 pins. A disposable work directory receives the single implementation file and license. No arbitrary clone URL, private repository, dependency installation or shell is exposed to the agent.
- The prompt includes the public source, a temporary target location, bounded edit instructions, the request and examples. The controller provides no private repository, internal tests, environment values or account credentials in that prompt. Existing Vibe authentication, local session logs and provider retention remain subject to the operator's environment. The CLI is a trusted dependency. Tool filtering and a temporary directory do not provide OS-level isolation.
- [Admission](../server/repository.py) requires a workspace-bound key, owner identity, explicit consent and an exact ready grant. There is a second, local operator decision. Confirmation commits a running intent before inference. Disconnect or a new grant prevents stale confirmation. Loss of the grant during execution withholds the result. Previously submitted work cannot be recalled from the provider. Profiles are switchable local fixtures.
- [Generation](../server/repo_agent.py) requests one Vibe tool, `write_file`. [Acceptance](../server/repo_patch.py) permits only a restricted addition to the unit alternatives and one switch group. All other source must be unchanged. Node runs with a fixed harness, an empty environment, constrained filesystem permissions and a timeout. Passing requires improvement, the supplied examples and the independent suite. Free text is context for the agent. Passing tests cannot prove every statement in prose.
- This flow stores its own local intents and evidence in the existing Postgres ledger. It has no VM placement, memory checkpoint, native failover, arbitrary issue support or live CI integration. The older Fleet workflows remain available separately. The demo shows actual cloud inference with emulated pool authorization. Previous AWS trials are historical only.

## Repeat the local acceptance checks

- Run `./demo --test tests/test_repository.py tests/test_repo_patch.py` for the ledger contracts, controlled provider failures, prompt scope, code boundary, archive corruption checks and offline replay. These checks never request a model.
- Run `./demo --cloud --port 8744` with the opt-in variable unset on a fresh local ledger. In a second terminal run `node scripts/browser-repository.cjs http://127.0.0.1:8744`. Chrome uses read-only loopback requests. It checks that no role can dispatch, even with edited inputs. To exercise the existing Timers and Parking flow, follow the [Projects walkthrough](../README.md#first-run).
