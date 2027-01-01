# One private Software Factory run

A maintainer wants to add fortnight units to [vercel/ms at 1c6264b](https://github.com/vercel/ms/tree/1c6264b795492e8fdecbc82cb8802fcfbfc08d26). The first brief mentions the full word and `fn`. A second brief adds `ftn`. The product compares both patches against exactly the same examples, including `2ftn`. This is an author-created requirement. There is no upstream issue or pull request.

## Review a downloaded draft

Use Python 3.12+, Git and Node 24 from the repository root. This does not import Virtax, provision machines or contact the agent.

```sh
python3 -BS -m scripts.verify_live examples/live-factory/draft.zip
```

The verifier checks the original source and license, restricts the two edits before evaluating any JavaScript, reapplies both diffs, reruns the checks, compares the chosen file and runs 20 more probes. It also checks event order, VM and disk identity, the Point, fresh challenges, branch readbacks and cleanup. These are unsigned consistency checks. They cannot prove that a model call took place or that a cloud bill is final.

## Private operator web mode

The regular sample and archived Workstreams remain offline. The native workstream is a separate, explicit entry to the same React application. It has one fixed specification, a single operator and a one-use handoff directory. It grants no access to existing Fleet resources. The private worker must be configured and authorized independently.

1. Build the frontend with `npm --prefix web run build` after normal installation. Use a fresh private directory on a trusted local filesystem. Verify your existing Vibe entitlement and disable paid overage before authorizing live generation. The CLI reports cost after generation. No account is created.
2. Only for an authorized run, start `.venv/bin/python -m server.live_factory output/my-new-run --confirm-vibe-pro-and-private-worker`. Open `http://127.0.0.1:8748/` and use the local session from the new directory's `session` file. Keep the session private. Stop the controller with Ctrl+C. The operator capability is local to this process. The run grant lasts 30 minutes. Creating a file named `revoked` in the directory prevents subsequent dispatch or selection. In-flight external operations may still complete.
3. Review the examples, approve the specification, then choose **Generate two patches**. The controller reserves each call before starting a fresh Vibe 5 Flash session. Only the public parser and fixed instructions go to the agent. The output must satisfy a restricted edit grammar. Uncertain generation stops the run without retry. Review the actual changes and local results.
4. **Run on AWS** releases the exact approved job to the separately armed private test worker. This button alone cannot provision infrastructure. There is no browser input for a hostname, shell command, code upload, SSH key or model credential. Without a worker the job waits and cannot pass. The test adapter used for the recording was scoped to one disposable instance. There is no shared tenant service or generic cloud launcher in the web server.
5. The host validates the job, passes the original parser and allowlisted patch hashes to a resident Python worker, captures a local Point, hibernates A, restores B on an independent disk and wakes A. A third VM cold-boots a copy of the frozen disk. All three answer fresh challenges. The agent process and Vibe session remain outside the snapshot. This tests single-worker continuation and isolation, not failover.
6. A Node process on the AWS host assesses the bytes read back from both workspaces. The controller repeats acceptance before selection and export. Only a passing hash may be selected. The downloaded ZIP contains a proposed PR, patch, full selected file, license and evidence. The local download never publishes, opens a PR or writes to real CI.

The one-shot adapter stores its state and operation intents in `ledger.sqlite3` under an exclusive owner lock. It publishes a one-use handoff only after recording the exact dispatch intent. `record.json` is an inspection copy. Editing it cannot approve or resume a run. Sample profiles have no authority here. The shared execution view includes ID, phase, checked attempts and observed Point history. This private process does not join the sample PostgreSQL queue.

After the original controller has stopped, inspect an existing journal offline with `.venv/bin/python -m server.live_factory output/my-new-run --reconcile-only`. This takes the exclusive lock and **persists a hold** on unresolved generation or dispatch. It never sends another job, reuses the session, refunds a reservation or grants new access. Retain the directory and investigate uncertain outcomes manually. A legacy folder with only JSON cannot be adopted.

## Local tests

```sh
.venv/bin/python -m pytest -q tests/test_live_factory.py tests/test_live_factory_journal.py tests/test_live_proof.py
```

These tests use local processes, archived test inputs and SDK doubles. No model request or AWS instance is needed.

### Host handoff boundary

The recording used a separate, one-shot operator bridge with a spend guard, a pinned SSH host key, resource checks, and independent cleanup. That account-specific provisioning harness stays outside the web application. A trusted operator can check the host-side module import with `python -m scripts.live_worker --imports-only`. This check starts no machines. The actual run requires a compatible, empty, dedicated Virtax 0.1.25 installation and a separately authorized operator. Do not point it at a shared cluster.

- Verify the reserved run, specification, two call records, dispatch claim, unexpired permission and both file hashes against the operator's ledger. Only one worker may claim a run. The browser never receives provider credentials.
- The private bridge supplies just the reviewed `job.json` via stdin to the host module in its main thread. The module uses the existing native adapter. Its `trial` directory must not exist at entry. Provider authentication belongs to the host controller only.
- Compare the returned report digest and streamed journal with the on-host files, confirm an empty SDK inventory, validate the receipt, check the grant again and atomically deliver `report.json`. Failure or ambiguity should produce `failed.json` and manual review. The web controller accepts no report uploads.
- Only after separate infrastructure teardown and verification may the operator mark `clean.json` with `{"terminated":true}`. The SDK cleanup event covers Virtax objects alone. A copied local file is not remote attestation.
