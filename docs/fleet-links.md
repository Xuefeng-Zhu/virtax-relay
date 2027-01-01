# One Fleet, three private links

Open **Compute** in [Fleet](http://127.0.0.1:8744/#/compute). The original queue, approvals, execution graph, scheduling history and branch inspection still run on the local server. The owner can enable specific private links for native work. Each installation retains its own controller, authorization, intent ledger and resources. The browser never gets a provider key.

## Review without infrastructure

From the repository root, run `./demo --fleet --port 8744`. A first install needs the [usual dependencies](../README.md#run-locally). No account or cloud configuration is required.

- **Compute → Single worker → Set up** opens the Linux VM guide. Choose **Inspect recorded AWS run** for the eight archived checks, graph and two competing edits. That experiment lost the browser tunnel for 52.35 seconds. An owner renewed the stale grant.
- **Two-worker recovery** in the record switcher opens a different run. Compare **Before loss**, **Recovered** and **Released**. Inspect Point 2, the memory marker, hashes and test results. A forced stop left one edit to replay. The measured 466 ms verification and 643 ms through replay both start at detection. From the stop request through replay took about 28.4 s.
- **Compute → New batch → Queue job** starts a fresh local Intermission job. After a batch completes, choose **Queue urgent job** and submit promptly. Follow the batch link from the urgent run. The batch wakes automatically. Open **Inspect wake**. This path models one emulated slot.
- **Evidence → Urgent handoff** compares the three [recorded 16-run series](intermission-window.md). Select a bar to inspect the 12 measurements for that condition. The time to first result includes the wait after demand. The total includes standby preparation.

Recorded pages read an explicit [build allowlist](../web/vite.config.ts). They make no native operation requests. The snapshots are unsigned. Run the [offline verifiers](evidence.md) to check them. These were separate AWS experiments with different topologies. The original single-server and pair pages remain available as reproduction paths.

## Connect one Linux VM

Start in [Fleet setup](http://127.0.0.1:8744/#/compute/single) on a trusted single-user computer. The guide is local. It cannot install Virtax, import a running VM or grant access. Plan an independent cloud shutdown deadline before provisioning. Choose a [shared-storage cluster](byoc-pair.md) from the start if you need two workers.

1. **Check the VM.** Run `./owner-link bundle` on this computer. Transfer only `relay-worker.tar.gz` to an empty directory on your verified Linux VM. Compare `sha256sum relay-worker.tar.gz` with the printed digest before extraction. Run `tar -xzf relay-worker.tar.gz && cd relay-worker && sha256sum -c SHA256SUMS`. The [34-file allowlist](../scripts/worker_bundle.py) includes the current execution contract and excludes local data and credentials. This release has its own checksum. The [historical trial manifest](../results/byoc-web/sources.txt) remains unchanged. Have the host administrator prepare [one empty Virtax 0.1.25 installation](byoc-native.md#reproduce-on-an-authorized-single-server) through the read-only checks only. The optional host JSON stays in browser memory. It conveys no authority.
2. **Start Relay on Linux.** Follow the wizard's dependency commands as an unprivileged user. Use the existing protected host configuration with `worker-0`. Never paste provider credentials into Fleet. Run `./owner-link serve` from the worker folder and verify the private socket in a second session. A prior trial ledger blocks startup. Preserve it for inspection.
3. **Connect Fleet on this computer.** Set `RELAY_SSH_HOST` to the verified SSH destination and `REMOTE_RELAY` to the absolute worker folder in the forwarding terminal. Copy the private socket forward from step 3. Stop ordinary Fleet, then run `./owner-link fleet --port 8744` in the same local checkout as the demo. This enables only the single-worker gateway. Anyone who can access this loopback service can operate it.
4. **Verify and run.** Reload the guide and choose **Verify private link**. This GET reads the worker service's last SDK observation without renewing permission. Choose **Open worker compute → Add compute → Virtax single server**. Inspect and select `worker-0`, grant dispatch, then link it. Under **New job** select that pool and queue the duration parser. Real execution can incur charges. Compare the branches and download the 8/8 file. If interrupted, restore the original forward and use **Setup & diagnostics** to find the same job. Reconnect explicitly when stale.

5. **Approve the local handoff.** For an active single-worker job in the owner gateway, choose **Inspect candidate-b → Select result** after all eight tests pass. You can download the source immediately. To include the approval record, review the hash, branch generation, policy version and pool grant in **Local handoff**. Choose **Approve local handoff → Download review ZIP** before cleanup. Compare the SHA-256 of `duration.py` with `binding.artifact_sha256` in `approval.json`.

The owner gateway rechecks the worker and selected file on approval and export. If the response is lost, check status before taking another action. Reauthorization changes the pool generation and requires a new review. This single-owner decision is stored in the local Fleet database. It only governs the ZIP. It does not restrict source access, sign the archive, publish to CI or establish a second reviewer's identity.

Save the file, cancel the job, wait for release, disconnect and unlink. Verify that the VM, Point and disk inventories are empty before stopping the private services and retiring the host. Unlinking leaves the cloud instance running. [Recorded single-worker trial](byoc-web.md) · [Design research](onboarding-research.zh-CN.md)

## Enable a live link

Use a trusted single-user computer. Anyone with local access to the owner bridge can operate the chosen links. Stop the ordinary Fleet controller before using its local ledger here. Use a fresh, authorized, isolated Virtax 0.1.25 installation and an independent teardown deadline. Do not share a host between trials. Binding a link grants no permission to stop an EC2 host.

1. Choose a row below. Follow the linked host instructions and start that service on its dedicated installation. Establish **only** its private SSH socket forward. Verify the host identity and keep the local socket directory owner-only. Skip the older standalone browser bridge.
2. Use the Python environment installed by `./demo` on the browser machine. Keep cloud credentials off the browser machine. The example below enables the two-worker path only.

```sh
npm --prefix web run build
python -B -m scripts.fleet_links --enable pair --port 8744
```

3. Open **Compute** at [127.0.0.1:8744](http://127.0.0.1:8744/#/compute). Select **Open** on an enabled row. Each unselected connection stays off. Multiple prepared installations can be selected with `--enable single pair priority`. Neither clicking **Set up** nor changing a URL enables a live link.

| Link | Host and local socket | What the owner can do |
| --- | --- | --- |
| `single` | [Single worker](byoc-web.md#reproduce-only-on-a-disposable-authorized-installation) · `.local/byoc-web/link.sock` | **Add compute** checks the worker. Select it, grant one bounded job and queue the parser. Explicitly reconnect a stale grant. Compare branches, select and download one result, cancel, then unlink. **All compute** returns to the other links. Leaving this view stops its heartbeat. |
| `pair` | [Shared-pool cluster](byoc-pair.md#reproduction-on-an-authorized-disposable-cluster) · `.local/byoc-pair/link.sock` | Select both workers. Confirm the pair and separately approve the recovery job. Wait for two ready Points and revision 3. An independently authorized operator controls the fault. The surviving controller restores and replays without browser intervention. Rejoin the source only after verification. Confirm release in the same run. |
| `priority` | [Dedicated one-server](priority-link.md) · `.local/byoc-priority/link.sock` | Authorize one compressor and a scheduled urgent interruption at 96 MiB. The native controller verifies hibernation, cold urgent execution, wake, output hashes and guest cleanup. This arm does not preload the urgent guest used in the optimized historical trial. |

The [loopback gateway](../scripts/fleet_links.py) validates the local origin and exact paths before each command. It accepts only the fixed owner identity, tasks and commands on private sockets. Each POST carries an intent ID. The two-worker and priority views retain uncertain submissions in tab storage and poll the one-job controller. They never repeat a lost write. An unconfirmed outcome requires inspection. The single-worker wizard retains its original explicit retry with the same intent. A network interruption alone cannot authorize failover. Do not replace an active socket with a different installation.

Keep the owner service, ledger, and shared storage up. The two-worker test covers source loss only. It does not fence an isolated VM at the hypervisor, prove general HA or imply the source is safe to drain. Check native inventories separately and arrange infrastructure cleanup outside Fleet. Closing a tab does not terminate any instance. The local multi-profile `--cloud` preview has no native link endpoints.

## Verify the integration locally

Use the project's installed Python environment and Chrome. These checks use isolated test identities, temporary PostgreSQL and private Unix peers. The Chrome test drops a response after acceptance and verifies there is only one run request. The native Intermission tests use SDK doubles. They do not exercise a live Virtax host.

```sh
npm --prefix web run build
npm --prefix web test
./demo --test tests/test_fleet_links.py tests/test_priority_service.py
RELAY_TEST_FLEET_UI=1 ./demo --test tests/test_fleet_ui.py tests/test_owner_onboarding_ui.py tests/test_owner_link.py
```
