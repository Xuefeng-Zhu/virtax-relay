# Demo cut · 105 seconds

The private draft uses English on-screen captions, the actual console and measured traces. [English subtitles](demo-105.en.srt) accompany the 1080p30 preview. No cloud environment, model access or sound is required to view the draft. No submission or publication has been made.

| Time | What to inspect | Reproduction |
| --- | --- | --- |
| 0–15 s | An AWS guest woke and a second VM restored the running agent. Both proved the original pipe bytes. A disk boot recovered only the file and session. The restored path reached 9/9. | [Native agent](agent-point.md) · `python3 scripts/verify_agent_point.py` |
| 15–27 s | A separate recorded replay uses the emulator for branches. Compare 6,000 and 1,000 cents for the same full day. | [Replay](agent.md) · `./demo --agent --serve` |
| 27–51 s | Python restart versus a real single-worker Point. Revocation and receipts survive restore. | [AWS measurements](aws-trial.md) · `python3 scripts/verify_native.py` |
| 51–66 s | The private HTTP receiver commits and drops the response. After SIGKILL, the new controller imports the original receipt. | [Two-store proof](ci.md) · `./demo --proof` |
| 66–76 s | A separate controller interruption during native VM creation reconciles one allocation. | [Controller trace](aws-pair.md) · `python3 scripts/verify_pair.py` |
| 76–92 s | One TCP receiver becomes worker-local and stalls. The independent socket confirms 295 more replies. Keep the source worker online. | [Controlled move](egress.md) · `python3 scripts/verify_egress.py` |
| 92–100 s | A supervised recovery from the last shared Point lost one edit. This is a different trial from the network experiment. | [Abrupt stop](aws-pair.md) |
| 100–105 s | Local replay and offline checks. | [Run instructions](../README.md) |

The local worker-loss UI is a fault injection. The AWS stop used a test supervisor. The film does not claim native automatic failover, preservation of the Mac OpenCode broker, or safe source drain. The earlier local draft used the [local resident control](resident.md) and [its own subtitles](demo-local.en.srt). Do not capture operator proofs, browser tokens or account data in later takes.

For a live follow-up to the crash chapter, run `./demo --races` in another terminal. The [four additional cases](ci.md#race-a-repository-writer-and-a-delayed-publication) show why an empty lookup can precede a late acceptance. They are separate from the recorded 105-second cut.
