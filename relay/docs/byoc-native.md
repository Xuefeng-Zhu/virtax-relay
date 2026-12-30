# BYOC on a real Virtax worker

**One disposable customer-side installation, two controller processes, one durable job.** The December 29, 2026 trial ran the [Fleet scheduler](../server/fleet.py) and [native pool](../server/native_pool.py) on a single c7i.xlarge in us-east-1. The installation ran Ubuntu 26.04, Linux 7.0.0-1021-aws, KVM API 12, Virtax 0.1.25 and private PostgreSQL 18.7. The Python guest edited a synthetic duration parser. There was no remote SaaS endpoint.

## Check the saved evidence

From the project root, using Python 3.11 or newer with no keys or network, run

```sh
python3 -I -B -S scripts/verify_byoc_native.py
```

The [verifier](../scripts/verify_byoc_native.py) checks the two records against each other, recomputes the workload, verifies 28 [tested source hashes](../results/byoc-native/sources.txt), checks placement, policy and resource history, and reconciles the two teardown readings. The original nine checks remain available via `./relay verify`.

| Stage | Observation | Record |
| --- | --- | --- |
| Compatibility | Host passed five checks, control passed eight. The control reported build `14b855de77d891b0`. The selected worker reported 4 CPUs and 7,774 MiB of memory. | [Host](../results/byoc-native/host.json) · [Control](../results/byoc-native/configured.json) |
| First link attempt | Address equality rejected the worker before any pool, job or VM was created. The selected worker had a different private address assigned to this same host. The corrected check requires a local route via loopback and keeps the SDK pinned to the original control. | [Empty inventory and change](../results/byoc-native/prelink-observation.json) |
| Admission | Atlas owner linked only worker-0. Fleet placed its first start on that node. The initial guest passed 3 of 8 tests. | [Start and first dispatch](../results/byoc-native/start.json) |
| Lost heartbeat | The first process closed its SDK session, stopped its private PostgreSQL server and exited while the guest ran. A new process reopened the ledger. The elapsed time since the last healthy heartbeat was 50.792984 s. It found the 45 s lease stale. A live read could not renew it. Explicit disconnect also blocked dispatch and refused a pause. The dispatch count stayed at one. | [Loss, inspection and 74 events](../results/byoc-native/finish.json) |
| Reconnect | After the installation, worker, original VM, owner and disk were checked, an explicit reconnect advanced the pool from generation 2 to 3. Retrying the same job key returned the original run. Fresh guest inspection matched the in-memory marker, progress, file hash and test output. Policy v2 stayed current. | [Controller stages](../scripts/byoc_native.py) |
| Pause and branch | After reconnect, explicit hibernate and wake took 474.74 and 428.93 ms respectively in this one ledger, measured from operation creation through settlement. Three local Points and two forks produced independent candidates scoring 6/8 and 8/8. The selected file hash starts with `d7aedc448402`. Neither branch was published. | [Ledger and selected file](../results/byoc-native/finish.json) |
| Release | Cancel after selection released three machines and three Points, retained the artifact, revoked the policy and allowed unlink at generation 5. All provider counts including frozen disks were zero on the second read. | [Inventory](../results/byoc-native/inventory.json) |

The EC2 launch-to-confirmation window was 328.72 s. Compute, one in-use IPv4 address, 80 GiB encrypted gp3 and additional throughput came to an estimated **USD 0.01947 before credits** against a USD 0.20 ceiling. The interface reported 1,726,305 outbound bytes in the last sample. Interface bytes are not billed transfer measurements. Eligible promotional credits were checked before and after the test. Tax, any metered transfer and actual credit allocation require a settled bill. [Host preflight](../results/byoc-native/host.txt) · [Pricing and teardown](../results/byoc-native/ec2.json) · [Traffic](../results/byoc-native/transfer.json) · [Independent recheck](../results/byoc-native/recheck.json)

## Reproduce on an authorized single server

This is an opt-in, command-line test. It makes real Virtax writes. The browser preview and its open local profile selector never gain access to this path. Use a dedicated empty disposable one-server installation with the local control, worker and ledger on the same host. Do not point at existing VMs. Stop if placement, storage or ownership cannot be checked.

1. Follow the [one-server requirements](native.md#optional-local-control-on-a-dedicated-one-server-host). Use Virtax 0.1.25, the explicitly chosen worker named `worker-0`, the control's assigned private IPv4 and an existing protected operator environment. Keep the proof only on the host. No proxy or remote URL. Leave `RELAY_DATABASE_URL`, `RELAY_CLUSTER_ID` and `RELAY_OPERATORS_FILE` unset. Name the installation uniquely with `RELAY_ONE_SERVER_ID`. The SDK client pins the local control. It checks the actual elected control and membership again before operations.
2. As an unprivileged Linux user prepare Python with the pinned requirements. The launcher uses `server.local.postgres` and its normal bundled Postgres binaries from `npm ci --prefix web`. In the recorded trial we used the distribution binaries instead, with a symlink at `web/node_modules/@embedded-postgres/linux-x64/native/bin` pointing to the installed PostgreSQL bin directory. Automatic creation of a distribution database was disabled. The private ledger never listens on a TCP port.
3. From the project root in the activated environment run both [read-only checks](compute-check.md). Confirm an empty installation, at least 4 GiB of available worker memory, 12 GiB of free storage above reserve and the exact installation ID. The two commands below are separate processes. The second requires a full heartbeat expiry.

```sh
set -eu
umask 077
python -I -B -S scripts/compute_check.py --host
python -I -B scripts/compute_check.py --configured
python -B -m scripts.byoc_native start --confirm-installation "$RELAY_ONE_SERVER_ID" --worker worker-0 >start.json
sleep 48
python -B -m scripts.byoc_native finish --confirm-installation "$RELAY_ONE_SERVER_ID" --worker worker-0 >finish.json
```

Keep the same private directory and `.local/byoc-trial` ledger. The guest keeps running between invocations. The `finish` stage inspects the original machine, tests the candidates, selects a verified artifact and cancels the remaining job to release compute without publishing anything. Check the final provider inventories independently. A nonzero exit stops the trial. Inspect the ledger and owned objects before cleanup. Never replay a create after an ambiguous reply. A failed stage may leave compute allocated. Teardown of the dedicated test host, its network rules and disks is the host owner's responsibility. These scripts cannot provision or terminate a cloud host.

## Scope

The only accepted job is a synthetic duration repair using the two fixed strategies. The owner and operator are local roles of the harness. The native ledger permits one run, one dispatch slot, one installation and one worker. A dispatch turn can create a separate VM for a branch. It is not a unit of physical capacity. A successful read can refresh a current heartbeat, never an expired grant. The original job is bound to the same workspace and pool on re-entry. New provider calls check the current grant and operation lease. There is no generic remote executor, hosted authentication, model call, invoice service or production connector in this trial.

The test disconnects the controller process and SDK session. It does not interrupt host power, stop Virtax, inject packet loss, move between workers or exercise shared storage failover. The operator-requested hibernation is a separate step after reconnection. Local Points do not establish shared readiness or source drain safety. The saved files support offline consistency checks, not independent attestation.
