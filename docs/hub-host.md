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
that engine. The host drill uses the four fixed C02 contexts. The controller drill
substitutes a [trace-enabled Web image](../examples/hub/traced-web/) built locally
on the same Python base. The W1 repositories and pins stay unchanged.
The script prints the unique evidence directory and removes only its
owned containers, volumes, networks and image tags at exit. Checks include TLS hostname validation
inside the private network. No public DNS name or production certificate is required for this run.

The controller exercise also uses an ephemeral PostgreSQL ledger. A worker commits order 1121
and exits before recording success. After the real lease expires, a new controller must find the
same containers, volumes, network, order and Redis status using a single inventory lookup.
It then uses [the operator CLI](hub.md#release-a-project) and HTTP approvals to launch a separate
local target and change just the API. The first gate must reject an upgrade. Check the generated
`summary.json` for `provision_recovery`, `local_releases`, the two order lists and the two sets of
service versions. The local TLS certificates use a disposable CA with certificate-signing key usage.
The drill starts the [diagnostics reader](hub.md#run-the-collectors) separately after
each release. It requires a one-to-one match between sampled Web spans and
child API spans, a new route epoch and zero VM captures from routine
collection. Check `local_releases[].gateway_evidence.linked_requests` in
`summary.json` for the observed count on each version.
The final [application recovery exercise](hub-recovery.md#application-recovery-without-a-data-restore)
uses the same local release target. The report keeps the deployment inventory and
the subsequent recovery results separate.

## Managed Development Base

Select the [guest architecture](hub-build.md#build-for-the-virtax-guest) before building
the release. The local Docker drills use the server's architecture. The x86-64 Virtax
guest requires Linux AMD64 images, including when the compiler runs on ARM.

Use [ManagedBase](../server/hub/managed_base.py) as the runtime for
[ProjectBuilder](hub-github.md#connect-an-isolated-base-builder). Supply a
trusted Virtax platform, provider and expected development seed ID. The
provider implements `allocate`, `attach`, `seed` and `read_development`.
Apply `ownership(op)` to the VM, private network and each writable disk in
addition to the placement and disk role labels. Allocation and seeding use
the current lease. Attach and inspection must be read-only.

#### Initialize fresh Northwind disks

The original lab `seed` action also injects order 1105. Keep it for the incident
fixture. For clean Docker EFI guests, install the updated [serial probe](../scripts/hub_virtax_guest.py)
on a fresh copy with `scripts.hub_virtax_refund_image.prepare(probe_only=True)`.
Wait for the private containers and Cron to start in `allocate`. Bind the platform
reader to `runtime_guest(client)` and configure the optional initializer on the worker.

```python
from scripts.hub_virtax import initialize_base_disks
from server.hub.managed_base import ManagedBase

runtime = ManagedBase(platform, provider, seed_id=seed_id, initialize_disks=initialize_base_disks)
```

Relay verifies the allocation and lease before it sends a single `prepare-base`
request. The guest checks the three mounts, running containers, empty orders,
Cron counter and replication state. It creates each marker exclusively and flushes it
to disk. The controller reads the three expected values back with a fresh memory
challenge before starting the release. A lost reply triggers only a read. Partial
writes leave the operation held for review. Lookup never repeats initialization.
Providers that already supply disk markers should omit this option.

The data checks ran against local PostgreSQL and Redis containers with temporary
directories for markers. The lifecycle tests use a simulated Virtax inventory.
This step provides no evidence of live guest placement or application TLS.

#### Run the managed EFI Base locally

The [worker](../scripts/hub_virtax_managed.py) packages six AMD64 archives.
Web and API come from the recorded commits, Cron shares the API image, and
Worker, Observer, PostgreSQL and Redis come from pinned inputs. The gateway
uses the Web image. Use Docker with Buildx, AMD64 support and the containerd
image store, plus the local PostgreSQL and Python test prerequisites. The first
command that collects images contacts the registry. It publishes nothing.

```sh
mkdir -p output
work=$(mktemp -d "$PWD/output/efi-check-XXXXXXXX")
python3 -m scripts.hub_virtax_payload --collect "$work/inputs"
RELAY_HUB_EFI_ASSETS="$work/inputs" python3 -m pytest -q -s tests/hub_virtax_base_oci.py
```

The drill runs a controller thread, local Docker, private TLS and a temporary
PostgreSQL ledger. It drops the replies to order creation and Point capture,
restarts the worker and checks for a single shipped order and a single Point.
It substitutes the serial connection, VM allocation and Point inventory.
The separate Linux ext4 tests exercise the disk edits without booting a guest.

For an isolated Virtax trial, supply `workspace_drivers` with an AMD64 compiler,
the collected inputs, a private scratch directory and the pinned 8 GiB
Northwind Docker EFI template. The non-root Linux worker needs e2fsprogs and
space for the copied root partition, archives and output image. It checks the
template, stages a fresh copy and verifies the uploaded disk by reading it back.
The guest uses a private 30-day lab certificate. Certificate lifetime alone
does not establish seven-day recovery.

The scheduler must reserve a nonproduction worker and host for the operation.
For `placement(op, "", "allocate")` return a current reservation with an empty
source ID, a unique trial ID, one private NIC named `lan` and all required fences.
Keep the reservation stable through startup. For inspection bind the observed
machine ID to that same worker, host, NIC and expiry. Relay checks the lease
and rejects collisions with the production worker or host. A failed boot or
ambiguous allocation stays held for inspection.

#### Private EFI launch and incident fork

On January 2, 2027 UTC we staged six AMD64 archives on a clean EFI template
and checked an 8 GiB boot disk after upload to an isolated Virtax pool.
The v41 Development Base ran Web, API, Worker, Cron, PostgreSQL and Redis.
We checked private TLS, the orders migration, order 1121 shipped, three disk
markers and a volatile memory marker. The VM reached readiness in 64.925 s
after the allocation step began. A live Point became readable in 18.020 s.
Restoring in the 8370C to 8573C direction failed at MSR 0x48.

For the [v42 release fixture](../scripts/hub_virtax_base_guest.py) we used
fresh data disks and the same archive inputs. A single private HTTPS express
order produced a format-2 payload. PostgreSQL showed order 1105 as incompatible,
Redis still had it pending, and the worker left one dead letter. We repeated
the launch with the workers in the opposite roles.

| Step on the successful path | Elapsed |
| --- | ---: |
| Upload to the shared pool and read back the boot disk | 161.748 s |
| Allocate the source and wait for the guest on the 8573C | 65.114 s |
| Capture a live Point with boot, PostgreSQL and Redis disks | 16.920 s |
| Fork to the 8370C and check isolation and guest identity | 10.945 s |

The last interval excludes the subsequent service probes. Both machines passed
the TLS, route and six-service checks and reported the same order mismatch.
The controller checked the same memory and disk markers on the two guests.
The separate [repair trial](hub-repair.md#cross-host-repair-result) used a
different workload and measured through diagnosis.

The 40 GiB pool still had free space, but the source worker had only 62 free
segments against a reserve of 80. A final checkpoint blocked shutdown. After
checking guest identity and that the only active VM was disposable, we forced
that test guest to stop. The original three stopped guests, two retained Points,
14 disks, private network and zero ports matched the starting inventory.

The managed Base worker now checks the selected worker and its single-volume
pool before staging and again before upload. The lab budget is 13 GiB for an
8 GiB boot disk, two 1 GiB data disks, 2 GiB of memory and 1 GiB of margin.
The pool must also retain the SDK's reserve after that budget. These samples
reject the constrained placement above. They cannot reserve capacity against
concurrent workloads. Keep admission and CPU direction checks separate.

These runs used private operator scripts, synthetic orders and no synchronous
standby. They verify live provisioning, observation and a directional restore.
They do not test controller restart on a live allocation or promotion of the
local walkthrough's feature commit into an approved cloud deployment.

#### Launch through the private controller

The [first-launch driver](../scripts/hub_virtax_launch.py) provisions a fresh
Northwind v42 writer for a private synthetic project. Start with the owner's
approved, queued first deployment of the API service. Pin the operation ID
and the digest of the same project's verified Base build independently.
Supply the AMD64 payload directory, the EFI template and a private scratch
directory on the controller. This driver excludes upgrades and customer data.

Reserve three hosts in separate zones of one region. Pin the identity, boot
and CPU of `ctl-0`, `worker-0` and `worker-1`, and the direction of a
successful restore on those boots. The
[reservation reader](../scripts/hub_virtax_reservation.py) needs both an
independent, current operator permit and samples from `read_hosts(root)`.
Refresh the samples more frequently than the ten-second age limit. Preserve
their observation times. Check the permit on each call to `read_evidence`.

With those inputs supplied by the operator, bind a dedicated worker to
exactly that operation.

```python
from scripts.hub_virtax import runtime_guest
from scripts.hub_virtax_launch import ReleaseLauncher
from scripts.hub_virtax_reservation import AzureReservation
from server.hub.virtax import Virtax
from server.hub.worker import Worker

reservation = AzureReservation(client, queued_launch, placement, hosts, read_evidence)
platform = Virtax(database, client, reservation, runtime_guest(client))
operation_id = queued_launch["id"]
launcher = ReleaseLauncher(
    platform, project_id, owner_id, api_service_id, operation_id,
    binding=base_digest, payload=payload, template=template, scratch=scratch,
)
worker = Worker(database, worker_id, {"deploy": launcher})
result = worker.tick(operation_id)
```

The 2 GiB guest needs 6 GiB of available host memory at dispatch. The
source needs 13 GiB of worker storage before upload and 5 GiB after it.
The pool must retain its SDK reserve. Capture and fork also require 6 GiB
above the SDK reserve in both the pool and the worker's share. A writer
can fit while a later capture cannot. Use `reservation.nodes` for node
telemetry and keep the separate writable-storage health probe.

For a held operation, call `worker.reconcile(project_id, operation_id)`.
It can recover a lost final receipt by inspecting the recorded deployment.
If only a partial allocation exists, keep it held for operator review.
Do not replay the launch. After completion and explicit enablement of
investigation, obtain the lab with `launcher.open()`, register its drivers
and continue at step 2 below.

The [controller test](../tests/test_hub_virtax_launch_placement.py) exercises
the PostgreSQL ledger and SDK encoding with controlled Azure evidence, guest
responses and transport. Live controller provisioning remains unverified.

#### Automatic investigation of a private release

The [ReleaseLab worker](../scripts/hub_virtax_release.py) connects a dedicated
Northwind EFI guest to Hub's deployment, capture and investigation drivers.
It also accepts an already provisioned, isolated guest with the synthetic
`release-lab` profile. Its writer is the production slot of a disposable
project. Keep the project separate from customer traffic and data.

1. After the owner's first-launch approval, bind the guest spec and the VM,
   disks and private network to that deployment operation. Register
   `ReleaseLab(platform, machine_id, spec, owner_id, api_service_id).drivers()`
   on a dedicated project controller. Hosting checks the approved manifest,
   actual images, routing, exclusive attachments and physical reservation.
2. Once the writer is ready, enable investigation and run the instance's
   `watch(stop)` on a separate collector worker. Supply the controller with
   a fresh health reader and independent node inventory. The collector only
   reads the guest. The operator may submit `lab-order` once and then
   `lab-expand` once to exercise the fixed HTTPS fixture.
3. A settled format-2 dead letter with conflicting SQL and Redis states
   contributes one business signal per order. One order starts P2. Three
   distinct orders reach P1 and end the single-case watch. The normal
   controller schedules a Point, then an investigation on a separate host.
   A Point already captured at P2 retains the earlier evidence even when
   subsequent orders increase the impact.
4. Before allocating a clone the worker checks the incident pin, launch,
   generation, project revision and recorded order events. It compares the
   guest clock, TTLs and business records alongside the original memory
   challenge and all three disk markers. On a lost reply, the replacement
   worker inspects the existing clone. A mismatch leaves the operation held.

For the [local integration test](../tests/hub_virtax_release_oci.py), supply a
verified AMD64 payload directory produced by
[prepare](../scripts/hub_virtax_payload.py) and its previously recorded spec
digest. Use a disposable Docker engine with local bind mounts and PostgreSQL
tools available to the test process.

```sh
RELAY_HUB_VERIFIED_PAYLOAD="$payload" RELAY_HUB_PAYLOAD_BINDING="$binding" \
  python3 -m pytest -q -s tests/hub_virtax_release_oci.py
```

The test posts real orders and checks the six services, Hub ledger, automatic
detection, scheduling and read-only tools. It starts the controller after P1
to verify all three orders in the cut. Operator activation evidence, serial
transport, capacity and the Virtax inventory including the copy are simulated.
The earlier cross-host run used a single order and manual orchestration.
Live automatic investigation on this release profile remains unverified.

#### Verify the running release

Before checkpointing, Relay checks the service images and versions, the
placement reservation, exclusive disk and network attachments, memory and
disk identity, private routing, seed and absence of production or controller
access. An ambiguous allocation stays held. After a lost checkpoint reply,
lookup requires the verified journal and rechecks that same VM and release.
Only the Base publisher may request the Point.

The [six-service test](../tests/hub_base_oci.py) uses live Docker containers
and PostgreSQL with an offline Virtax inventory. It checks a lost checkpoint
reply, a broken API commit that leaves the previous Base in place, and a
successful correction without rebuilding Web. A single live Virtax trial
joining this exact compiler, guest admission and checkpoint path is still open.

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
