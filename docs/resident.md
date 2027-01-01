# Did the coding agent continue?

**[Native AWS result](agent-point.md)** · A Virtax guest resumed across hibernation and a Point restore. A fresh boot of another copy of the same frozen disk recovered the session and lost the pipe bytes. Run `python3 -I -S scripts/verify_agent_point.py` to check both journals.

## Earlier local control

**Measured locally on December 29, 2026 UTC.** A long-lived Python coding agent used two real OpenCode calls to Sybil DeepSeek V4.1 Flash 1214. It edited a synthetic repository and ran bounded tests. The initial code passed 2 of 9 groups, the first edit passed 7, and the revision with the daily cap passed all 9, including every integer minute from 0 through 1,440. The process continued across a local tool boundary. **This recording contains no VM capture, hibernation, wake or restore.**

[Operator journal](../results/resident/trial.json) · [Actual diff](../results/resident/fee.diff) · [Exported file](../results/resident/fee.py) · [Verifier](../scripts/verify_resident.py)

## Reproduce without accounts

```sh
python3 -I -S scripts/verify_resident.py
./demo --resident --output output/my-resident
python3 -I -S scripts/verify_resident.py output/my-resident/trial.json
```

The first command verifies the archived live calls offline. The second starts a new process with **fixture expressions**. Use a fresh output directory each time. It contains an external journal, selected code and diff. No private repository is mounted. The older [agent console](agent.md) replays a different trial with emulated branching.

## Evidence at the boundary

The [resident](../scripts/resident_guest.py) owns a disposable workspace, a test loop and a single-file edit tool. The tool parses a bounded arithmetic expression, writes `fee.py`, reads back the bytes and tests the expression through an allowlisted AST interpreter. A bad patch can trigger one correction per requirement. The controller reconstructs the expected synthetic problem locally from the previous verified expression. No arbitrary guest text is sent to a model. An independent oracle counts fee thresholds and verifies the final source, diff, digest and all nine test groups.

| Progress | Observation |
| --- | --- |
| 1 | The agent observes a failing baseline. The broker records the first request before sending it. |
| 3 | The first edit solves the uncapped task. All model responses are resolved. The agent waits for a tool message with the next challenge. |
| 4 | The live process reads 32 random bytes from a pipe. Its digest matches the commitment observed before the challenge. |
| 3 → 4, separate control | A new Python interpreter opens the copied workspace and session. It recovers the exact revision and session digest. Its new pipe and incarnation differ. |
| 5 → 7 | The original process receives the cap requirement, reports a new failing test, applies the second proposal and finishes with 9/9 verified groups. |

The witness records the child launch and actual OS PID outside the workspace. A one-use challenge, launch incarnation, progress and pipe commitment distinguish the continued execution from the cold control. The pipe bytes are disposable test data with no authority. Session files contain no copy of those bytes at the boundary. The negative control reopens this agent's own session format. OpenCode is the operator-side **model broker**. Its command-line processes exit after each call. The experiment makes no claim about preserving an OpenCode process, a live model request, or a model server conversation. The transcript is consistency evidence under a trusted operator and guest, not remote attestation.

## Free-only route

Use `./demo --resident --live-free --output output/live-1` only on an already configured operator machine. The [bridge](../scripts/sybil.py) checks an existing free-only plugin hash, provider address and [exact catalog entry](https://sybil.com/models/deepseek-ai/DeepSeek-V4.1-Flash-1214) before requests. [Published terms](https://sybil.com/pricing) end the free period January 1, 2027 at 9 a.m. Pacific. The bridge stops four minutes early. A missing guard, failed lookup, changed model, missing unbilled flag or expired window stops the attempt. No fallback provider is configured. The archived checks establish eligibility at invocation time. No token count or invoice was available.

## Native procedure

A future operator needs permission for a disposable [one-server installation](native.md) with enough resources for three concurrent guests. The [native adapter](../scripts/resident_native.py) is separate from the normal demo worker. No provisioning code runs from this command.

1. On a trusted Linux worker, place the current `server/`, `scripts/` and `requirements.txt` in `~/relay` and install the pinned requirements into `~/relay/.venv`. Prepare a private `~/relay/resident-env` shell file that exports the authorized local `VIRTAX_API`, `RELAY_ONE_SERVER_ID` and secret-manager-supplied `VIRTAX_API_KEY`. No values may be printed. The file must be readable only by the operator. Do not export model credentials there.
2. Verify the SSH host identity out of band, pin it and choose its local SSH alias. The operator runs `./demo --resident --native-ssh ALIAS --live-free --output output/native-1`. Omitting `--live-free` runs with fixture expressions. The [link](../scripts/resident_link.py) runs a bounded stdio protocol over SSH, without agent forwarding. It requires the same guest source digest on both sides. The guest has no attached NIC. The SDK sends only trial-bound tool messages via the guest mailbox.
3. The native sequence captures at the resolved tool boundary, observes Point readiness, hibernates and wakes the original VM, then checks a distinct fresh challenge against its pipe. A copied frozen boot disk plus `FromPoint` should continue the original incarnation under a new machine ID. A second disk copy booted via `FromOci` should recover only the session. The resumed Point branch must progress beyond the watermark and pass the new tests. Controller event indices remain monotonic even when two copies independently resume at the same guest sequence.
4. Copy the private host journal `~/relay/resident-<trial>.jsonl` from the pinned SSH host into the output folder as `host.jsonl`. The trial ID is in the operator's `trial.json`. For a fresh **live** run use `python3 -I -S scripts/verify_agent_point.py output/native-1` to check both logs and exported files. The optional `ec2.json` check is specific to the recorded single-worker setup.
5. Verify the new journal with `python3 -I -S scripts/verify_resident.py output/native-1/trial.json`. Check the independent host journal, resource labels and empty trial inventory. A failed or ambiguous allocation requires observation by identity before cleanup. Do not blindly repeat writes. Release only this trial's resources and separately verify infrastructure teardown.

A one-server pool does not establish worker-loss protection. Placement, local availability and shared durability are different observations. No move or source-drain test is part of this agent protocol.
