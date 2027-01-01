# Relay demo · 2 minutes 15 seconds

The private 1080p30 draft has English text and [subtitles](demo-135.en.srt). Its 13 scenes use recorded interfaces and measured traces. The silent local preview was rendered from Remotion through Chromium's PDF backend, with static frames held between changes. No live service or cloud account is needed to review it.

| Time | What to inspect | Reproduction |
| --- | --- | --- |
| 0–15 s | An AWS guest wakes and a second VM restores the coding agent. Both answer new challenges using the original pipe bytes. A fresh boot retains the file and session but loses those bytes. The restored agent passes 9/9. | [Agent controls](agent-point.md) · `python3 scripts/verify_agent_point.py` |
| 15–27 s | A separate recorded replay compares 6,000 and 1,000 cents for the same full day. An operator selects the file. | [Replay](agent.md) · `./demo --agent --serve` |
| 27–51 s | Local Python restart and native single-worker restore. Revocation and receipts survive rewind. | [AWS trial](aws-trial.md) · `python3 scripts/verify_native.py` |
| 51–81 s | Pause one parser job and inspect two independent fee jobs. Compare the diff, simulate loss on B and retest its missing edit. See a single acceptance by the synthetic HTTP receiver after a lost response. | [Operator flow](fleet.md) · `./demo --fleet` |
| 81–96 s | Separate controller interruption after SQLite commit. Relay recovers the original receipt even after revocation. | [Two-store proof](ci.md) · `./demo --proof` |
| 96–106 s | Controller interruption during native creation reconciles one allocation. | [Trace](aws-pair.md) · `python3 scripts/verify_pair.py` |
| 106–122 s | The destination-local TCP endpoint stalls. The independent socket confirms 295 more replies across the same move. Keep the source online. | [Controlled move](egress.md) · `python3 scripts/verify_egress.py` |
| 122–130 s | A separate abrupt worker stop loses one edit after the last ready Point. An experiment supervisor runs the replacement. | [Recovery limits](aws-pair.md) |
| 130–135 s | Reproduce the local queue, then check the saved AWS evidence. | [Run instructions](../README.md) |

The native guest process is Relay's bounded Python agent. OpenCode brokered model requests on the Mac. The queue, automatic recovery and synthetic CI experiments use the emulator. The AWS interruption trial does not establish native automatic failover or safe drain.

For a live follow-up run `./demo --races`. The [four other cases](ci.md#race-a-repository-writer-and-a-delayed-publication) show why an empty lookup can precede a late acceptance. The [previous 105-second cut](demo-105.md) and its subtitles are preserved separately.
