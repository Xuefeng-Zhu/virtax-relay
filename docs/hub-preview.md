# Member previews

Relay keeps the control page, the live development app and each fixed review app on separate origins.
Share the link that **Link to this build** provides. It points to the task with a candidate ID and
contains no credentials. The recipient signs in to the Hub and opens **Review v2** or the relevant version.

## Runtime contract

Use a dedicated HTTPS domain for the preview gateway. Provision a wildcard certificate and route its
subdomains exclusively to the gateway. Keep the control plane on a separate site. Use the same settings
for both listeners. The following values are examples.

~~~python
from server.hub.api import create_app
from server.hub_preview import Settings, gateway

settings = Settings("https://hub.example.org", "preview.example.net")
control = create_app(database, preview=settings)
preview = gateway(database, settings, port_for)
~~~

The standard Hub entry also accepts RELAY_HUB_CONTROL_ORIGIN and RELAY_HUB_PREVIEW_DOMAIN.
An unset preview domain leaves guest links unavailable. The API never returns the private guest URL.
The preview listener must receive the actual HTTPS scheme and Host. Only a trusted TLS terminator may
set forwarded headers. Serve both apps with independent listeners and never mount the gateway under Hub.

The operator supplies a read-only port_for(scope) lookup. Resolve a previously registered private
loopback tunnel for the **exact** project, environment, generation, VM ID, mode, target, revision
and feature epoch. A missing registration must return None. Never allocate, wake or reassign a VM
in this callback. Keep the port exclusively bound to that VM until all forwarded requests drain.
Register only isolated guest HTTP ports. Control-plane, database, metadata, production and
administrative endpoints must remain unreachable from this registry and the guest network.

- Fixed previews require a passed QA report bound to the candidate manifest and source Point, a ready
  preview environment and its active VM record. Members collaborate in that shared writable copy.
  Later proposals use separate preview IDs. Old candidates retain their feedback and their own guest.
- Live development uses the ready task environment and its current branch. It requires developer
  or owner access. It follows ongoing work and provides no approval evidence.
- Candidate comments bind to candidate ID, version and digest. They stay on the control page.
  Comments do not approve a build, open a pull request or trigger a release.

## Browser handoff

The control page sends an authenticated JSON POST to
/api/hub/projects/{pid}/preview/{fixed|live}/{oid}/ticket. Fixed requests include the build digest.
Live requests use the task ID and an empty JSON object. Start each launch with a fresh Idempotency-Key.
The browser posts the 30-second ticket once in a form body to the returned origin at /__relay/redeem.
The independent gateway sets a 15-minute Secure, HttpOnly, SameSite=Strict host-only cookie.
Tickets and sessions are stored as digests. Membership and actor versions, the feature gate and the
target binding are checked on every request. Revocation, replacement, expiry or a missing tunnel
stops forwarding. Re-open the preview through the control page to obtain another session.

The guest receives the path, query, method and bounded body with an approved media type.
The gateway strips incoming credentials and guest cookies, redirects and response headers.
Writes require a matching Origin. Requests are limited to 1 MiB and responses to 8 MiB.
The first version supports small HTTP applications using same-origin assets and JSON, plain text
or URL-encoded form submissions. WebSockets, service workers, third-party scripts, streaming,
redirect-dependent flows, guest cookies and multipart uploads are unsupported.
An authorized request in flight can finish before a concurrent membership change commits.

## Suspending and waking a fixed review

Project owners can suspend one fixed review by sending a JSON POST to
`/api/hub/projects/{pid}/preview/fixed/{candidate_id}/suspend` with the candidate
digest and a fresh Idempotency-Key. The response contains the operation ID.
The registered Virtax worker verifies the memory and three-disk checkpoint
before releasing the VM. The Task, candidate, QA evidence and review decision
keep their own versions. Configure both `preview_suspend` and `preview_resume`
from `Virtax.workspace_drivers` before using this feature.

Opening the fixed link sends the usual authenticated ticket request. While a
review is suspending or resuming the API returns HTTP 202 with
`{"status":"waking","retry_after_ms":1000}`. It stores a pending marker against
the request fingerprint. The browser retries with the same key and digest in
one tab for up to 90 seconds. It stops on cancellation, a project or candidate
change, loss of access or a terminal response. A timeout leaves the durable
operation available for the worker to finish or reconcile.

One authorized member starts the wake. Concurrent requests observe that same
operation until a replacement VM is confirmed. The gateway then needs a
registration for the **new** binding. Each member obtains a distinct one-use
ticket. Sessions from the previous VM cannot follow the replacement. Neither
gateway traffic nor an anonymous, revoked or stale ticket request starts a VM.
An uncertain outcome needs reconciliation before issuing tickets. Starting an
archive prevents new wakes and defers sibling freezes while a transition is in
flight. The normal collector preserves the resume checkpoint until its live VM
is released.

Task merge or abandonment closes both launch paths and new feedback immediately.
Existing comments remain readable during and after the archive. A closed,
unmerged pull request on an active Task leaves the fixed review available.

## Two members waking one VM

The [private lab](hub-virtax.md#planning-on-a-private-development-base) supports
a separate [wake exercise](../scripts/hub_virtax_preview.py) under the same
four-guest limit. Run it only against that reserved, idle Northwind cluster.

```sh
python -m scripts.hub_virtax_development wake worker-1
```

On January 1, 2027, two 8573C workers exercised a Task, independent QA and a
shared review guest. The first run restored the guest but the HTTP handler
called the console's signal deadline from a background thread. The trial
stopped before the marker write and restored the inventory. Revision
`efbd6f7` moved the client wait into the background and retained the console
deadline on the main thread. A fresh batch then passed the following checks.

1. The guest held orders 1105 and 1106. Suspension sealed its memory and disks
   and removed the original VM. A revoked actor triggered no wake.
2. The project owner and a viewer concurrently requested the same candidate.
   Both received HTTP 202. One restore ran on worker-0. The trial discarded
   its response after allocation. A replacement worker reconciled exactly one
   new VM and verified the retained state. Dispatch to binding took 5.523 s.
3. The two requests received separate tickets for the same new origin. The
   owner updated order 1105's marker through a loopback test handler. The
   viewer's read checked the file, PostgreSQL and Redis in the actual guest.
   After revocation the viewer's next request returned 404. The Task and Base
   stayed unchanged. These checks finished 10.500 s after dispatch.
4. The complete trial returned to three stopped machines, two incident Points,
   14 disks, one private network and zero public ports in 144.429 s.

The local evidence is in `output/hub-wake-IFZGCGfW/`. The Azure gateway ran
in process with a fixed test handler on loopback. TLS, the browser handoff,
v2 and v3 independence, and retries in one tab have separate local coverage.
The timing is a single observation. It excludes public DNS, a public certificate,
browser startup and a full application tunnel.

## Local verification

~~~sh
.venv-sqlite/bin/python -m pytest tests/test_hub_preview*.py tests/test_hub_workspace_points.py
npm --prefix web run build
.venv-sqlite/bin/python -m scripts.hub_ui_integration
.venv-sqlite/bin/python -m scripts.hub_ui_q04
~~~

The tests use disposable PostgreSQL and loopback HTTP. The browser integration generates a temporary
TLS certificate for a reserved test domain, pins it in an isolated Chrome process, and maps that domain
to loopback. A second member reads the first member's order, the live copy stays independent, and
revoking membership blocks the already open tab. The test worker supplies synthetic VM, QA, routing
and delivery receipts. These checks do not establish physical VM isolation, public DNS or production TLS.

The Q04 journey starts a fresh private database and Northwind project at each
width. It uses taps at 320 and 390 CSS pixels. At 1440 pixels the reviewer uses
only the keyboard from sign-in through incident closure, including the separate
preview window. Tab and Shift+Tab must reach each target with visible focus
before Enter can activate it.
An additional disposable Chrome profile sets the browser's own page zoom
to 200%. The 1440 × 940 window then measures 720 × 470 CSS pixels. It checks
the confirmation title, description and focused buttons in the viewport.
Keyboard scrolling must leave the actions
reachable and preserve focus.
It follows a Task through
review and checks a fixed preview in a separate browser window. A synthetic P1
then links recovery, business compensation, repair, release and closure. The
browser checks the order of 13 project actions. The private PostgreSQL ledger
must contain two candidate approvals, separate compensation and deployment
decisions and the matching deployed revision. The printed directory contains
`run.json` and one folder per width. Each folder holds 29 browser states,
two preview screenshots and `browser.json`. The worker simulates VM, Agent,
GitHub and external provider results.

The browser records named controls from Chrome's accessibility tree at every
state. All 12 confirmations in each profile must expose one modal alert dialog
with the correct action, project, record and supporting facts. The checks
include the candidate build and QA results, the 16 affected records and the
production revision and image digest. Only Cancel and Confirm may be active
in the tree. Cancel must receive initial focus. On both desktop runs, the
test checks that forward and reverse tabbing stay inside the dialog and
Escape returns focus to the trigger without a write. It then reopens the
dialog to submit. The `dialogs`, `keyboard` and `cancellations` fields in
`browser.json` record these results. Speech output and screen reader
navigation commands still need a separate assistive technology check.
