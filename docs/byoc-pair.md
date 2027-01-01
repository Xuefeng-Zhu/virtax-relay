# Automatic recovery from a shared Point

The [two-worker page](../web/pair.html) lets one owner grant a primary and a recovery worker to one synthetic job. The [private host service](../scripts/pair_service.py) uses Relay’s [PostgreSQL operation ledger](../server/schema.sql), [reconciler](../server/controller.py) and [native adapter](../server/native.py). A [bounded policy](../server/pair_pool.py) watches the cluster and initiates replacement. The browser has only three writes, to link the workers, admit the run and release its resources. There is no recover button or AWS API in the page.

## Recorded AWS result · 29 December 2026

Two c7i.xlarge instances ran Virtax 0.1.25. Local Chrome granted the pair, launched one fixed Python task and released the test resources. The [browser log](../results/byoc-pair/browser.json) records 21 checks. The supervisor forced a stop of B outside Chrome. A finished recovery before the supervisor requested a restart of B.

| Observation | Result |
| --- | --- |
| [Before loss](../results/byoc-pair/armed.json) | Two ready Points at revisions 1 and 2. B reached revision 3 with 8/8 tests, one edit beyond the latest Point. |
| [Stop request to dead observation](../results/byoc-pair/interruption.json) | About 27.756 s including EC2 shutdown and detection. EC2 reported B stopped before Relay observed it dead. |
| [Dead to verified](../results/byoc-pair/report.json) | 466.458 ms. A new VM on A matched Point 2's memory marker, revision, SHA-256 and 6/8 tests. |
| [Dead to replay complete](../results/byoc-pair/complete.json) | 642.963 ms **including** verification. Revision 3 again passed 8/8 and matched the pre-fault file hash. Relay rejected the previous generation and kept the [run ledger](../results/byoc-pair/ledger.json). |

Total time from stop request to replay was approximately **28.399 s**. The stop request and the host used different UTC clocks. Both intervals from detection use the same monotonic clock. This is a single observation with one known replayable edit. The recovered task had no external effects.

[Grant](../results/byoc-pair/screenshots/01-consent.png) · [Armed](../results/byoc-pair/screenshots/03-armed.png) · [Recovered](../results/byoc-pair/screenshots/04-complete.png) · [Released](../results/byoc-pair/screenshots/06-released.png)

The [final Virtax inventory](../results/byoc-pair/inventory.json) was empty. Both EC2 instances were terminated and a [second check](../results/byoc-pair/recheck.json) found no associated disks, interfaces, addresses or test security group. The [pre-credit estimate](../results/byoc-pair/ec2.json) of $0.050079 covers instances, public IPv4 and gp3 through cleanup plus a minute on each host. Actual credits, transfer, taxes and charges were unsettled.

Verify the unsigned archive and the source manifests offline from the project root with `python3 -I -B -S scripts/verify_pair_web.py`. This command requires no AWS access.

## Topology and fault boundary

```text
Local Chrome → loopback bridge → SSH socket → A · Relay, PostgreSQL and Virtax control
                                              A · worker-0, recovery target
                                              A · shared NVMe/TCP namespace
                                                  ↑ private same-zone connection
                                              B · worker-1, original guest
```

The [tested configuration template](pair-cluster.toml.template) assigns non-overlapping 20 GiB stretches of a single 40 GiB namespace to the two workers. Replace placeholders only in a private copy. The two distinct host IDs and NQNs must match the target ACL. Both workers see the same NGUID and 4096-byte logical sectors. Use a newly provisioned, empty target. The control and worker share no guest-facing API. The control and worker on A have separate private addresses. No public guest ingress, private repository, model call or external publication is involved. The control credentials stay outside the guest, browser and Points. This harness uses the [multi-server configuration](https://docs.virtax.dev/setup/install/servers) and a new empty installation. A one-server file pool cannot serve this purpose.

The external supervisor stops only B with [EC2 SkipOsShutdown](https://docs.aws.amazon.com/cli/latest/reference/ec2/stop-instances.html). It never tells Relay to restore. The policy consumes Virtax membership health. A disconnected browser, a slow poll and a worker reported dead have different meanings. A stays available with the database and storage. Losing A, a partition with a still-running source, simultaneous loss of both workers, production failover of arbitrary jobs and recovery of the controller itself are outside this trial.

## Recovery decision

1. Persist a native start operation on B, deny external publication and set the run budget to zero before dispatch. Capture the baseline and then the quick patch. For each, verify the guest before capture and wait for Virtax to report the Point ready. The ledger’s generic native checkpoint flag can be null. The separate live SDK observations must confirm readiness, ownership, branch lineage and the source disk. A successful capture response or guest flush alone is insufficient. See [Point semantics](https://docs.virtax.dev/concepts/points#capture-a-point).
2. Test one more edit on B and leave it outside any new Point. Observe two ready Points at the fault boundary. Record the uncheckpointed progress and file hash.
3. Only after Virtax reports B dead and A healthy, check the Point inventory again. Require a matching pre-fault history, no uncertain operations and a valid target. A changed or doubtful Point blocks this scripted run for review. Order by committed capture operation sequence. Under one run lock, mark the old branch uncertain and enqueue exactly one restore intent for the newest verified Point.
4. The SDK copies the frozen boot disk and creates a replacement using `FromPoint` on A. The reconciler compares the in-memory marker, progress, source, hash and tests against the saved state before changing the branch generation. An old-generation edit must be denied before dispatch. Reapply the missing edit and verify the result against the pre-fault observation before selection. The operator only restarts B after observing completion on A.
5. On rejoin the original VM has no current authority. Release owned machines, Points and disks and inspect the installation again. The return of B does not imply the original guest recovered. Keep `safe_to_drain=false`.

This differs from the earlier [SDK probe](aws-pair.md), which used a separate supervisor to replace a guest, and from the [single-worker browser test](byoc-web.md), which broke only the browser tunnel. This experiment uses the regular run and operation tables with a fixed recovery policy. It does not turn on automatic failover in the general Fleet API. Its observer is a single process on A. A controller failure requires manual reconciliation before a new trial. There is no VM-level fencing of an isolated but still active source, no credential brokerage and no guarantee of zero lost work.

## Reproduction on an authorized disposable cluster

Use two compatible servers with a prearranged teardown deadline. Follow the [two-worker prerequisites](aws-pair.md#reproduction-and-cleanup), with a dedicated shared storage target on A and no ingress nodes. Use the pinned SDK, a matching Virtax 0.1.25 cluster and an empty ledger. Prepare [local PostgreSQL binaries](byoc-native.md#reproduce-on-an-authorized-single-server) on A. Use a dedicated existing operator environment with the local private control IP, `RELAY_CLUSTER_ID` and its protected SDK proof. Never send provider credentials to the page. On A, from the project root in the prepared Python environment, run

```sh
umask 077
python -I -B scripts/compute_check.py --configured
python -B -m scripts.pair_service --confirm-installation "$RELAY_CLUSTER_ID"
```

Use a trusted, single-user Mac. From the local project root in an environment with [the pinned dependencies](../requirements.txt), start the dedicated bridge. The static trial page is separate from the multi-tenant simulator. It requires no web build.

```sh
umask 077
mkdir -p .local
mkdir -m 700 .local/byoc-pair
python -I -B scripts/pair_web.py
```

In another terminal set `SURVIVOR` to the verified SSH destination of A and `REMOTE_RELAY` to the absolute Relay directory there. Use a short local path for the private socket.

```sh
ssh -N -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ExitOnForwardFailure=yes \
  -L "$PWD/.local/byoc-pair/link.sock:$REMOTE_RELAY/.local/pair/fleet.sock" "$SURVIVOR"
```

Open [the local trial](http://127.0.0.1:8760/), select both workers, confirm the scope and run the task. The [Chrome acceptance driver](../scripts/browser-byoc-pair.cjs) can operate the same controls and record the viewport when Chrome and the web dependencies are installed. It takes a fresh private output directory. Neither the driver nor the service provisions or interrupts infrastructure. An independent authorized operator performs the fault on the verified disposable B only after the armed observation, then restarts that same instance after replacement and verification. Verify its original host key and a changed boot ID. Never perform a forced stop on a host with valuable data. If anything is unclear, stop the experiment, retain the ledger and check owned resources. Release in the UI after rejoin, verify the empty inventories independently and tear down both dedicated hosts and associated resources. The local offline verifier never performs these steps.
