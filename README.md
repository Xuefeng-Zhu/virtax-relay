# Virtax Relay

Relay lets a team deploy an application, investigate a failure on a copy of the
running VM and review a fix in the same project. It uses **Virtax Points** to
preserve memory and writable disks together, including the state of PostgreSQL
and Redis at the moment they disagree.

## Start here for the Virtax Holiday Hackathon

[Try Northwind in Relay](https://virtax-relay.onrender.com) · [Watch the demo](https://youtu.be/uPLXt1qWlR0)

Choose **Try Relay**, then **New API task**. Review the release, investigate a shipment incident
and decide when to retry the delayed orders. Each visitor gets a private workflow
with real approvals stored in PostgreSQL. Agent edits and infrastructure actions
are replays. The [public demo](docs/render-demo.md) runs without a live Virtax cluster.

[What we built during the event](#built-during-the-hackathon) · [Implementation](server/hub_virtax.py) · [Results and limits](docs/hub-acceptance.md)

### Verify the two-worker Virtax trial

PostgreSQL marked order **1105** incompatible while Redis still showed it as
pending. Relay captured a Point on one Azure worker and restored it on another.
The memory marker, three disk markers and mismatch survived. On a separate
clean base we reproduced the bug and applied a prepared API fix. Independent
QA and Preview guests each rebuilt the fix and shipped both test orders once.
The candidate stopped for human review.

Run this from the repository root on macOS or Linux with Python 3.12+.
It takes seconds and needs no packages, Docker or cloud account.

```sh
python3 -I -B -S scripts/verify_hub_trial.py
```

Look for `PASS`, the fork from `worker-1` to `worker-0` and a candidate ready
for review at **422.687 seconds**. The [verifier](scripts/verify_hub_trial.py)
checks the [archived observations](results/hub-handoff/trial.json) across
seven guest identities. The records are unsigned. The offline check cannot
authenticate the provider or rerun the VMs. [Inspect the trial](docs/hub-repair.md#cross-host-repair-result).

### Watch the local Northwind walkthrough

All six services report healthy, but **16 express orders are stuck**. Chrome
drives the project from a feature request through deployment, [incident review](docs/ui/northwind-incident.png)
and [repair checks](docs/ui/northwind-repair.png). Fixing the API restores new
orders. Requeuing the backlog requires separate approval.

Use a desktop with Chrome, Git, uv, Node.js 24, npm, OpenSSL, a running local
Docker engine with Buildx and internet access. Check the [Docker settings and other prerequisites](docs/hub-repair.md#run-the-browser-walkthrough)
first. Allow a few minutes. Omit `--watch` for headless Chrome.

```sh
./demo --hub-journey --watch
```

Expect `Incident closed. 16 requeued, 18 shipped.` This separate local test
uses real Git commits, containers, PostgreSQL and Redis with synthetic orders.
It scripts edits and approvals and simulates GitHub, Virtax and the carrier.

![Northwind in Relay showing the six healthy services and their declared dependencies in the local walkthrough](docs/ui/northwind-services.png)

| What you want to see | Where to start |
| --- | --- |
| Run the project UI | [Start the Software Hub](docs/hub.md#start-a-local-control-plane) to create a project. The Hub starts empty. |
| Reproduce the local flow | [Run the single-project test](docs/hub-repair.md#follow-one-project-from-development-to-incident-closure) with local Git, Docker, PostgreSQL and Redis. The test uses scripted edits and approvals, simulated GitHub requests and controlled VM receipts. |
| See the native implementation | [Point capture and restore](server/hub_virtax.py), [worker integration](server/hub/virtax.py) and the [incident-to-review drill](scripts/hub_virtax_handoff.py). |
| Prepare a native Virtax lab | See the [isolated lab setup](docs/hub-virtax.md) and [two-worker repair procedure](docs/hub-repair.md#from-a-private-investigation-to-a-repair-candidate). The native drill needs dedicated hardware and operator-prepared images and journals. |
| Check what was measured | [Trial details](docs/hub-repair.md#cross-host-repair-result) and [acceptance matrix](docs/hub-acceptance.md) distinguish local simulations, cloud trials and open production checks. |

The default [snapshot policy](docs/hub-incidents.md#capture-and-preserve) captures on
incidents. Scheduled whole-VM snapshots are opt-in because they caused a substantial
[tail-latency regression](docs/hub-performance.md#protected-northwind-measurements)
on the test workload. Production rollout remains closed.

## More ways to run Relay

The standalone workflows below use their own demo entry points. For the
hackathon project, use the [Software Hub quickstart](docs/hub.md#start-a-local-control-plane).

**Follow one task from a requirement to a reviewable patch.** Approve the plan, run competing changes against the same revision and compare their results. Relay keeps the failed attempts alongside the selected file. Download a PR draft without giving Relay GitHub write access.

**[Run the durable workflow engine independently](docs/durable-workflows.md)** with Python and PostgreSQL. From this directory, install the SDK with `python -m pip install ./durable`. With the [local development dependencies](#run-locally) installed, run `python -m scripts.durable_example` to try checkpoint recovery, parallel work, a timer, a signal and an approval.

**[Run workers on separate hosts](docs/worker-ha.md)** against one PostgreSQL ledger. If the active host disappears, a peer can finish approved local checks after lease expiry. For a guest with live memory and a boot disk, opt a Durable Activity into [Virtax Point recovery](docs/activity-point.md) on a dedicated pair. For a control host failure, use the [three-host deployment](docs/control-ha.md) with replicated PostgreSQL and Ceph.

**For public GitHub tasks, connect Virtax first.** [Check the required guest profile](docs/virtax-tasks.md). The private Next.js launcher requires an authorized pool unless you explicitly choose local development. The sample workspace cannot grant native access. This integration has local transport and browser coverage only.

**[Try a versioned factory workflow](docs/factory-blueprints.md)** with a simulated issue, a local test run and a separate decision for a simulated ready-for-review PR. The stock demo has no GitHub write credentials.

**Start locally** from the repository root with `./demo --cloud --port 8744` and [open Relay](http://127.0.0.1:8744/). Choose **Open projects → Create order task**. Enter “Export all matching shipped orders as CSV” and choose **Create task**. Three orders match a filter, but only two fit on screen. Review the default scope or change it under **Edit plan**. Approve the plan before starting a run. Compare missing orders and totals, then open the downloaded row that explains the difference. A local browser checks the selected behavior before you can export a runnable PR draft. [Prerequisites](#run-locally) · [Walkthrough and replay](docs/order-acceptance.md)

**Test a change on a public GitHub form.** After [local setup](#run-locally), run `./journey-demo` and open [Projects → New GitHub task](http://127.0.0.1:8794/). Pin a public revision, choose a customer field, answer a question and approve the plan. Inspect what Chrome accepted, rejected or shortened. The [walkthrough](docs/github-journey.md) uses two offline CLI roles, a real GitHub read and a local patch. It never runs repository scripts or sends a form.

**Start with a GitHub URL and a request.** [Run the interactive Next.js workflow](docs/brief.md). Pick a public branch in Relay. Review a proposed plan and any material question. After you start, QA explores the app, reports a failure to the coding agent and evaluates the rebuilt patch. [Compare the same screen region and state](docs/brief.md#review-browser-evidence) before and after the change. If QA and the browser disagree, review the evidence before spending another attempt. A passing patch waits for your decision on a local PR draft. [Verify the two recorded trials](docs/brief.md#recorded-trials) if you have the local evidence.

**Use a preselected revision.** Use the [reviewed public project launcher](docs/public-next.md) for an independent QA session in Chrome, a bounded code change and a fresh local build. Inspect the same interaction before and after, then decide whether to approve a local draft.

**Start an unattended Next.js repair.** Follow the [private Shopfront setup](docs/unattended-shop.md). Approve the cart policy once, start the run from Projects and return to review the tested patch. Two CLI roles use fresh sessions. Relay checks the proposed code, rebuilds and repeats the browser journey automatically. This lane is limited to one public revision and a constrained edit.

**Bring your own agent CLI.** [Configure coding and QA separately](docs/agent-cli.md) for the browser workflows. Start with the offline executable example or connect your trusted CLI through a local adapter. The plan pins both roles. Review them before starting. The built-in Vibe adapter remains an explicit option.

**Run a live browser repair.** In the [private order workflow](docs/order-agent.md), describe the shipment export you need and confirm its columns. A QA agent plans an extra browser journey and reviews downloaded orders. The coding agent uses those findings to edit the exporter. Relay independently compares the files to the order ledger and leaves the patch for your approval. The app and orders are synthetic.

**Test a change across two Next.js pages.** [Launch the private cross-page workflow](docs/cross-pages.md). Add a Completed page to a pinned public app. QA inspects the original page, chooses data and actions, then revisits the changed app to plan the return journey. Review what survived a reload alongside the two-file diff. Only an owner can select the result for a local PR draft.

**Run a React or Next.js change through Chrome.** [Start the private app broker](docs/github-app.md) to choose a reviewed public GitHub app or a matching fork. Describe a duplicate-task rule. Relay verifies the commit and lockfile, installs dependencies, builds the app and exercises its full task lifecycle. The coding agent can repair a failed patch once before you review the diff and browser evidence. This local workflow supports two specific application layouts and a bounded code change.

**Change a real GitHub form.** [Start the private form broker](docs/github-form.md), choose a public MIT HTML file from your account or a public URL and describe one input rule. The coding agent writes a patch. A separate QA session judges observations from offline Chrome and can request one automatic repair. Review the exact change before downloading a local draft. [Replay the recorded Clean Blog task](docs/github-form.md#replay-without-a-model) without calling a model.

**Browse GitHub or change UI text.** Use the [read-only GitHub setup](docs/catalog.md#pick-a-repository-from-github) to pin a public branch. The existing text editor supports selected UI text files. Neither path grants private access or pushes to GitHub.

**Inspect a live Software Factory run.** The [private operator workflow](docs/live-factory.md) starts fresh Vibe 5 Flash sessions in the browser-controlled workflow, checks their patches on separate Virtax workspaces and exports a local draft. Verify a downloaded live artifact offline with `python3 -BS -m scripts.verify_live /path/to/relay-pr.zip`. The ordinary sample below uses recorded proposals and cannot dispatch to AWS.

**Follow one change across two reviews.** In [Tasks](docs/workstreams.md), approve the examples, compare two failed patches, then permit one correction. A fresh run replays recorded Vibe proposals on separate local processes. The controller retests each file and keeps the failed attempts beside the selected diff. No account or model is needed. Replay the [exported review](examples/workstream/draft.zip) with Python 3.12+, Git and Node.js 24.

```sh
python3 -BS -m scripts.verify_workstream examples/workstream/draft.zip
```

**Try the recorded code repair offline.** A parser passed all 49 existing upstream tests but missed one new shorthand. Compare the failing and corrected drafts with Python 3.10+, Git and Node.js 24. These commands use no model or network. The public text example only needs Python and Git.

```sh
python3 -m scripts.verify_code_repair examples/ms-repair/draft.zip
python3 -m scripts.verify_catalog examples/catalog/draft.zip
python3 -m scripts.verify_repository examples/ms/draft.zip
```

| Workflow | What actually ran | Review |
| --- | --- | --- |
| **Northwind Orders** | Chrome exports CSVs from two local Python/SQLite apps. Switching the approved export scope reverses which patch qualifies. Both share synthetic orders and test roles. | [Reproduce the comparison](docs/order-acceptance.md) |
| **vercel/ms with test feedback** | Vibe 5 Flash added fortnight parsing. The first patch passed 48/56 checks. After eight failures for the extra alias, the second passed 56/56. Offline replay also probes 20 cases. | [Both code drafts](examples/ms-repair/draft.zip) · [Reproduce](docs/code-repair.md) |
| **Connect repository** | The VS Code extension description missed the requested phrase and ran 90 characters over the limit. With that feedback, Vibe 5 Flash produced an 83-character revision that passed all four checks. | [Both attempts](examples/catalog/draft.zip) · [Connect a public file](docs/catalog.md) |
| **vercel/ms with one draft** | The agent changed a pinned JavaScript parser. The verifier replays 42 checks and runs ten additional probes. | [Parser draft](examples/ms/draft.zip) · [Reproduce](docs/public-repository.md) |
| **Timers / Parking** | Compare two fixed local patches against your own examples. No account or model is required. | [Start locally](#first-run) |

Public workflows use a local controller and simulated compute grants. Live browser tasks require trusted adapters and explicit terminal approval. The legacy text and native handoff paths retain their existing provider requirements. The offline checks can verify artifacts and behavior. They cannot authenticate a model call or bill. The [private Virtax workflow](docs/fleet-links.md) and [recorded native trials](#what-survives-an-interruption) are separate.

## First run

Install the [local prerequisites](#run-locally). Start the local controller from the project directory.

```sh
./demo --cloud --port 8744
```

Open [Relay](http://127.0.0.1:8744/). Choose one path. For a live request, first review [the public file limits and terminal options](docs/catalog.md#run-a-fresh-request). External reads and model generation start disabled.

- **Try sample → New task** asks for **Project** and **Requirement**. For vercel/ms, try “Parse fortnight units as 14 days, including the ftn alias.” **Create task** opens the plan with the project's checks and [default compute](docs/cloud.md#default-compute-for-new-tasks). On first submission in a fresh Atlas owner workspace, Relay links simulated Linux automatically. Review or revise the defaults, then choose **Approve spec** and **Run candidates** separately. [Reproduce the failed review, revision and PR draft](docs/workstreams.md#two-reviews).
- **Open projects → Create order task** preselects Northwind Orders. Enter “Export all matching shipped orders as CSV” and choose **Create task**. The plan defaults to **All matching orders**. After approval and a run, use **Preview A** or **Preview B** to download the files. Both sample projects save your requirement for review and replay fixed proposals. [Compare the two exporters](docs/order-acceptance.md).
- **Open projects** opens the local Atlas sample. In **Timers**, specify that `2m15s` must return `135000` milliseconds. Choose **Link sample compute → Inspect Atlas Linux**, select the worker and explicitly allow simulated dispatch. Choose **Link compute**, then **Start run**. Inspect candidate B's regression tests and your acceptance examples. **Select result → Download duration.py** saves the verified file. You can stop here. Optional synthetic CI needs a separate approval. Cancel an unpublished job or clean up a published one to release its allocation.
- **Set up a VM** walks through the [owner instructions](docs/fleet-links.md#connect-one-linux-vm) for an empty Virtax server. The guide can read a local compatibility file. Live access requires a separate private gateway, a verified forward and explicit consent. Choose the shared-storage path before installation for two workers.
- **Try sample** opens the Atlas workspace with local simulated compute. Choose **Add compute → Atlas cluster**, select one node, grant simulated dispatch and link it. Choose **Run first job → Queue job**, compare branches, select the 8/8 file and download it. **Cancel job** releases the simulated allocation. **Compute → Disconnect → Unlink** retires its grant. [Walkthrough and roles](docs/cloud.md) · [CLI](docs/cli.md#try-workspaces-and-compute-pools)
- **Explore recorded runs** opens archived AWS results in read-only mode. [Offline verification](docs/evidence.md) requires no account.

**Try a failing requirement.** Set the expected value for `2m15s` to `999`. Even with 8/8 built-in tests, candidate B must be blocked. Cancel that run and return to Projects. Correct the example and start a second run. The spec digest changes while the starting file and candidate bytes stay the same. Parking uses minutes and cents instead. [Design and criteria (中文)](docs/software-factory-design.zh-CN.md) · [Product research (中文)](docs/software-factory-research.zh-CN.md)

For the automated Projects walkthrough use a fresh disposable ledger and run `node scripts/browser-factory.cjs http://127.0.0.1:8744 output/factory-screens` in another terminal. It changes local sample state, exercises a lost synthetic CI reply and releases its test allocations. Use a separate fresh copy for the older workspace walkthrough below.

**Define your own checks** in the sample workspace under [Templates](docs/templates.md). Review an inventory rule, pause a delivery check, tighten the rule and resume the original version. Download and verify the JSON report. This runs locally on synthetic inputs with simulated placement.

**Find your work.** Home prioritizes decisions and tasks you can continue. Projects contains Northwind Orders, the pinned parser and a separate read-only catalog. Tasks offers Board and List views. Search by title, task ID or any run ID. Reviews links plan approvals and result selections to that same task. Compute shows grants and placement history. Settings shows your sample identity and access. Built-in sample jobs and inventory exercises retain their separate controls.

**Follow a run.** Collapse the desktop sidebar to keep more of the comparison in view. Hover or focus an icon for its label. Open a task from Tasks, Reviews or Compute and choose **Runs** for version history or **Activity → Run** for its ID, revision, checks, fork origin and events. A completed evaluation may still need a selection. Downloading the draft is a separate local action. Fleet jobs use **Run audit**. Private Live uses the same [execution fields](docs/workstreams.md#execution-record) with its own authorization.

Choose **Search** or press **⌘ K** on Mac or **Ctrl K** on Windows and Linux to find pages and loaded work by name or ID. Arrow keys move the selection. **Enter** opens the destination and **Esc** returns to the previous control. The palette only navigates. Approval, dispatch and publication still require their usual controls. On a phone, use the magnifying glass in the workspace header. [UI component notes](web/src/components/ui/README.md)

To exercise this path in Chrome, start a **fresh disposable** copy with the command above. In its project directory, run `node scripts/browser-journey.cjs 8744` in a second terminal. This test changes the local Atlas sample ledger. It refuses an occupied workspace. Set `RELAY_CAPTURE_DIR` to an existing empty directory for desktop and mobile screenshots.

The sample profiles are local test identities. Anyone on this trusted machine can switch roles. The sample cannot call private worker endpoints. Selecting a file leaves synthetic CI approval separate. Unlinking a private worker leaves its cloud host running. [中文接入调研](docs/onboarding-research.zh-CN.md) · [Virtax commercial terms](docs/cloud.md#licensing)

For the original local single-workspace queue, Intermission and CLI examples, use [Fleet](docs/fleet-links.md) with `./demo --fleet --port 8744` instead. Stop the other launcher first. Each mode has its own local ledger.

## What survives an interruption

- **Two AWS workers, one forced stop.** Local Chrome linked two Virtax workers. With the source EC2 instance stopped, Relay restored the newest shared Point on the other worker, replayed one missing edit and matched the original file with **8/8 tests** passing. Stop request to replay took about **28.4 s**, including detection. The control plane and storage stayed up. [Recovery timeline](docs/byoc-pair.md) · [Browser result](results/byoc-pair/screenshots/04-complete.png) · Verify offline with `python3 -I -B -S scripts/verify_pair_web.py`.
- **Native Virtax on AWS.** A Python coding agent paused after its first edit. Wake and a new VM restored from the Point each answered a fresh challenge with the original bytes from an anonymous pipe. A cold boot recovered the same file, session and PID but different bytes. The restored branch made the next edit and passed **9/9 test groups** across 1,441 inputs. [See the control](docs/agent-point.md) · [Inspect the diff](results/agent-point/fee.diff)
- **Intermission · native Virtax on AWS.** A prepared urgent job returned a verified result within 500 ms in **12/12** runs with a Point requested at 84 MiB. Median latency was **404 ms** and the slowest result took **436 ms**. Both jobs finished **60 ms sooner** at the median than with on-demand hibernation at the same marker, including standby preparation. All 48 runs retained the first 96 MiB of background work. [Three batches and both controls](docs/intermission-window.md) · [Previous 42 ms penalty](docs/intermission-paced.md) · [Local Fleet emulator](docs/intermission.md)
- **Local purchase review.** A $180 invoice stayed in memory while the purchase order changed. A $25 quantity discrepancy became a $6 price discrepancy. Relay blocked the old approval. After reapproval the synthetic receiver committed once, lost the reply and returned the original receipt on lookup. [Inspect both lost-reply cases](docs/invoice-proof.md)

[Evidence index](docs/evidence.md) · [Earlier Fleet demo guide](docs/demo.md) · [CLI walkthrough](docs/cli.md) · [Architecture](docs/architecture.md)

**Local Chrome → AWS Virtax.** The [native wizard](docs/byoc-web.md) enrolled one worker and dispatched a bounded coding job. We stopped the SSH forward for **52.35 s**. The browser saw HTTP 503. Restoring transport left the grant stale until the owner clicked **Reconnect**. The same job continued from the original VM and the downloaded file matched the passing 8/8 branch. [Consent](results/byoc-web/screenshots/01-consent.png) · [Expired grant](results/byoc-web/screenshots/06-stale.png) · [Selected result](results/byoc-web/screenshots/09-download.png). Verify offline with `python3 -I -B -S scripts/verify_byoc_web.py`.

**Host-side BYOC trial.** Fleet scheduled a synthetic coding job on an enrolled Virtax worker. A new controller saw a 50.79 s heartbeat gap, blocked stale dispatch and resumed the same guest after explicit reconnection. The winning branch passed 8/8 tests. This bounded host-side test runs separately from the browser simulation. [Read the trial and limitations](docs/byoc-native.md) or verify the archive with `python3 -I -B -S scripts/verify_byoc_native.py`.

## Reproduce the evidence

**Offline first.** From this directory on macOS or Linux with Python 3.11+, run

```sh
./relay verify
```

Expect nine passes in the original suite. This checks four native and five local **archived** trials using the standard library. Missing or inconsistent evidence fails the command. The logs are unsigned. This check neither boots VMs nor authenticates their origin. [Raw records and individual verifiers](docs/evidence.md)

Check the three 48-run series, earlier same-host Point comparison, first storage trial, repeated urgent results, standby comparison, original cold trial and local Fleet comparison separately. Each native check recomputes a 384 MiB stream locally.

```sh
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-window
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-paced
python3 -I -S scripts/verify_intermission_native.py --series results/intermission-balanced
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-throughput-repeat
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-overlap
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-throughput
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-stability
python3 -I -S scripts/verify_intermission_native.py --bundle results/intermission-standby
python3 -I -S scripts/verify_intermission_native.py
python3 -I -S scripts/verify_intermission.py
```

## Run locally

**Fresh synthetic workflow.** Use a non-root macOS or Linux account with [uv](https://docs.astral.sh/uv/) and Node.js 22.12+ with npm. Leave `RELAY_DATABASE_URL` and `RELAY_OPERATORS_FILE` unset. First use needs downloads and npm install scripts unless dependencies are cached. The launcher installs managed Python 3.13, builds the UI and starts private PostgreSQL. No Docker, API key or model account is needed. The orders workflow also requires a local installation of Google Chrome and a Python environment with SQLite. Its interactive walkthrough was tested on macOS.

For the original single-workspace demo, stop any preview on the same port. In terminal 1 start [Fleet](http://127.0.0.1:8744/#/fleet) and wait for the local URL.

```sh
./demo --fleet --port 8744
```

To try **Intermission**, choose **New job → Duration parser → Batch → Queue job**. After the first batch choose **Queue urgent job** and submit promptly. Follow the two linked runs in **Scheduling history**. This is one simulated allocation per tenant. No VM or physical memory is released in the local demo. Verify its separate three-policy recording with `python3 -I -S scripts/verify_intermission.py`.

For the **invoice workflow**, in terminal 2 from the same directory, submit one job. Keep the key for a retry. For a new job use a new key.

```sh
id=$(./relay run invoice --key po-demo-01-create --wait 15)
./relay status "$id" --json
```

1. Open the printed link. Inspect the two invoice lines and click **Approve R1**. Leave **Record exception** untouched.
2. Click **Pause**, then **Change PO to R2**. Compare the paused calculation with the live order. Click **Resume**. The old approval is stale. Look for **zero** exceptions, spent units and holds.
3. Review the changed price. Click **Approve R2**, keep **Drop response · lookup** selected and click **Record exception** once. Confirm **one receipt and one spent unit**. Choose **Clean up** and confirm. The receipt survives cleanup.
4. Inspect the same run from the terminal. On another job, **Drop response · no lookup** leaves one unit held for review even after cancellation. Relay never resends on an empty lookup.

```sh
./relay status "$id" --wait 15 --json
./relay logs "$id" --json
```

Stop with Ctrl+C. History stays in `.local/fleet/`. The invoice worker is a waiting local Python child. It uses synthetic documents and has no native Point, payment or supplier connection. [CLI pause and resume](docs/cli.md) · [Coding branches and synthetic CI](docs/fleet.md) · [Single-run console and failure tests](docs/lab.md)

![Fleet compares the original invoice with the revised synthetic order before allowing a new decision](docs/invoice-review.png)

**Fresh automated check.** With the same prerequisites, this runs lost-acknowledgement admission and both invoice outcomes against temporary stores. No browser or running server is needed.

```sh
./demo --test tests/test_cli.py::test_real_fleet_lost_creation_ack_and_replay tests/test_invoice_trial.py::test_fresh_local_invoice_cases
```

## How Relay keeps a rewind safe

```text
Browser or CLI ──► FastAPI + reconciler ◄──► PostgreSQL
                          │                 run, generation, policy,
                          │                 approvals, budget, receipts
                          ├─ Native console ─► Virtax SDK ─► VM / Point
                          ├─ Local Fleet ────► code emulator / invoice process
                          └─ Local effects ──► HTTP receiver ─► separate SQLite
```

A run outlives its branch machines. Restore advances the branch generation after verification. Selection pins one tested artifact. The [ledger](server/schema.sql) reserves a unit before delivery. The cooperating [receiver](server/receiver.py) checks the current grant, generation, approved digest and target revision before accepting one logical effect. Only a matching receipt settles an uncertain acceptance. A real destination would need equivalent guarantees.

**Optional native reproduction.** Read the [setup and cleanup procedure](docs/native.md) before using an authorized Linux/KVM cluster. The [0.1.25 adapter](server/native.py) waits for Point readiness and boots a disk copy with `FromPoint`. macOS is a controller only. A [separate two-worker move](docs/egress.md) yielded **295 more replies** on the independent socket. The destination-local control stalled and the original socket still depended on the source. **Keep the source online.**

**Limits.** The default loopback demo trusts a single local user. The CLI has no login. [Scoped UI roles](docs/agent.md) are synthetic. Fleet simulates worker loss. The [original native trial](docs/aws-pair.md) used a supervisor to initiate recovery. The [two-worker web trial](docs/byoc-pair.md) automates recovery for one fixed task while its controller and shared storage survive. Production tenant isolation, general high availability, unrestricted execution and real external writes are outside scope.

## Built during the hackathon

Work began December 28, 2026 during the [Virtax Holiday Hackathon](https://virtax.dev/hackathon/).
We built the controller, durable PostgreSQL ledger, Virtax adapter, emulator, Software
Factory, Hub workspace, incident and recovery workflows, review gates, CLI and trial
verifiers during the event. We also built the synthetic workloads and ran the AWS
and Azure experiments. The project uses the existing Virtax platform, third-party
dependencies and credited upstream examples. Earlier research and a separate sandbox
smoke script are outside this project.
