# Continue a Relay workflow after a control host fails

Three private Linux hosts run independent copies of the services below. A single host can own the scheduler, the PostgreSQL primary, the Virtax leader, the current worker and one storage replica at the same time. The recovery test removes that entire host.

| Component | Placement and recovery |
| --- | --- |
| Relay | One [scheduler process](../server/ha_writer.py) on each host. Every database connection must reach the local writable primary. A replacement uses the same queue and ledger. The expired delivery's token cannot modify the new one. |
| PostgreSQL | Patroni uses three etcd voters, one synchronous standby and strict synchronous writes. HAProxy on each host tracks the writable primary. All clients reconnect through their own local proxy. |
| Virtax | Three pinned control addresses and three distinct worker addresses. Each controller contacts only its own local control. The installation binding stays stable as the elected leader changes. |
| Storage | Three Ceph monitors and three OSDs in separate host failure domains. The pool stores three copies and requires at least two. Workers use local NVMe/TCP targets backed by the same Ceph RBD image. |

## AWS drill results

### Three availability zones

On 2027-01-01 UTC, we ran one `c7i.xlarge` in each of `us-east-1a`, `us-east-1b` and `us-east-1c`. We stopped the first instance with EC2's `--skip-os-shutdown` after the single workflow committed its native Virtax 0.1.25 Point. The other resources in that availability zone remained available.

While the first instance stayed off, Virtax elected the controller in 1c. The synchronous standby in 1b became PostgreSQL primary on timeline 2. Relay in 1b claimed the expired lease, restored the Point on a different worker and verified the memory marker and file digest at 6/8 before finishing 8/8. Neither surviving scheduler restarted. Database connections briefly failed during election. From the stop request, the observer saw success at 38.592 seconds, verified the guest from both survivors at 45.920 seconds and confirmed a separate cross-host storage write and read at 53.960 seconds.

The test driver then started the same EC2 instance with its original volume and network interface. From the start request, all three workers were healthy at 23.478 seconds. The returning PostgreSQL standby had the success receipt at 25.781 seconds. We verified storage at 31.241 seconds and the guest and workflow history from all three controllers at 34.591 seconds. The host rejoined without operator repairs. The primary remained in 1b and the Virtax leader in 1c. Each database copy held one success event. A separate placement check after rejoin confirmed all 33 Ceph placement groups were active and clean on three OSDs. These times include polling and verification in one drill.

### Earlier single-zone drill

On 2027-01-01 UTC, we tested three dedicated `c7i.xlarge` hosts in one availability zone. We stopped host 0 with EC2's `--skip-os-shutdown` after it committed the native Virtax 0.1.25 Point. Host 1 became the Virtax leader and ran the restored guest. Host 2 became the PostgreSQL primary on timeline 2 and claimed the original Relay activity after its lease expired. The memory marker and file digest matched at 6/8. The guest then completed 8/8. Neither surviving scheduler restarted.

The observer confirmed success 39.143 seconds after requesting the stop. Both survivors independently verified the guest at 45.127 seconds. The same Ceph image remained available with two OSDs and a separate cross-host write/read passed before we restarted host 0. These are observations from one drill. Clients briefly lost database connectivity during election.

Returning host 0 to service in this earlier drill needed operator assistance. We corrected the source address for three database destinations and reinstalled an empty systemd unit. We first tested the installer and boot checks in a local Linux VM. The later three-zone drill also exercised automatic storage reattachment on boot.

## Pick the workload

- For a standalone durable queue, register trusted application handlers on each scheduler. A small checkpoint can contain a reference and a digest for an immutable object in Ceph. On recovery re-read and verify the object, then continue the next operation. Keep the application state off the failed host.
- For a live guest, [Point activities](activity-point.md) use the dedicated placement below. The same guest memory marker, file digest and completed work must be observed before applying the next edit. A new guest gets a distinct machine and disk ID.
- For approved local Relay tasks, use the [HTTP controllers and workers](#keep-the-task-api-reachable) on a separate task database. Task creation is unchanged. Use a separate database for each workload to keep their grants, modes and resources isolated.

## Store an application checkpoint

For an existing queue, run `engine.migrate()` once against the primary and start the same service on each member. Pass a trusted local Ceph client factory with access limited to the application's pool and the `relay-checkpoints` namespace. The optional [artifact adapter](../server/ceph_artifacts.py) uses the system Ceph Python binding. It supports up to 8 MiB per object. It checks the run ID, content digest and read-back before returning data. The object key includes both the run and the digest, so a late attempt writing different bytes cannot replace a committed object.

```python
from server.ceph_artifacts import CephArtifacts
from server.ha_writer import LocalWriter, WriterReplica

artifacts = CephArtifacts(make_local_rados_client, pool="relay")

def evaluate(ctx, inputs):
    rid = ctx.lease.run_id
    receipt = ctx.checkpoint(
        "ceph", inputs, lambda: artifacts.put(rid, prepare_bytes(inputs))
    )
    state = artifacts.read(rid, receipt)
    ctx.heartbeat()
    return artifacts.put(rid, finish_bytes(state))

replica = WriterReplica(
    LocalWriter(router_dsn, local_private_ip),
    worker_id, "reports", control_is_ready, lambda: {"report.v1": evaluate},
)
replica.serve(stop_event)
```

Use the same activity and queue names in the workflow. Set two attempts for replayable work. Supply the local client factory, deterministic application callbacks, service stop event and a read-only readiness check for your control plane. A false readiness result pauses claims during election. An expired lease triggers the second attempt. No operator action releases the lease. Retain the objects for as long as recovery or audit may need them. The adapter does not delete shared objects. A checkpoint of application bytes cannot preserve a running VM's memory.

## Keep the task API reachable

Start the first controller against an empty task ledger, then bring up the other two with identical code and settings. Run the [existing worker](worker-ha.md) on every host. Under a supervisor, restart each process after a failure. Keep the sample-profile HTTP service bound to loopback. From the repository root with the environment activated, run the following in separate processes on each host.

```sh
RELAY_CONTROLLER_DSN="$(cat ~/.relay-ha/dsn)" python -m server --cloud --task-controller --port 8744
RELAY_WORKER_DSN="$(cat ~/.relay-ha/dsn)" python -m scripts.relay_worker --slot 1
```

On each operator machine, maintain three private SSH forwards to the controllers. Use pinned, trusted SSH destinations and supervise the tunnels. Start a separate local router for each operator. The router checks workspace access through the ledger, keeps the original Host header and does not replay failed POSTs. A request in flight may fail during election. Check the original run or retry the exact request with the same idempotency key.

```sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18741:127.0.0.1:8744 relay-0
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18742:127.0.0.1:8744 relay-1
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18743:127.0.0.1:8744 relay-2
haproxy -db -f scripts/ha/task-router.cfg
```

The operator continues to use [the same loopback address](http://127.0.0.1:8744). The response header `X-Relay-Controller` identifies the serving replica. This covers the trusted task preview. Live agents, repository-specific files, unconfirmed external writes and sessions tied to a machine still need their original recovery procedures.

## Prepare a dedicated Point installation

Use three fresh, disposable, mutually trusted Ubuntu hosts on an isolated network, with KVM, the matching kernel headers, systemd, RBD, NVMe target TCP, Ceph utilities and daemons. The scripts install services and initialize new storage. Never use them on hosts with existing databases or storage. Keep administrative access restricted to the operator. Do not expose Ceph, Patroni, etcd, database, control or target ports to the internet.

1. Install the same Relay revision at `/home/ubuntu/relay` on each node and install `requirements.txt` in `env`. Set up the [database tier](../scripts/ha/pg/README.md) through the **setup** step only. Keep all addresses and indexes in a consistent order.
2. Give each host one fixed private control IP and a second private IP for its worker on the same interface. Persist both across reboots and address renewals. For a cross-zone drill, select one subnet per availability zone in a single VPC. Confirm three distinct zone IDs and private routing between all six addresses. Create an operator-only JSON file with the following fields. Use real SSH endpoints, the actual interface names and four fresh UUIDs. Keep the namespace and host IDs stable when a host rejoins.

```json
{
  "installation": "relay-test-01",
  "public": ["198.51.100.11", "198.51.100.12", "198.51.100.13"],
  "controls": ["10.71.0.11", "10.71.16.12", "10.71.32.13"],
  "workers": ["10.71.0.21", "10.71.16.22", "10.71.32.23"],
  "devices": ["ens5", "ens5", "ens5"],
  "ids": ["70409852-ab2b-4fc5-90f4-d1cf02c59825", "05b9f3cf-4d01-4d4a-9aef-527ff832013b", "d9402842-96b9-4532-8bc4-3e36c4d73913", "48287806-2b33-4443-b3bc-5ff1c8151cd7"]
}
```

3. The operator uses strict SSH host checks and noninteractive sudo. Verify the rendered configuration with the [Virtax 0.1.25 installer](https://github.com/boxd-sh/virtax/blob/v0.1.25/installer/cluster.example.toml) before bootstrap. The Ceph lab uses one 48 GiB sparse BlueStore file on each host, one 40 GiB image, no client write-back cache and disjoint worker stretches. Only Virtax may allocate this raw namespace. Do not mount it or write test data to it. The storage probe uses a separate RADOS namespace.

```sh
storage() {
  python -m scripts.ha.storage.admin lab.json --confirm-installation relay-test-01 "$@"
}
storage topology > cluster.toml
virtax-install up cluster.toml --dry-run
storage bootstrap
virtax-install up cluster.toml
storage enable-rejoin
```

The last command checks the live storage cluster and the staged scripts on all three hosts. Each host then pins the current Ceph cluster ID, image ID, OSD, NVMe namespace and initiator. The [rejoin service](../scripts/ha/storage/rejoin.py) runs at boot before Virtax storage and the worker. It waits through temporary outages, maps the existing image and reconnects the local NVMe/TCP target. A changed identity stops the attachment. The command leaves running workers in place. On a dedicated installation that deliberately uses manual reattachment, run `storage check` instead.

4. Use the same private installation ID, control and worker arrays in each user's `~/.relay-ha/layout.json`. Add integers `local` (this node's index) and `origin` (the initial leader's index). Place the installer proof in `~/.relay-ha/proof` and the line `RELAY_CLUSTER_ID=relay-test-01` in `~/.relay-ha/installation`. Use mode 0600. Never put the proof, pgpass or seed in a log. Run `controller inspect` on all three while the pool is empty. Use a provisional origin of 0 for discovery. Set the real origin consistently before initializing the ledger.
5. After installing host packages, confirm that each worker is listening on its assigned private address and that `ip -4 route get` for each control address selects the local control IP as its source. Start the first PostgreSQL primary on the elected host and both standbys on its peers. Follow the database guide until both PostgreSQL and etcd agree on the synchronous standby. Run `controller init` once. Install [the service](../scripts/ha/relay-controller.service) on all three hosts, then verify all three are running.

```sh
controller() {
  env/bin/python -m scripts.ha.controller --confirm-installation relay-test-01 "$@"
}
sudo -n bash scripts/ha/install-controller.sh --worker-ip "$worker_ip"
```

Set `worker_ip` to this node's secondary private address. The [installer](../scripts/ha/install-controller.sh) syncs replacement files before renaming them and flushes the service and application filesystems before returning. The optional [boot service](../scripts/ha/pg/relay-db-source.service) checks the three source routes after networking comes up. If Linux selects the worker alias, it pins only those affected destinations to the primary address. For peers in other subnets, the helper requires a single DHCP default route and verifies the existing gateway and interface. It refuses to replace custom peer routes or change gateways. Keep the database allowlist limited to the control addresses. For networks that already manage source selection, omit `--worker-ip "$worker_ip"` on initial installation.

## Check a hard stop

Submit one dedicated duration workload using `controller start edit-01`. For a fault drill, supply `--drill` on the initial submission to wait up to five minutes after the ready Point commits. This flag creates a test barrier only. The standby has no failover command and never reads the barrier to authorize execution.

1. From a peer, save `controller verify WORKFLOW_ID`. Confirm `armed`, a ready Point at 6/8, and matching host indexes for the controller lease, Virtax leader, source worker and PostgreSQL writer. Confirm three storage hosts and database members. Record the surviving controller PIDs.
2. Hard-stop that dedicated host from the hypervisor. Leave it off. Do not expire the lease by hand, promote a database, restart the surviving processes or submit a second workflow.
3. Poll `controller status WORKFLOW_ID`. On success compare `controller verify WORKFLOW_ID` on both survivors. Expect a new leader, the same workflow ID, two claims, one reused capture, a single restore, the original state and an 8/8 result. The PostgreSQL primary and Virtax leader may be on different hosts. Require the same PostgreSQL system ID, a higher timeline and a new synchronous standby. Run `storage check --down INDEX` while the source remains powered off.
4. Only after completing these checks, start the same instance. Preserve its volume, network interface and private addresses. Update its SSH endpoint if necessary and verify the original host key and a new boot ID. Let the host rejoin on its own. Check that `relay-storage-rejoin`, `virtax-storage`, `virtax-worker` and `relay-controller` are all active, along with `relay-db-source` if enabled. A manual remap, promotion, repair or service restart ends the automatic rejoin test.
5. Check all three PostgreSQL members and the restored host's local copy of the receipt. Confirm that the original host is now a standby. Run `storage check` and require three OSDs, clean placement groups and the same image ID. Verify the original guest result through each controller, including the returning one. Require exactly two claims, an unchanged history, three healthy workers and unchanged survivor PIDs. Only then run `controller release WORKFLOW_ID` once and verify empty inventory everywhere.

## Limits

The target fault is the loss of one host with healthy peers, a committed checkpoint and an available majority. Stopping one instance leaves the rest of its availability zone operational. A second loss, a network partition with the original host still running, independent changes to the target placement or a missing receipt may halt work. The Point mode pins one source and one recovery target on one dedicated ledger and fails closed when placement is uncertain. For production use separate failure domains, authenticated transport, host fencing, independent durable disks and tested backup recovery. The storage helper uses local kernel RBD and colocated OSDs for the lab only. Installations without automatic reattachment still require `storage rejoin INDEX` and a restart of Virtax storage and worker services.
