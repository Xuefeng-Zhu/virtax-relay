# One task, two reviews

A team wants a parser to accept "fortnight" and its abbreviations without changing the old units. The examples are the agreement with the reviewer. The short form `2ftn` is what separates the candidate patches.

This is an author-created requirement for the MIT-licensed [vercel/ms at 1c6264b](https://github.com/vercel/ms/tree/1c6264b795492e8fdecbc82cb8802fcfbfc08d26). The two [initial](../examples/ms/draft.zip) and [repair](../examples/ms-repair/draft.zip) sessions supplied real Vibe 5 Flash proposals. This task reuses those fixed sources. Editing examples changes the acceptance decision. It never asks a model for fresh code.

## Two reviews

Use a fresh local workspace on macOS or Linux with [the project prerequisites](../README.md#run-locally), Git, Node.js 24 and POSIX fork. From the repository root run `./demo --cloud --port 8744`. The first install can require package downloads.

1. In [Relay](http://127.0.0.1:8744/), choose **Try sample → New task**. Select vercel/ms under **Project**, enter “Parse fortnight units as 14 days, including the ftn alias” under **Requirement**, then choose **Create task**. Relay opens the plan with [default compute](cloud.md#default-compute-for-new-tasks), the parser examples and one repair enabled. The first submission in a fresh Atlas owner workspace links simulated Linux. No VM is provisioned.
2. To see both patches fail first, choose **Revise spec**, clear **Allow one repair on branch B** and choose **Save new version**. Review the examples and dependencies, then **Approve spec**. Nothing starts until **Run candidates**. Both proposals pass 48/56 with these inputs. Expand the failures. Neither can be selected or exported.
3. Choose **Revise spec**. Change the first example to `3 fortnights` → `3628800000`, keep `2ftn` → `2419200000` and enable one repair. **Save new version**. Check the new digest. Approve again and run. B2 is allowed only if the failed input, expected value and actual value triples from B1 match the recorded feedback. Try changing a correct expectation to a wrong value to see the repair withheld.
4. In **Review**, choose **View all 56** to see the extra alias tests. Inspect the full diff under **Changes** and the run events under **Activity**. Check **Plan**, **Runs** and **Verification**. Choose **Select B for export → Download PR draft**. Selection approves only the exact passing bytes for export. The ZIP contains `PR.md`, `change.patch`, `index.js`, `license.md` and `evidence.json`. No GitHub access or publication occurs. Return via **Tasks**, **Compute** or **Reviews**. **Compute → Disconnect → Unlink** retires the grant. The selected file is retained for read-only download.

Rerun the checks from this release with no service or network. Replace the path with a local download to check that run. The replay checks both archives, spec and approval record, dependencies, reservations, branch observations, three Git patch applications and 20 extra probes of the selected file. These are unsigned consistency checks. They do not authenticate a person, process, model provider or bill.

```sh
python3 -BS -m scripts.verify_workstream examples/workstream/draft.zip
```

The included [v2 record](../examples/workstream/draft.zip) selects SHA-256 `709f9005948d8e4c337fbe1e1c7bbca125f8a66f08c134bce7cc55365bfb1dda`. A fresh run has different IDs, times and random challenges. Its ZIP digest will differ. The selected file should match. To repeat both reviews automatically on an **empty disposable** local ledger with Chrome, use `node scripts/browser-workstreams.cjs http://127.0.0.1:8744 output/new-review` with a new output folder. The script unlinks its sample pool.

## Following a task

For both local examples, **Requirement** accepts up to 500 characters across multiple lines. The first line supplies the task title, limited to 90 characters. Each plan version and its exported evidence retain the full text. Changing that text changes the plan digest. The project defines the executable checks. To change a supported setting, revise the plan.

The task keeps one URL, `#/tasks/ws_…`, through all revisions. The old `#/projects/workstreams/ws_…` link still opens it. **Tasks → List** shows the latest run. Filter by an earlier run ID to find the same task and open **Runs** for all versions. The two decisions are separate. An owner reviews a spec before an explicit start, then selects an exact passing artifact for local export. A new grant requires a new spec and approval.

The read-only [task projection](../server/task_view.py) uses the authorized record returned by `/api/workstreams`. There is no second queue or mutable board. The board shows observed states, so a fast evaluation can skip a visible intermediate column.

| Column | Meaning |
| --- | --- |
| Backlog | Explicitly started and waiting for admission. |
| Planning | Review the spec or start an approved plan. |
| Implementing | The worker has claimed the run before the first evaluation reservation. |
| Verifying | At least one evaluation has been reserved while the run is active. |
| Review | Select a passing file, revise a failed spec, or investigate a held or inconsistent outcome. |
| Done | A selected final attempt matches the approved local artifact. Download is a separate browser action. Nothing has been published. |

Run `RELAY_CHECK_GRANT=1 node scripts/browser-workstreams.cjs http://127.0.0.1:8744 output/task-grants` against a fresh disposable sample to also check that reconnecting cannot reauthorize a stale plan. The extra task is approved for testing but never dispatched. Both tasks remain in that sample ledger after unlinking.

## Execution record

After approval, **Run candidates** sends one idempotent request. HTTP 202 returns the queued version and a stable `run_id`. The [Fleet scheduler](../server/fleet.py) admits it against the granted sample pool and available slot. You can leave the page while it runs. Return through Tasks, Reviews or Compute to see that same ID.

- The [versioned plan](../server/execution.py) fixes review, preparation, A1 and B1, optional B2, selection and draft. The owner reviews the revision, examples and repair budget before dispatch. The worker cannot supply a different plan.
- PostgreSQL commits the version binding, run, intent, queue entry and [durable workflow](durable-workflows.md#how-relay-uses-the-engine) together. Evaluation reservations precede work. A queued run survives restart. When a local worker disappears, Fleet can resume after lease expiry and reuse committed assessments and reservations. The controller checks the current grant again before accepting results. A possible external effect with an unknown result stays in manual review.
- **Activity → Run** separates the execution status from the workflow phase. For example, completed and tested means that execution released its slot. Check the individual attempts before selecting. A completed local fork records its parent and generation. It has no machine ID, reusable Point or restore action.
- Existing workstreams stay readable at their original URLs. No historic result is enqueued by migration. Workstream commands remain under `/api/workstreams`. A VM action sent to a workstream ID is rejected. [Private Live](live-factory.md) shares the view and intent format but has an isolated one-use ledger and separate consent.

## What survives

```text
Project + grant generation + examples + repair limit
                 ↓ owner reviews an exact spec
           prepared worker  ───── disk copy → cold control
              ┌──┴──┐
             A1     B1 → B2 only on matching failures and a reservation
              └──┬──┘
          controller checks → owner selects exact hash → local PR bundle
```

- **Control.** [FastAPI and PostgreSQL](../server/workstreams.py) keep workspace, version, approval, run identity, evaluation reservations and selection outside the workers. A revision pins both proposal archives and the pool generation. Operators can draft and run. Owners approve and select. Viewers can inspect. Reconnecting a changed grant requires a new review. Commands bind the idempotency key to the profile, path and payload. The engine persists the pending selection across restarts. Interrupted live actions and legacy claims without a lease stay held with their reservations. This is a single-controller demo with synthetic identities. The budget counts evaluations.
- **Local execution.** A dedicated [Python worker](../scripts/line_guest.py) commits to a memory-only random value at sequence zero, then forks. The controller supplies distinct challenges after the split. A and B use separate file trees. The cold interpreter receives only the expected digest for the file. It must read the same baseline bytes from disk and produce a different commitment. Before every write the worker checks the exact previous bytes. After B2, all three workers reread disk and respond again. [Node acceptance](../server/line_runtime.py) runs independently on the controller against the returned sources, with A1 and B1 assessed in parallel. The elapsed interval includes preparation, mailbox waits, reservations and tests through final readback. It excludes teardown and later verification. It is not a speed comparison. This trusts fixed reviewed source files and is unsuitable for arbitrary code.
- **Native experiment, separate from the browser.** [PointDriver](../scripts/line_native.py) uses the pinned 0.1.25 SDK on a dedicated empty local one-server installation. A synced [Point](https://docs.virtax.dev/concepts/points) captures the running interpreter and filesystem together. Hibernate A, restore B from the Point with its own disk copy, wake A, then boot a cold OCI guest on another disk copy. Compare the same challenges and independent acceptance. A checkout alone cannot recover the prepared memory. The experiment journals lifecycle timings, provider observations and cleanup. The SDK journal retains the older field name `request_to_verified_shared_ready_ms`. On this topology it only observes local provider readiness. No shared storage durability, live migration, host-loss recovery or safe source drain is established here.

### Native scope

After local dependency setup, use the controller Python environment (substitute `.venv-sqlite` if applicable). With no approval argument this command verifies the pinned archive and exits before inspecting any host.

```sh
.venv/bin/python -m scripts.line_native examples/workstream/draft.zip
```

A separately authorized operator must run on the empty private host, with Linux 6.17+, KVM, matching headers and loaded Virtax module, one local serving worker, 4 CPUs, at least 5 GiB available memory and 6 GiB available storage. Supply `--approved-empty-host` with the exact printed digest and `--output` with a new local directory only after approval. The benchmark reserves at most three evaluations in its own journal. It accepts only the shipped sample. Never reuse a browser grant as host authorization. Inspect `events.jsonl` for cleanup even when `report.json` exists. Retain unresolved ownership for review. The release tests use SDK doubles. [Earlier native trials](evidence.md) cover different workloads.

## Design references

[Factory workstreams](https://docs.factory.com/workstreams/overview) informed the persistent requirement. [Kiro specs](https://kiro.dev/docs/specs/) informed reviewable dependencies. [Cosmos](https://www.augmentcode.com/product/cosmos) and [Augment's process](https://www.augmentcode.com/blog/beyond-ai-coding-agents-how-we-built-augments-software-factory) informed the feedback gate. [Devin](https://docs.devin.ai/work-with-devin/advanced-capabilities) and [OpenHands](https://docs.openhands.dev/enterprise/index) informed the separation of candidate sessions and execution authority. [Virtax architecture](https://virtax.dev/architecture/) informed the disk-only control.

## 演示提纲（约 2 分 20 秒）

- 0–25 秒，从首页进入 Workstreams，说明公开仓库、作者自拟需求、历史补丁和本地模拟授权。
- 25–55 秒，禁用修复，审批 v1，运行后展开两份失败记录，指出导出仍被锁定。
- 55–95 秒，调整验收样例并启用一次修复，重新审批 v2，展示 A1、B1 和 B2 的真实结果。
- 95–120 秒，对比两个分支与冷启动的内存标记和文件，明确本次为本地进程实验。
- 120–140 秒，选中 B，下载草稿并展示离线复验。保留 v1 的失败历史，未发布 PR。
