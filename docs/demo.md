# Relay demo · 2 minutes 55 seconds

The private 1080p30 draft has English text and [subtitles](demo.en.srt). Its 17 scenes use recorded interfaces and measured traces. The silent local preview was rendered from Remotion through Chromium's PDF backend, with static frames held between changes. No live service or cloud account is needed to review it.

| Time | What to inspect | Reproduction |
| --- | --- | --- |
| 0–15 s | An AWS guest wakes and a second VM restores the coding agent. Both answer new challenges using the original pipe bytes. A fresh boot retains the file and session but loses those bytes. The restored agent passes 9/9. | [Agent controls](agent-point.md) · `python3 scripts/verify_agent_point.py` |
| 15–27 s | A separate recorded replay compares 6,000 and 1,000 cents for the same full day. An operator selects the file. | [Replay](agent.md) · `./demo --agent --serve` |
| 27–51 s | Local Python restart and native single-worker restore. Revocation and receipts survive rewind. | [AWS trial](aws-trial.md) · `python3 scripts/verify_native.py` |
| 51–81 s | Five local jobs. A cancelled invoice still holds one unit. Follow parking job `33dd99fd` through the inbox, comparison, simulated loss, retest and lookup. Synthetic CI accepted one record bound to the file digest. | [Browser run](../results/ui/film-operator.json) · [Operator flow](ui.md) |
| 81–91 s | Compare the saved pipe challenges. Expand the local controller crash trial for the raw log and verifier. | [Archive](ui/evidence.png) · [Verification](../README.md#reproduce-the-evidence) |
| 91–106 s | Separate controller interruption after SQLite commit. Relay recovers the original receipt even after revocation. | [Two-store proof](ci.md) · `./demo --proof` |
| 106–136 s | A local Python worker retains the invoice lines while the synthetic PO changes. The $25 quantity discrepancy becomes a $6 price discrepancy. The UI withholds the stale action. A separate API trial verifies denial. Fresh approval and lookup yield a single receipt. | [Synthetic record](invoice-proof.md) · `python3 scripts/verify_invoice.py` |
| 136–146 s | Controller interruption during native creation reconciles one allocation. | [Trace](aws-pair.md) · `python3 scripts/verify_pair.py` |
| 146–162 s | The destination-local TCP endpoint stalls. The independent socket confirms 295 more replies across the same move. Keep the source online. | [Controlled move](egress.md) · `python3 scripts/verify_egress.py` |
| 162–170 s | A separate abrupt worker stop loses one edit after the last ready Point. An experiment supervisor runs the replacement. | [Recovery limits](aws-pair.md) |
| 170–175 s | Reproduce the local queue, then check the saved AWS evidence. | [Run instructions](../README.md) |

The native guest process is Relay's bounded Python agent. OpenCode brokered model requests on the Mac. The coding queue, automatic recovery and synthetic CI experiments use the emulator. Invoice pause is a live local process waiting for a command. The AWS interruption trial does not establish native automatic failover or safe drain.

For a live follow-up run `./demo --races`. The [four other cases](ci.md#race-a-repository-writer-and-a-delayed-publication) show why an empty lookup can precede a late acceptance. The [165-second](demo-165.md), [135-second](demo-135.md) and [105-second](demo-105.md) cuts retain their own subtitles.

The [invoice capture](../results/ui/film-invoice.json) is a separate local run, `46bfaeb5`. [Checksums](../results/ui/film-sha256.txt) identify the private MP4, 38-cue subtitle track, contact sheet and editable source package. The media files are delivered separately.
