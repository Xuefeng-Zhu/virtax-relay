# Native Virtax trial

Relay's native path uses [the Python SDK at v0.1.25](https://github.com/boxd-sh/virtax/tree/v0.1.25/sdk/python).
The [SDK tests](../tests/test_native.py) connect it to the official
[TypeScript control double](https://github.com/boxd-sh/virtax/blob/v0.1.25/sdk/typescript/src/testing/control.ts)
on loopback, following [the upstream Python fixture](https://github.com/boxd-sh/virtax/blob/v0.1.25/sdk/python/tests/conftest.py).
The tests exercise the real RPC codecs, FastAPI, the worker, PostgreSQL and cleanup.
Guest RPC replies are scripted. A separate test runs the bootstrap as a local process.
The separate [EC2 trial](aws-trial.md) used actual guest executions and the same SDK version.

From the repository root, run `./demo --test tests/test_native.py`. No cluster credentials
or external accounts are needed. The tests require local sockets.

## Before a hardware run

Use only a dedicated test cluster whose owner has approved the workload,
capacity, duration and cleanup. Confirm costs, expiry, any paid fallback and
the identity of the host before provisioning or connecting. The Mac can host
the controller. No changes to a shared guest or cluster are needed for local work.

Run `./scripts/preflight.sh` locally on an authorized candidate Linux worker.
The script uses Python 3, reads local facts and opens `/dev/kvm` for read/write access to query the API version. It makes no guest or device changes. Relay’s full trial requires at least 6 GiB of visible host memory at this screening step. This is a project threshold. Verify actual available headroom separately.
It makes no SSH connections, performs no installs and loads no modules.
Exit 2 reports unmet or unverifiable prerequisites for this account. Exit 0
still requires checking the installer, compiler version, module signing,
passwordless sudo and actual build and load of `virtax_host.ko`. Missing
build tools or headers may be installable by the operator after approval.

- [One-server setup](https://docs.virtax.dev/setup/install/one-server)
  requires a supported distribution, systemd, glibc 2.34+, Ethernet, Linux
  6.17+, KVM and [the host module](https://docs.virtax.dev/internals/host-module).
  Plan room for five concurrent 1 GiB VMs, the host processes, five boot
  disks, two Points and pool headroom. Confirm that a worker can fetch
  `docker.io/library/python:3.12-slim`. This public tag can change. Record
  its resolved digest, architecture and cache state for each hardware series.
- The single-node installer creates a permanent one-worker topology. A
  [multi-server cluster](https://docs.virtax.dev/setup/install/servers)
  with two compatible workers and shared storage is needed for a move.
  A worker-local file pool cannot serve both. Also check ARM page size,
  interrupt controller and CPU model compatibility on ARM deployments.
- Prefer an existing authenticated HTTPS API endpoint with a valid DNS
  name. A dedicated one-server Linux host has a separate opt-in path below.
  Limit access to the test cluster, including disk, machine, Point and guest
  execution operations.

## Controller and evidence

Keep the controller on a trusted, single-user host. It binds to loopback and
has no multi-user authentication. Supply an existing `VIRTAX_API_KEY` to the
controller process from the operator's secret manager. Keep it out of
arguments, shell history, logs and guest files. A Point contains guest memory,
including any [injected secrets](https://docs.virtax.dev/build/secrets).
Relay passes only the standalone workload as an OCI command and attaches one
boot disk. It requests no network, guest credentials, external writes or
private registry access.

Run from the repository root with the authorized API hostname substituted below.
The default local PostgreSQL directory is `.local/virtax/`. An optional
`RELAY_DATABASE_URL` must point to a dedicated Relay database. Reuse the
same database and cluster on restart. The first native startup binds this ledger to its HTTPS hostname or its one-server installation ID and IP. A different binding fails before the worker starts. This check cannot detect a cluster replacement using the same identity. Confirm the endpoint and account before every trial. Starting a controller can resume previously queued work.

```sh
VIRTAX_API=https://api.example.org ./demo --native
```

### Optional local control on a dedicated one-server host

Run Relay **on the authorized Linux host itself** as an unprivileged user.
This option uses cleartext gRPC on port 7400. Trust the host, local users,
network namespace and routing rules before supplying an existing proof.
Independently verify which process receives the connection and that no
NAT or forwarding rule sends it off-host. Keep the control API private.
Use HTTPS whenever these conditions cannot be confirmed.

Set `RELAY_ONE_SERVER_ID` to a unique, nonsecret installation label. Use
8–128 ASCII letters, digits, underscores, periods or hyphens, starting with a
letter or digit. Keep the same value on restart. Use a new ID and fresh
ledger for a reinstall, even when it reuses the IP. Replace the example
address with the actual local control endpoint. Check both commands before
starting Relay, with `VIRTAX_API_KEY` supplied separately to the controller.

```sh
ip -j -4 address show
ip -j -4 route get 10.255.255.251
RELAY_ONE_SERVER_ID=trial-2026-12-28-a VIRTAX_API=10.255.255.251 ./demo --native
```

Relay requires an assigned RFC 1918 IPv4 literal and a local route on
`lo` with no gateway. It checks these via `iproute2` at startup and in
each SDK subprocess. Proxy settings are rejected. The SDK normally
discovers and follows advertised leaders. This mode pins the client to the
selected local address and port using a private hook in SDK 0.1.25.
It rejects other SDK versions. Before each operation, the controller needs
`cluster.nodes()` access to check for one elected control and one worker.
If the advertised control IP differs it must also pass the local checks.
Moves are disabled. These checks reduce misconfiguration risk. They cannot
authenticate a cleartext listener or protect against hostile host changes.

To use the UI on a Mac, forward only Relay's HTTP port through SSH. Verify
the host key independently and use the approved public IP and account.
With that key already trusted, the following tunnel keeps both ends local.

```sh
ssh -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18741:127.0.0.1:8741 user@PUBLIC_IP
```

Open `http://127.0.0.1:18741` and add `--port 18741` to the evidence
command when running it on the Mac. No Virtax proof is needed on the Mac.
Close the tunnel when finished.

### Run the evidence client

From another terminal, use the [evidence client](experiments.md). This command
creates machines and Points. With `--cleanup` it releases this experiment's
tracked resources after a successful trial and retains the ledger.

```sh
python3 scripts/evidence.py --native --cleanup --output results/native-trial.json
```

Keep raw failures. Compare each start and restore through the first valid
workload response using the same controller, machine size and polling path.
Separate cold image pulls from cached trials. Preserve the marker, progress,
artifact SHA-256, worker and resource IDs. Check both Points, four sibling
isolation observations, authorization after rewind, shared spend, duplicate
receipt reuse and the unresolved delivery. A matching file alone also occurs
in the [process restart control](restart.md). Publish timing distributions
only after repeated trials. A successful restore cannot establish host
failure recovery.

## Failure handling

The [adapter](../server/native.py) labels each writable disk, VM and Point
with `relay-run`, `relay-op` and `relay-kind`. Fork and restore also record
`relay-point`. On timeout or worker restart, Relay looks up this intent.
It never infers permission to create again from an empty or partial list.
Frozen snapshot disks can inherit labels, so recovery matches one writable
disk and checks that the machine actually uses it as its only boot disk.
The adapter asks for asynchronous transitions and reads the resulting state.
It checks Point readiness, failure and doubtful flags before use.

| Incident | What to verify |
| --- | --- |
| Interrupted create | Restart the controller with the same ledger. Confirm one machine and its writable disk for the operation. If the ledger proves the first VM create was never dispatched, the worker can continue from the same disk. Otherwise a disk-only result needs inventory review. Use the operation’s `allocation` record and labels. A disk without a verified machine is outside automatic cleanup. |
| Missing, duplicate or doubtful inventory | Wait for reconciliation. If review is required, inspect cluster events, exact IDs, labels and attachment state against the operation before any cleanup. Labels are mutable and assume trusted operators. |
| Restore | Confirm a replacement machine, a new branch generation and the captured memory marker, counter and file. The superseded VM remains allocated until cleanup. |
| Interrupted mutation | Relay reads the current strategy and verifies the full result against the fixture. An unconfirmed change requires review. |
| Cleanup | Relay checks run ownership, creation operation and exact IDs. It stops and removes the recorded VM, then its detached writable disk. Removing a Point also removes its frozen disks. Never delete by name or by a broad label sweep. |

Disk readiness polling has a 120-second local budget. Guest commands have a
15-second execution limit. The controller starts the SDK in a separate process.
It waits up to 155 seconds on the initial start, fork or restore and 35 seconds
on other calls, including observations. It stops an unresponsive client and
reconciles the outcome. The remote operation can continue after the client exits.
A trial client can time out before the controller finishes reconciling.
Inspect Activity and the latest JSON before any further action. A reviewed edit,
move, failed guest verification or uncertain deletion keeps reports locked on
the affected machine. Only a verified replacement from a usable Point can
resume that branch after terminal uncertainty. Relay never drains workers,
fences a host or calls `machine.back` automatically.

## Optional two-worker experiment

On a separately authorized topology, submit a `move` operation with the
current `branch_id`, `generation` and a distinct destination `worker_id`.
Relay calls `machine.move` once, checks the same machine on the destination
with no move or arrival pending, then queries the guest. A called-off move or
unexpected placement requires review. The result always reports
`safe_to_drain: false`.

The fixture has no NIC and cannot prove network continuity. A network
experiment needs a separately approved test VM and endpoints. Before,
during and after the move, log monotonic timestamps, sequence and ACK
numbers from an independent observer. Record gaps, duplicates, resets and
reconnects separately for inbound traffic, newly opened outbound connections
and pre-existing outbound TCP. The [move guide](https://docs.virtax.dev/build/move)
documents that old outbound TCP can depend on the source for up to one hour.
Keep the source available until those flows have ended and the operator has
independently verified drain readiness.

For an existing outbound connection, use a private receiver that stays outside
both workers. A worker alias can become local to the moving guest's host.
The [three-host procedure](egress.md) adds `--witness`, retains both original
worker listeners as controls and correlates guest ACKs with the independent
server's socket and source port.

### Dedicated control with two workers

The [tested pair](aws-pair.md) runs Relay on the separate local control address
of a private multi-server cluster. Set `RELAY_CLUSTER_ID` in place of
`RELAY_ONE_SERVER_ID`. The two options are mutually exclusive. A new
installation requires a fresh ledger and a unique 8–128 character identifier.
The assigned-address, private IPv4, no-proxy and loopback-route checks and
the SDK 0.1.25 pin apply to both modes. Multi-server requires one elected
control and at least two distinct workers. A move must name a member.
Use this only on a trusted test host. HTTPS remains the default remote path.
`GET /api/controller` exposes the local PID and PostgreSQL start timestamp
to the authorized crash observer. The API has no process-control endpoint.
