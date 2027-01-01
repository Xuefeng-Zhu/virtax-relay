# I01–I05 · Incident policy and controlled investigation

[The reducers](../server/hub_incidents.py) accept JSON-compatible, server-verified observations.
They return data for the control plane to persist and authorize. They never allocate a VM, issue a
production write, notify a person or contact an external provider. Use integer Unix seconds for
incident and scheduling timestamps. Fields ending in `_ms` use milliseconds.

## Capture and preserve

`rolling(points, now, since=start, incidents=episodes, overloaded=False)` operates on one environment.
Each Point records `id`, `at`, `kind` (scheduled, incident or manual), `ready`, `verified`, an optional
scheduled `slot`, `incident_id`, `pending`, `references` and `retired`. Only set verified after checking
the authoritative capture receipt. Keep the timing record after retiring the underlying resource.

- Use the returned `capture` to reserve at most one attempt while holding the environment lock. A
  pending capture defers later ones. The sample overload policy attempts once a minute instead of
  every ten seconds. An incident request takes precedence.
- `planned`, `covered` and `gaps` count completed 10-second slots within the last 24 hours. An
  additional or late capture cannot repair a missed scheduled slot. Overload does not shrink the
  denominator.
- `keep` retains one Point per 10-second, minute or 15-minute bucket for ages below 5 minutes,
  1 hour and 24 hours respectively. References and open incident pins override expiry. The closest
  available pre-incident Point and each matching extra capture remain pinned until release.
  Revalidate ownership and references under lock before acting on `release`.

## Detection, escalation and placement

`ingest(previous, signal, policy=...)` accepts an event ID, project, environment, service and deployment
IDs, `at`, `kind`, and optional grouping `rule`. Pass `None` for a new active episode. Group using
the returned key. Raw probes can compare pressure to a threshold, check process status, classify
HTTP 5xx or compare a due order against a separately observed receipt even when HTTP returned 200.
A business probe needs a configured expected event, object ID, deadline and observed outcome.
An SDK is optional. Direct events include `resource`, `process_exit`, `host_down`, `5xx`, `missing_order`
and `sdk`.

Repeated event IDs are ignored. Multiple alerts for one object count it once. Only verified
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

Run `.venv-sqlite/bin/python -m pytest -q tests/test_hub_incidents.py`. The tests cover synthetic
observations and trap outbound socket operations. Physical isolation, inherited live sockets,
external receiver audits and native capture cadence require the separate production-like lab.
