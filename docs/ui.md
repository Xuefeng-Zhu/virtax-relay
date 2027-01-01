# Operator UI changes

The old queue shared a screen with one selected job. It hid some jobs behind horizontal scrolling on phones and made a cancelled job with a pending receipt easy to miss. Fleet now leads with the decisions across the workspace. In this example, five jobs need four decisions. The cancelled job still holds a unit.

| Before · 3 local jobs | After · 5 local jobs |
| --- | --- |
| ![Job sidebar at 1440](ui/before-1440.png) | ![Fleet at 1440 with one hold, two approvals and one comparison](ui/overview.png) |
| [390 px](ui/before-390.png) · [320 px](ui/before-320.png) · [Empty](ui/before-empty.png) | [390 px](ui/overview-390.png) · [320 px](ui/overview-320.png) · [Empty](ui/empty.png) · [Empty at 320](ui/empty-320.png) |

The captures show separate disposable workspaces. The previous ZIP has SHA-256 `355510c662e58505ad7ab6a8945edd45dd3b6cff4e1e2dcfa04d417f7c90b12a`.

## Inspect a run

1. **Fleet** shows available dispatch capacity, deadlines and next steps. Search by name, run ID or receipt ID. Filters overlap because a closed run can still need review. Browser Back retains the current tab's search and filter. [Loading](ui/loading.png) · [Failed read and retry](ui/error.png) · [Settled runs](ui/receipts.png)
2. **Approvals** groups held outcomes, blockers, approvals and candidate decisions. Open the run to inspect the actual base, policy, generation and result. Opening a row sends no command. Compare the [coding diff](fleet.png) or [changed PO](invoice-review.png) before approval. Submission is a separate step. [Inbox](ui/approvals.png) · [390 px](ui/approvals-390.png) · [320 px](ui/approvals-320.png)
3. **Run detail** focuses one job. Choose a lane for its tests. Focus a node and use Left, Right, Home or End, then Enter. Previous and Next step through operations. Escape returns focus. Compare [CP 03 before loss](ui/point.png) with [the same Point after recovery](ui/restored.png). The requested and ready observations precede a linked generation 2 restore. Here recovery is simulated. [Graph](ui/run.png) · [Phone](fleet-mobile.png) · [Point at 320](ui/restored-320.png)
4. **Receipts** opens the original binding even after cleanup. An unresolved delivery permits lookup without another send or refund. A matching receipt can settle the budget while a separate cleanup failure still needs attention. [Held outcome](ui/held-390.png) · [PO approval](invoice-mobile.png) · [PO receipt](ui/receipt-390.png) · [CI receipt](fleet-receipt.png)
5. **Evidence** separates four saved AWS trials and four local trials. Expand a row for raw data, verifier and limitations. Only wake and Point restore retained the pipe bytes in the coding trial. Each timing is a single observation. The original outbound socket still used the source after the move, so `safe_to_drain=false`. [Desktop](ui/evidence.png) · [Phone](ui/evidence-320.png) · [TCP control](ui/egress-390.png) · [Local record](ui/archive.png)

The browser polls the job list and fetches detail for the selected job or jobs in review. The demo admits up to eight active jobs per tenant. A displayed revision can change before a click. The server and receiver recheck it. Live worker telemetry is unavailable here. The archive is a fixed set of files bundled at build time. The nine [offline checks](../README.md#reproduce-the-evidence) include a separate resident-process verifier. They check consistency of unsigned records.

## Local acceptance

Start `./demo --fleet --port 8744` in a fresh extraction. With Chrome installed, run `node scripts/browser-operator.cjs` in another terminal from that directory. The script refuses a populated queue. Set `RELAY_CAPTURE_DIR` to a new directory for screenshots. It ends all five jobs and leaves the synthetic ledger inspectable. Stop the launcher with Ctrl+C.

| Local Chrome via project Playwright | Passed | Observed |
| --- | ---: | --- |
| [Operator](../results/ui/operator.json) | 21 | First load, deliberate malformed response, retry, keyboard navigation, history, exact archive downloads, one missed pause acknowledgement, two receipts and one hold. A simulated workspace change locked the tab. |
| [Fleet](../results/ui/fleet.json) | 24 | Pause, comparison, recovery, policy, file download and cleanup. |
| [Invoice](../results/ui/invoice.json) | 18 | Stale R1, review R2, one receipt, separate unsupported lookup. |
| [CI](../results/ui/ci.json) | 18 | Independent writer, stale approval, receipt, blocked recovery and retained hold. |
| [Original console](../results/ui/browser.json) · [Recovery](../results/ui/browser-recovery.json) | 28 + 7 | Branch isolation, wake, restore, stale reads and injected response failures. |

116 browser checks passed. Fleet used loopback port 8744. The CI and original console harnesses used ports 8753 and 8755 to avoid existing labs. The captures checked page identity, nonempty content, overflow and error overlays. Review covered 1440, 390 and 320 CSS pixels with additional Fleet checks at 375, 660, 720, 882, 1001, 1121 and 1280. Chrome viewport testing leaves physical touch devices, Safari and screen readers unverified.

[643 backend tests](../results/ui/suite.txt) · [50 web tests](../results/ui/web.txt) · [175-second film guide](demo.md)
