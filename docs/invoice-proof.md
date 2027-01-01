# A paused invoice review meets a changed purchase order

Relay rejected the old approval in both [recorded trials](../results/invoice/trial.json). The same local worker continued each review, preserving the invoice context while reading the new purchase order from a separate process. Each destination accepted **one exception for the revised order**. All records are synthetic. No payment, account or external supplier was involved.

| Review | Invoice | Purchase order | Exception |
| --- | ---: | ---: | --- |
| R1, before pause | $180 | $155 | $25 difference from two extra cartons |
| R2, after resume | $180 | $174 | $6 difference from six tape packs at $5 instead of $4 |

The operator approved R1, then paused the job. An independent edit at the receiver changed the carton quantity and tape price. While paused, the branch still held R1 and the live document showed R2. Resuming produced a fresh comparison and a `stale_approval` event. Reusing the exact R1 approval returned HTTP 202 for the queued request. The operation then settled as **denied**, without a receiver POST, receipt, charge or hold.

## What happened after a fresh approval

In each case, the receiver committed the R2 exception and closed the connection before replying. The budget allows one synthetic operation per job. These units are independent of the invoice amounts.

| Case | Controller lookup | SQLite exceptions | Relay receipts | Spent | Held after cleanup |
| --- | --- | ---: | ---: | ---: | ---: |
| Lost acknowledgment | HTTP 200 | 1 | 1 | 1 | 0 |
| Lookup unavailable | HTTP 501 twice, including explicit reconciliation | 1 | 0 | 0 | 1 |

The [runner](../scripts/invoice_trial.py) observes writes and effect lookups at the client while forwarding them unchanged over a Unix socket. Each delivery shows one publication POST followed by reads only. The harness audits SQLite independently, including the actual stored exception after shutdown. The controller cannot use that privileged audit to clear an unknown outcome. Cancelling the blocked job released the worker and retained the budget hold in the final PostgreSQL snapshot. Each trial then removed its temporary stores.

## Reproduce

From the repository root, verify the bundled evidence offline with Python 3.13 and the checked-out [fixture](../server/invoice.py).

```sh
python3 -I -S scripts/verify_invoice.py
```

For fresh evidence, follow the [local prerequisites](../README.md#run-locally). The first command installs dependencies and runs the focused tests. Choose an unused output path.

```sh
./demo --test tests/test_invoice_trial.py
python=.venv/bin/python
if ! "$python" -I -c 'import sqlite3' 2>/dev/null
then
  python=.venv-sqlite/bin/python
fi
"$python" -m scripts.invoice_trial --output output/invoice.json
python3 -I -S scripts/verify_invoice.py output/invoice.json
```

## Browser and commit-time checks

Start `./demo --fleet --port 8744` and run `node scripts/browser-invoice.cjs` in another terminal with local Chrome installed. This walkthrough uses the real operator UI and creates two synthetic jobs. The first job pauses, changes the PO, resumes and records the revised exception. The UI withholds the old action. The second job checks an unsupported lookup after an R1 delivery. The API proof above intentionally submits the stale binding and uses R2 for **both** delivery scenarios.

[Current Chrome run](../results/ui/invoice.json) · [175-second film capture](../results/ui/film-invoice.json) · [Earlier film capture](../results/invoice/film-browser.json) · [Desktop](invoice-review.png) · [Phone](invoice-mobile.png)

The [destination race](../tests/test_invoice.py) changes the order between a valid R1 reservation and its first receiver POST. The controller still has R1. The receiver compares the actual document under its SQLite write lock and returns HTTP 409. No exception or receipt is inserted. Relay releases the refused reservation. A separate rollback test forces receipt insertion to fail after the exception insert. The database rolls both back. From the controller's perspective the missing response and empty lookup remain ambiguous, so the reservation stays held.

## Evidence boundary

The [verifier](../scripts/verify_invoice.py) recomputes both comparisons and their approval hashes. It links the initial, paused and resumed observations by process ID, invoice context hash and three consecutive witness values. Hashing each revealed value reproduces the preceding commitment. Each step references the operation whose result matched the observed branch state.

This is a local FastAPI TestClient trial with a real Python child process, PostgreSQL and a separate SQLite receiver. The worker waits for input during pause. The proof assumes a trusted local controller. It establishes neither native Virtax hibernation nor survival after process loss. The receiver cooperates with Relay's authorization check at commit. External systems may offer different guarantees.
