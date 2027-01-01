# A crash after the receiver commits

**One synthetic publication was accepted. Relay recovered its receipt after both processes restarted and the branch subsequently rewound.** The HTTP disconnect, SIGKILL, PostgreSQL ledger and SQLite commits were real. The repository, CI service and VM fault were synthetic. No GitHub account or network destination is involved.

[Fault journal](../results/ci/trial.json) · [Browser checks](../results/ci/browser.json) · [Receiver](../server/receiver.py) · [Policy gate](../server/publish.py) · [Recovery](../server/recovery.py)

## Run the experiment

```sh
python3 -I -S scripts/verify_ci.py
mkdir -p output
./demo --proof --output output/my-ci.json
python3 -I -S scripts/verify_ci.py output/my-ci.json
./demo --ci --port 8743
```

The verifier checks the recorded evidence. The proof command starts disposable databases and separate local processes, kills only its own test controller and removes the temporary stores. Use a new output filename. The last opens an interactive setup at [127.0.0.1:8743](http://127.0.0.1:8743), using a dedicated persistent ledger under `.local/ci/`. It can coexist with the default demo. Stop it with Ctrl+C. The private receiver uses HTTP over a filesystem-protected Unix socket. The launcher selects an isolated managed Python if an existing local Python cannot import SQLite.

![Verified recovery and one imported CI receipt](ci.png)

1. Choose **New run**, capture a checkpoint, apply the full fix and select the passing result. Open the base and artifact digests. Choose **Approve exact revision**.
2. Leave **Drop response · lookup** selected. Choose **Publish to test CI**. The receiver commits, closes the HTTP connection without a response, then returns the original receipt on lookup. Inspect **View receipt**. Changing policy before publishing invalidates approval, even after permission returns.
3. Choose **Test recovery** and confirm **Stop simulated worker**. The generation advances and the placement changes. The saved Point predates the fix, so one edit is lost. The selected file and charged receipt remain outside that rewind.
4. Try another run without a checkpoint. The experiment blocks recovery and explains why. A separate run with **Drop response · no lookup** retains one unit for manual review. Never infer that silence means no effect.

[Phone view](ci-mobile.png) · [Blocked branch](ci-blocked.png) · [Automated browser path](../scripts/browser-ci.cjs)

## Transaction boundaries

The operator selects a tested immutable artifact. Approval binds its exact bytes via SHA-256, branch, generation, policy version and base revision. Only the latest successful approval applies. The receiver has one synthetic repository per run. The logical ID is SHA-256 of `ci/publish/` followed by the run ID. Operation IDs are separate. Changing the request key, branch or VM generation cannot create a second publish slot.

PostgreSQL commits a sent reservation before the HTTP write. The cooperative receiver validates the operation and current grant under a run lock and holds it across its own SQLite commit. A policy change or failure fence takes the same lock. The receiver has an independent immutable acceptance log and consults the controller database for authorization. It does not share the controller transaction. In this trusted lab the subprocess has local database access. This is not a credential broker or a guarantee about a third-party API.

| Observed point | SQLite acceptances | Relay receipts | Budget |
| --- | ---: | ---: | --- |
| Lost response, policy v4 revoked, before killing Relay | 1 | 0 | 1 held |
| Both processes restarted, original operation on attempt 2 | 1 | 1 | 1 spent |
| Rewind to generation 2 and attempted stale publication | 1 | 1 | 1 spent |
| Separate run without lookup, including another attempt | 1 | 0 | 1 held |

The [test harness](../scripts/ci_trial.py) sees both stores. Relay never uses the audit helper to resolve a missing response. It uses the original effect ID. A missing store, unavailable lookup, mismatched receipt, malformed revision or ambiguous result never authorizes another send. Operators must investigate held work. There is no automated release on uncertainty. The default mock report command remains a separate historical path.

## Simulated worker recovery

Loss is explicitly injected by an operator. At acceptance, the old branch stops being eligible for effects. A durable operation searches up to 64 restore edges on the same branch and considers only verified, available, simulated shared-ready Points from the active lineage. Legacy records without that evidence do not qualify. A replacement has a reserved identity. State must match the saved workload before generation advances. The UI reports operation elapsed time, placement, the replay gap and up to 64 lost edit summaries. The test does not model failure detection latency. A blocked branch keeps manual review visible. Source drain stays unverified.

The earlier [AWS host-stop experiment](aws-pair.md) used a test supervisor and native shared storage. This new automated path is emulator-only. It does not monitor native workers or provide production HA.

## Race a repository writer and a delayed publication

[Gateway trace and ledger snapshots](../results/ci/races.json) · [Experiment](../scripts/ci_races.py) · [Offline checks](../scripts/verify_races.py) · [Browser run](../results/ci/browser-races.json)

```sh
python3 -I -S scripts/verify_races.py
mkdir -p output
./demo --races --output output/my-races.json
python3 -I -S scripts/verify_races.py output/my-races.json
```

Each case starts a new controller and run. The controller sends real HTTP over private Unix sockets. A temporary threaded gateway holds the first publication in transit and lets reads pass through to the independent receiver. All four cases use normal receiver responses. Only the harness can inspect both databases. Trace times are monotonic nanoseconds relative to each case. The verifier checks ordering, identity and balances. It makes no timing guarantee.

| Case | Receiver observed | Controller observed | Final accounting |
| --- | --- | --- | --- |
| Target HEAD changes | A separate writer advanced R1 to R2 before the first publication arrived. The stale write returned 409. A freshly approved write against R2 returned 201. | Direct refusal released the original reservation. The new operation kept the same logical effect ID. | 1 acceptance, 1 spent, 0 held |
| Delivery after an empty read | GET found no receipt. The original POST then committed with 201 while its operation was still running. | The delayed 404 arrived after commit. Relay held the unit. After revocation and a rewind to generation 2, the operator found the original generation 1 receipt by GET. | 1 acceptance, 1 spent, 0 held |
| Revoked in transit | Permission changed before the delayed POST arrived. The receiver returned 403. | The sender had already timed out. Both lookups returned 404. | 0 accepted, 0 spent, 1 held |
| Delivery after review | The 404 reached Relay before delivery. The original operation had left the running state and the receiver refused it with 403. | A lookup cannot reopen a reviewed publication. The rejection was visible only to the harness. | 0 accepted, 0 spent, 1 held |

In the three delayed cases the sender's socket timed out after about three seconds. Two worker attempts on the original operation produced **one POST** and a lookup. An empty read cannot prove that a request in transit will never arrive. In the accepted case, submitting a different operation key during review also produced no extra POST. The original review remains visible in history after a separate successful reconciliation.

### How the target changes

The private receiver starts each repository at R1. A synthetic independent writer posts an expected base and an artifact digest to `/head/{run_id}`. This advances that repository only. It has no Relay approval, acceptance or budget entry. The writer and CI both compare the expected base with the latest committed revision under SQLite `BEGIN IMMEDIATE`. CI appends its new revision and immutable receipt in that same transaction. A failed receipt insert rolls both back. An identical retry returns the prior receipt without moving a newer HEAD. Legacy stores initialize missing history once from their existing receipts.

For a publication, the revision is the SHA-256 of the concatenated lowercase hex strings for the **approved base**, logical effect ID and approved artifact digest. The independent writer omits the effect ID. Relay checks every field of the original publication as well as the returned revision. A later HEAD is never a substitute for that receipt.

In the console, a changed target prompts **Approve new revision**. An unavailable target pauses approval and publishing. **Look up receipt** sends a read for the original effect only. A missing, unsupported or inconsistent result leaves the budget held. The independent writer is a local lab fixture with access to the protected socket. A real repository would have to enforce its own conditional update, identity and authorization rules.

To replay the 18 console checks with local Chrome, leave `./demo --ci --port 8743` running and run `node scripts/browser-ci.cjs` from another terminal. The script creates synthetic runs in that demo's dedicated ledger and advances the target of its own first run.
