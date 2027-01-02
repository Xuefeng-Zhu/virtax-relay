# I01–I05 · Incident policy and controlled investigation

[The reducers](../server/hub_incidents.py) accept JSON-compatible, server-verified observations.
They return data for the control plane to persist and authorize. They never allocate a VM, issue a
production write, notify a person or contact an external provider. Use integer Unix seconds for
incident and scheduling timestamps. Fields ending in `_ms` use milliseconds.

## Capture and preserve

The default for a monitored production environment is **incident only**. The
investigation gate, a healthy writer and a worker are prerequisites. A detected
incident requests a Point. The Point records the state when the capture occurred.
An overwritten value or an expired queue item can disappear before detection.
Use [routine diagnostics](hub.md#routine-diagnostics) to investigate the lead-up.

If a claim is rejected before dispatch, Relay releases the unsent request
and keeps its operation ID for the next attempt. Reopening investigation
allows one fresh request under current authorization. An active lease,
an unknown result or a confirmed capture cannot take this path. Reconcile
ambiguous work with the provider before any retry.

The separate `rolling_snapshots` project gate opts into scheduled whole-VM
captures. It starts disabled for both new installations and upgrades. Existing
investigation grants, historical Points and pins are preserved. Disabling and
re-enabling this gate fences queued work from its previous epoch. A scheduled
cut already sent to the platform must still be reconciled. Alert captures
continue to use their independent admission checks. The schedule has no
coverage denominator while disabled. Development Base, Task, QA and Preview
Points do not depend on this setting.

For an opted-in project, `rolling(points, now, since=start, incidents=episodes, overloaded=False)` operates on one environment.
Each Point records `id`, `at`, `kind` (scheduled, incident or manual), `ready`, `verified`, an optional
scheduled `slot`, `incident_id`, `pending`, `references` and `retired`. Only set verified after checking
the authoritative capture receipt. Keep the timing record after retiring the underlying resource.

- Use the returned `capture` to reserve at most one attempt per writer while holding the environment
  lock. Pass the active `writer_generation` and each Point's `generation`. A pending capture defers
  later ones on that writer. An unknown generation also blocks. A held request from a fenced
  predecessor remains visible for operator review and cannot be replayed. A different incident
  on the successor can still capture. The sample overload policy attempts once a minute.
  An incident request takes precedence.
- `planned`, `covered` and `gaps` count completed 10-second slots within the last 24 hours. An
  additional or late capture cannot repair a missed scheduled slot. Overload does not shrink the
  denominator. The window advances at slot boundaries. Removing the media leaves the capture
  receipt available for the full window. If a project opts out and back in during the same
  slot, an earlier grant's capture still reserves that slot but cannot count towards the new
  grant's coverage or end a latency hold.
- `keep` retains one Point per 10-second, minute or 15-minute bucket for ages below 5 minutes,
  1 hour and 24 hours respectively. References and open incident pins override expiry. The closest
  available pre-incident Point and each matching extra capture remain pinned until release.
  Revalidate ownership and references under lock before acting on `release`.

An earlier report can arrive after an investigation has queued. The controller checks the
current incident start and original writer when selecting a pre-incident Point, before
dispatch, and when reading diagnostics for a repair. An invalidated queued reservation
returns to scheduling. A completed investigation keeps its receipt for review, but a
superseded pre-incident Point can no longer authorize diagnostics or a new automatic repair.
An additional capture can still record what survived a change of writer.

## Expiry and storage checks

The monitor locks eligible Points in order, skips busy rows and reads active references
again before assigning an expiry. Collection and the Virtax remover use the same
[reference list](../server/hub/migrations/023_point_references.sql). A live environment,
archive, Base, task, candidate, resumed preview or independent pin can block collection.
Expiry alone never confirms deletion. A configured storage worker must reconcile the
Point and all three disks. A failed removal stops that pass. The next pass tries other
waiting Points before revisiting the failed request with its original key.

Run `./demo --test tests/test_hub_point_window.py` to exercise the PostgreSQL path.
The full-day case expands one synthetic receipt into 8,640 scheduled slots. At the
aligned boundary plus one second, 178 Points cover the three age tiers and one older
Point stays pinned to an incident. The other 8,461 receive distinct removal requests.
The ledger still reports all 8,640 completed slots, then one real gap in the simulated
schedule as the window advances. This uses a controlled clock and no external storage.
The hardware coverage and latency checks remain separate.

## Release an incident's snapshot holds

Closing an incident keeps the evidence pinned. A queued incident capture that has
not started is denied if its incident has already closed. Resolve any outstanding
capture or investigation work before releasing the holds.

Use the [offline operator](hub.md) with the project owner's identity. Stop the
bundled local controller first if it owns the embedded database. In the project
directory, with the Relay Python environment active, review the incident ID,
status, version and exact list of Point IDs and roles.

```sh
python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  incident-pins --incident "$INCIDENT"
```

Only for a resolved, closed incident whose evidence may be released, set
`REVIEWED_SHA256` to the digest of the reviewed list and run the following command.

```sh
python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  release-incident-pins --incident "$INCIDENT" --sha256 "$REVIEWED_SHA256"
```

A change to the reviewed incident or pin set invalidates the request. Retrying
the same approved command returns the recorded result. The audit log retains
the reviewed inventory. Only that incident's `before` and `additional` holds are
lifted. The normal expiry and collection passes still check all other references.
Neither command contacts a storage provider or removes a disk.

## Detection, escalation and placement

`ingest(previous, signal, policy=...)` accepts an event ID, project, environment, service and deployment
IDs, `at`, `kind`, and optional grouping `rule`. Pass `None` for a new active episode. Group using
the returned key. Raw probes can compare pressure to a threshold, check process status, classify
HTTP 5xx or compare a due order against a separately observed receipt even when HTTP returned 200.
A business probe needs a configured expected event, object ID, deadline and observed outcome.
An SDK is optional. Direct events include `resource`, `process_exit`, `host_down`, `5xx`, `missing_order`
and `sdk`.

Send the observed integer `generation` with each signal. An omitted generation identifies
only the first writer. An exact retry returns the original incident even after a takeover.
A fresh signal must match the active writer. A new failure under the same rule on another
generation opens a separate incident. An outstanding recovery request for the previous
generation cannot operate on its replacement.

Multiple alerts for one object count it once. Only verified
`duration` and `affected` observations extend continuous impact and measured scope. Send the elapsed
outage duration from a fresh probe. Alert age alone cannot establish continuous failure. The example
thresholds for P1 are 3 affected objects or 120 seconds and for P0 are 25 objects or 600 seconds.
They are configurable through `p1_objects`, `p1_seconds`, `p0_objects` and `p0_seconds`.

`schedule(incident, nodes, now=t, manual=False, recovery="pending", timeout=120)` returns notification,
recovery and placement intents. Persist each key exactly once in the outbox with the incident update.
Pass the admitted keys back in `issued`, and preserve manual requests while queued.

| Severity | Behavior |
| --- | --- |
| P0 | Page immediately. Request recovery and investigation in parallel. |
| P1 | Notify and request recovery. Page on failure, human intervention or elapsed recovery deadline. |
| P2 and P3 | Preserve evidence. Queue investigation only after a manual request or escalation. |

Only fresh, healthy, isolated development nodes outside production are eligible. Require a valid
host, a reservation expiry and a free slot. If needed request hibernation of an interruptible task
at a safe step. Wait for actual capacity afterward. A ready placement intent still requires a
protected Point, isolation evidence and a fresh lease at dispatch.

When both generations have Points for an incident on the same revision, prefer the original
writer's evidence. Within a generation, prefer an additional capture, then the latest matching
pre-incident Point. A supplemental capture on the successor can serve as a fallback. It cannot
establish the pre-failure state even when both timestamps fall in the same second.

## Notification delivery

Configure one [Webhook](../server/hub/notification.py) per project in the trusted worker. Supply
an HTTPS endpoint with a fixed path and a bearer token from the operator's credential store.
Register the same instance for `page` and `notify`. The receiver must persistently deduplicate
the `Idempotency-Key`, which is the delivery ID. The JSON body contains only `delivery_id`,
`incident_id`, `action` and `severity`. Confirm delivery by echoing these values with
`delivered` set to true. A queued response leaves the operation pending reconciliation.

When a response is lost, the reconciler sends GET to the endpoint with `/{delivery_id}` appended.
It never repeats the POST. A missing or pending receipt leaves the operation held. The local
[TLS exercise](../tests/test_hub_delivery_tls.py) uses a loopback receiver and disposable CA.
Verify the actual destination with the on-call team before enabling external notifications.

## Investigation and replay

`inspect_fork(original, restored)` compares a protected observation to trusted restoration evidence.
Supply point identity, a memory marker, disk content markers including boot, PostgreSQL and Redis,
the actual revision, unfinished jobs, per-order state maps, connection IDs, clock and TTL samples.
The copy must demonstrate external isolation, denial of production credentials, read-only protection
of the source, diagnostic access and fencing of inherited connections. Required observations that
are missing or inconsistent prevent diagnostic use. Changes to the clock, TTLs, capture gaps and
detachment from production synchronous replication remain visible. Differences between PostgreSQL
and Redis are preserved. The reducer never repairs the input records.

`diagnose` accepts only summary, queue or one numeric order ID. `record` retains operation, numeric
order ID, format, response status and an allowed outcome. Requests with unknown semantic fields
are denied. `local_call` blocks inherited connections, requires a verified copy and handles only new
calls, retries and Cron. Only a unique allowlisted match may replay. An explicit mock before a call
can return a local failure. A request already waiting on its provider cannot infer success.

### Using the tools from a trusted repair policy

The owner controller accepts an incident ID and the evidence digest delivered to
`repair_policy(project_id, case)`. Keep this binding on the operator side. Give a model
only the allowed tool inputs and sanitized results. Do not give it Python execution,
the controller, its database connection or guest access.

```python
read = controller.investigation(case["id"], case["evidence_digest"])
summary = read("summary")
backlog = read("queue")
states = read("order", order_id=1105)
decision = read(
    "replay",
    request={"operation": "ship", "order_id": 1105, "format": 2},
    origin="retry",
    phase="waiting",
)
```

Each call checks owner and gate versions, incident state, the protected unexpired
Point, the current VM generation and placement, and the completed investigation
receipt. Automatic repair checks that evidence again before creating the linked Task.
A controller shutdown or a revoked grant invalidates the callable.

The operator's trusted Point observation may include a `recordings` list of request
and response pairs. Capture only approved fields at the source. The investigation
receipt projects those pairs through `record`, excludes metadata from the digest,
rejects unknown orders and keeps duplicate matches ambiguous. A missing list means
no recorded match. The adapter supplies the observed phase and origin. An inherited
connection is always blocked. Mocking is opt-in and returns a local 503 only for an
unmatched request before dispatch. No tool can send an external request.

The [joint drill](hub-repair.md#joint-local-drill) submits 24 diagnostic calls for
two captured orders using three supplied phases and four origins. It compares the
simulated carrier log before and after the calls. These labels exercise controller
decisions on one controlled copy. The [Azure isolation trial](hub-virtax.md#request-isolation-across-workers)
captured and restored three separate VM states during real request transitions.
It exercised private TCP delivery. The carrier recordings and tool decisions were verified separately.

Run `.venv-sqlite/bin/python -m pytest -q tests/test_hub_incidents.py`. The tests cover synthetic
observations and trap outbound socket operations. A complete production trial still needs
independent receiver audits, a joined replay workflow and verified native capture cadence.
