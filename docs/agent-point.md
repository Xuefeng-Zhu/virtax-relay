# Restoring a live coding agent from a Virtax Point

On December 29, 2026 UTC, a Python coding agent ran inside a Virtax guest on **one EC2 worker**. It wrote a parking fee function, waited at a test boundary, then continued from a Point in a second VM. The restored branch added a daily cap and passed all **9 groups**, including every minute from 0 to 1,440. A separate cold boot from the same frozen disk recovered the same session and file, but lost the original process state.

[Mac journal](../results/agent-point/trial.json) · [Linux host journal](../results/agent-point/host.jsonl) · [Actual diff](../results/agent-point/fee.diff) · [Verified fee.py](../results/agent-point/fee.py) · [Environment](../results/agent-point/host.txt) · [Cleanup and cost](../results/agent-point/ec2.json)

## Verify offline

Run these commands in the project directory with Python 3.11 or newer. They use the standard library and require no account.

```sh
python3 -I -S scripts/verify_agent_point.py
shasum -a 256 -c results/agent-point/sources.txt
```

The [verifier](../scripts/verify_agent_point.py) matches 37 host events against the controller journal, checks the Point and both disk copies, reconstructs the session hashes and tool prompts, verifies the three fresh challenges and rechecks the exported bytes. It also checks the recorded time window, rates and teardown. The launch manifest lists the local files used for this trial. These are consistency checks over unsigned logs from a trusted lab. They cannot authenticate provider billing or attest to the host.

## The test that distinguishes a continuation from a restart

The [guest program](../scripts/resident_guest.py) owns the synthetic workspace, runs the test loop and edits a single function through a restricted arithmetic grammar. Its memory holds a random process identity. It also writes 32 random bytes into an anonymous pipe and closes the write end. The external controller records their digest before capture. At the boundary the session and status files contain no copy of those bytes. They are disposable markers with no authority.

The original rule charges 125 cents per started half hour beyond 15 free minutes. At sequence 3 the guest had applied the first proposal and paused. The first request had resolved and no model request was in flight. The host synchronized the workspace and captured a Point. Capture first returned `ready=false`. The adapter waited for `ready=true` before using the frozen disk.

| Path | Session SHA-256 | fee.py SHA-256 | Guest PID | Incarnation | Pipe SHA-256 |
| --- | --- | --- | ---: | --- | --- |
| Before capture | f6914cc8 | c725734a | 1 | 300f1b38 | fcfacb46 |
| Hibernate then wake | f6914cc8 | c725734a | 1 | 300f1b38 | fcfacb46 |
| New VM from Point | f6914cc8 | c725734a | 1 | 300f1b38 | fcfacb46 |
| New OCI boot from disk copy | f6914cc8 | c725734a | 1 | 1296cdb1 | 90820b3e |

The table uses eight-character prefixes. The verifier compares full values. Each path received a different challenge **after** reaching the boundary. A response had to include the new challenge, a fresh sequence 4 event and bytes matching that path's recorded commitment. The controller saw the original bytes on wake and on the Point copy. The fresh interpreter loaded the same session at sequence 3 and produced a different pipe result. All three PIDs were identical.

Only the Point branch received the follow-up request. At sequence 5 the agent found the missing daily cap. A second DeepSeek call supplied a new expression. At sequence 7 the guest read the changed file back and passed all tests. The Mac independently checked the source, diff, test results and final artifact hash. The selected artifact is a single file. Other guest state stays separate.

**Execution boundary.** OpenCode ran on the Mac as a broker for two guarded calls to Sybil DeepSeek V4.1 Flash 1214. Each invocation checked the [free window](https://sybil.com/pricing) and the exact model's unbilled flag. The guest had no attached network interface or external credentials. The host held only the disposable cluster's control proof. This demonstrates continuity of the bounded Python agent. Neither an OpenCode process nor an outstanding provider request was snapshotted. The cold control reopened the agent's own session format.

## Single-run observations

| Interval | Elapsed |
| --- | ---: |
| Initial disk allocation intent → first guest report | 7,353.724 ms |
| Host capture request → Point reported ready | 417.310 ms |
| Wake intent → first report / new proof | 273.425 / 541.926 ms |
| Copy intent for FromPoint → first report / new proof | 277.659 / 530.778 ms |
| Copy intent for fresh FromOci → first report / new proof | 1,565.266 / 1,808.882 ms |
| Initial and follow-up model requests → results | 36,690.682 / 97,947.133 ms |
| Initial disk allocation intent → completed artifact | 146,835.183 ms |

The Mac measured all intervals except the host capture interval. The first report can be a saved file, so the fresh challenge is essential. The copy-to-proof intervals start from the same frozen workspace on different writable disks. The initial launch includes image preparation. Total elapsed time includes all three paths and two model calls. This was a single ordered experiment without randomized cache state or a second end-to-end cold completion. It cannot establish a general speedup, token savings, or reduced billing. The broker provided no token counts.

The worker was a c7i.xlarge with 4 vCPUs, 8 GiB configured RAM and an encrypted 80 GiB gp3 volume. During the second call the host reported 1,852 MiB used and 5,921 MiB available. This sample includes the host and is not a peak or per-VM measurement.

The one-server installation used a 40 GiB **local** file pool. The SDK exposed readiness, with no separate local-usable timestamp. The original adapter field `request_to_verified_shared_ready_ms` is preserved in the raw log. Here it measures only the observed ready bit. No shared storage, move, worker failure, source drain or zero-interruption guarantee was tested with this agent. The [two-worker experiment](aws-pair.md) used a different workload and a supervisor. The automatic worker-loss path in the console remains emulator-only.

## Reproduction and cleanup

For a new authorized run follow the [native steps](resident.md#native-procedure). The trial used Virtax and SDK 0.1.25, the official [single-server installer](https://docs.virtax.dev/setup/install/one-server), Ubuntu 26.04.1 on kernel 7.0.0-1021-aws, KVM API 12 and a public SSH endpoint pinned to the ED25519 public key from EC2 console output. The ingress rule allowed TCP 22 from one operator IPv4 address. The guest image was `docker.io/library/python:3.12-slim`. Its resolved digest was not recorded.

The [resource record](../results/agent-point/ec2.json) shows empty Virtax inventories before and after the experiment. The host journal records all three machine releases, associated disks and Point removal. The operator removed the temporary host proof, triggered termination, then verified zero remaining trial volumes and interfaces by tag and ID, no security group and no EC2 key pair. The local watchdog was set for 22 minutes and instance shutdown for 24 minutes with terminate-on-shutdown. Explicit teardown ran first. The isolated CLI cache, installer secrets and ephemeral SSH key were removed.

Launch to final inventory verification took **332.781 seconds**. At the recorded rates, the estimate is **$0.017784 before credits** for compute, one public IPv4 and 80 GiB gp3, counting through verification. The authorized cap was $0.25. Applicable enabled AWS credits were checked before and after. Actual billing, credit allocation, tax and incidental transfer were unavailable. No settled charge is asserted.
