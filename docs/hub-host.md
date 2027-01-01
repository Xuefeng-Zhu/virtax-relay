# Northwind private hosting

This lab runs the six [Northwind services](../examples/hub/northwind/) on one local Docker engine.
A private gateway and a synthetic carrier are separate support containers. It publishes no host
ports. The certificate authority and generated database credentials live in a private temporary
directory. The public system trust store is unchanged.

```sh
.venv-sqlite/bin/python -B -m pytest -q tests/test_hub_host.py
.venv-sqlite/bin/python -B -m scripts.hub_host --local-docker
.venv-sqlite/bin/python -B -m scripts.hub_controller_lab
```

Use a local Docker Unix socket, OpenSSL and the two C02 data image pins already present on
that engine. Building the four application images uses the same fixed C02 contexts, base and
package requirements. The script prints the unique evidence directory and removes only its
owned containers, volumes, networks and image tags at exit. Checks include TLS hostname validation
inside the private network. No public DNS name or production certificate is required for this run.

The controller exercise also uses an ephemeral PostgreSQL ledger. A worker commits order 1121
and exits before recording success. After the real lease expires, a new controller must find the
same containers, volumes, network, order and Redis status using a single inventory lookup.
It then uses [the operator CLI](hub.md#release-a-project) and HTTP approvals to launch a separate
local target and change just the API. The first gate must reject an upgrade. Check the generated
`summary.json` for `provision_recovery`, `local_releases`, the two order lists and the two sets of
service versions. The local TLS certificates use a disposable CA with certificate-signing key usage.

## Calling the manager

[HostManager](../server/hub_host.py) takes a runtime plus a serialized JSON state, a synchronous
`journal(op, event, state)` callback and a `guard(op, action)` callback. Hold an exclusive lock
for that environment across each call. Return True only for a still-authorized operation on this
project, environment and generation. Persist the journal before returning and reload it after a
failure. A HostIntent carries operation, project, environment, generation, actor and current lease.
Never serialize the lease. The [lab driver](../scripts/hub_host_docker.py) accepts only an exact
approved Northwind revision with the supplied image digests. Its temporary local operator guard
is for the isolated drill. Use the control ledger's authorization checks for a connected driver.

| Method | Behaviour and evidence |
| --- | --- |
| `ensure(op, revision)`, `inspect(op)` | Verify the B03 digest, use one inventory namespace per generation, preserve PostgreSQL and Redis data volumes, constrain CPU, memory and process counts, inspect all six container IDs and version labels. HTTP and Cron progress are checked through TLS. H01 also submits a synthetic order and verifies Worker delivery. |
| `logs(op, service)` | Bound logs to the exact environment. Read start times and gateway requests for the active Web/API version. Collect only status, target and method for requests, without payloads or credentials. |
| `deploy(op, revision)` | Permit one API change, run the fixed migration transaction once, verify the candidate's own endpoint, compare and swap the gateway route and confirm the observed target. Existing requests retain their target until drain. Lost responses are reconciled by reading the route before retry. |
| `restart(op, service)` | Journal the existing start time and recheck it before dispatch. API restarts briefly pause new backend requests and drain existing requests. An already observed restart is never repeated for that operation. |
| `publish_base(op, version, point)`, `recommended(project_id)` | Verify the running combination, development seed and immutable revision. A failed v43 candidate leaves v42 recommended. Rebuild with fresh volumes and generated credentials before reseeding order #1121. |

The driver uses versioned configuration references only. The local Development Base has kind
`local-rebuild`, which reproduces the service combination and seed. A physical Point, guest process
continuity, DNS outside the private network and trusted public TLS remain unverified. The
[Virtax lab](hub-virtax.md) is a separate acceptance path. A production snapshot cannot be
substituted for a sanitized Development Base. The script runs only on disposable nonproduction data.
