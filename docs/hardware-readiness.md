# Pre-hardware review

**Local verdict.** Relay can exercise the synthetic trial with the emulator and the pinned Virtax 0.1.25 SDK test control. A subsequent [native AWS trial](aws-trial.md) passed 30 checks on one EC2 worker. A [second trial](aws-pair.md) measured live migration and recovery on two EC2 workers. The [local probe](../results/preflight.txt) exits 2 on this Mac.

## Review scope

OpenCode with Sybil DeepSeek reviewed the controller and database, mock effects, SDK adapter, resident, launch scripts, React console, experiments, tests and documentation in separate passes. Findings were checked against the implementation, the installed SDK and local failure tests. The recorded checks below come from executable tests. Model output provides no evidence of VM behavior.

| Failure | Expected behavior | Local verification |
| --- | --- | --- |
| Edit, move or delete may have taken effect | Disable reports before dispatch. Require the requested destination and original machine for a move. Block use of a Point whose removal is uncertain. | [Controller cases](../tests/test_controller.py) |
| Controller loses contact during creation | Persist disk and machine identities, distinguish an unsent first create from an uncertain one, and preserve the cleanup handle if guest verification fails. | [SDK cases](../tests/test_native.py) |
| SDK transport hangs | Stop waiting on the client process and observe the existing intent. Never derive permission for another create from a timeout. | [Runner](../server/runner.py) and [subprocess tests](../tests/test_native.py) |
| Pre-capture read interrupted | Repeat the read until verified. Recovery after the dispatch decision only observes the capture. | [Reconciliation cases](../tests/test_controller.py) |
| Resident sees a partial or unreadable file | Publish complete files by rename, report a controlled error, preserve the last valid memory state. | [Workload cases](../tests/test_workload.py) |
| PostgreSQL startup fails or the shell specifies another port | Verify the private socket, data directory and listener. Stop a new server if verification fails. | [Launcher cases](../tests/test_launcher.py) |
| POST reply is lost, policy changes during a fork, or refresh responses arrive out of order | Reuse a key only for explicit retry, keep both operations tracked, refresh the open detail view and ignore stale snapshots. | [Injected browser faults](../results/browser-recovery.json) |
| Trial client or controller exits early | Save request identity before dispatch, retain partial observations and read the interruption state from PostgreSQL after process exit. | [Evidence cases](../tests/test_trial.py), [failure cases](../tests/test_reports.py) and [real controller interruption](../results/interruption.json) |

The [test log](../results/tests.txt), [browser walkthrough](../results/browser.json) and [HTTP trial](../results/local.json) are reproducible from the [README](../README.md). The official TypeScript test control scripts the guest replies. It also retains a worker name on stop. Cleanup checks that the observed and requested stopped phases agree and refuses a pending move, arrival or start. Sleeping machines must have no worker.

## Requirements for further hardware tests

1. Confirm permission, the cost ceiling and absence of paid fallback for a dedicated test host. Verify host identity and run the [read-only preflight](../scripts/preflight.sh) there. Verify headers and actual module support, guest memory headroom, pool capacity and a clean dedicated ledger.
2. Follow the [native procedure](native.md). Record the resolved image digest, architecture, cache state, worker IDs and repeated cold and restored observations with failures. Reconcile any ambiguous allocation against inventory before cleanup.
3. Treat the [five process restarts](../results/restart.json) as a disk-only control. Neither that experiment nor simulated snapshots establish native RAM continuity, recovery speed or host failure tolerance.
4. Leave live move and safe drain as separate questions. A two-worker trial requires approved infrastructure, a shared pool and a separate networked fixture for independent traffic observations.
