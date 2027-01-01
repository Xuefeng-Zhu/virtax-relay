# From a local browser to a dedicated AWS worker

A separate opt-in mode of the Relay web app connects the owner’s Mac to one already installed Virtax server. The **Add compute** wizard inspects a real worker. Only the owner’s explicit choice enables scheduling. The normal `./demo --cloud` command continues to use two local workspaces and simulated compute.

## Check the saved run without an account

```sh
python3 -I -B -S scripts/verify_byoc_web.py
```

The [offline verifier](../scripts/verify_byoc_web.py) compares the browser, tunnel and host records. It checks the operation ledger, recomputes the eight tests, compares the selected and downloaded bytes by digest, checks source hashes and checks both cleanup readings. These files are unsigned observations. They cannot authenticate a cloud account, settle a bill or prove availability.

The recorded UI and worker predate the current release. The verifiers check the SHA-256 of the current files and the pinned [UI](byoc-web-sources.json) and [worker](byoc-worker-sources.json) reverse edits, reconstruct the earlier bytes in memory, and compare those bytes with the original trial manifests. They never overwrite files or execute reconstructed source. The current worker bundle has its own release pin. Passing the archive check does not establish a new native run.

The recorded trial predates the integrated Fleet interface. For the changed browser files the verifier checks the [reverse edits](byoc-web-sources.json) and the current file hashes, then reconstructs the tested files in memory. Each edit replaces a zero-based, half-open range of current lines with its original text. The restored bytes must match the [original manifest](../results/byoc-web/web-sources.txt). The recording establishes what ran with the earlier UI. It does not certify a new live trial of the integrated UI.

## Observed on December 29, 2026

One run, `run_6657609387e64cd99ae723f55f2c927e`, on a single c7i.xlarge. The browser test recorded 14 functional and 11 viewport checks, including a 390 px offline view. The worker recorded 64 Fleet events and 17 successful ledger operations. Three destroy operations needed an additional turn to wait for VM stops. There was one start, with one attempt.

| Stage | Evidence |
| --- | --- |
| Owner linked worker-0 | [Five host checks](../results/byoc-web/host.json) and [eight control checks](../results/byoc-web/configured.json) passed. The [wizard](../results/byoc-web/screenshots/01-consent.png) displayed 4 vCPUs and 7,774 MiB. The owner [submitted a synthetic job](../results/byoc-web/screenshots/03-submit.png). The first VM passed [3/8 tests](../results/byoc-web/screenshots/04-running.png). |
| SSH forward down for 52.350 s | [Mac listener timestamps](../results/byoc-web/tunnel.json) and [HTTP 503](../results/byoc-web/browser.json). The [desktop](../results/byoc-web/screenshots/05-offline.png) and [mobile](../results/byoc-web/screenshots/05-offline-mobile.png) views retained the last known results and disabled actions. |
| Controller stayed live | A separate [management read](../results/byoc-web/during-loss.json) checked the process and its persisted session during the outage. The scheduler recorded denial at a heartbeat age of 8.164804 s and a stale grant at 45.139484 s. The [host trail](../results/byoc-web/web.json) shows one dispatch at both observations and at the reconnect gate. |
| Owner restored dispatch | The [rebuilt link](../results/byoc-web/screenshots/06-stale.png) still showed stale generation 1. At a heartbeat age of 54.675597 s, the owner’s [explicit reconnect](../results/byoc-web/screenshots/07-reconnected.png) advanced the pool to generation 2. The host re-read the same VM, marker and file. |
| Selection and release | Three local Points and two forks led to [6/8 and 8/8 results](../results/byoc-web/screenshots/08-comparison.png). The [download](../results/byoc-web/screenshots/09-download.png) matched candidate-b, SHA-256 `d7aedc448402fc14d024e706dc30f9ae62bbcad2484624cc66a23d6aec89679b`. The job was cancelled after download to release compute, then [unlinked](../results/byoc-web/screenshots/10-unlinked.png). The [second SDK read](../results/byoc-web/inventory.json) found zero machines, Points, writable or frozen disks. |

AWS confirmed [one terminated host](../results/byoc-web/ec2.json). A separate [check by tag and resource ID](../results/byoc-web/recheck.json) found no volumes, interfaces, security group, tagged key pairs or retained address. The 295.549 s launch-to-confirmation window gives an **estimated USD 0.017505 before credits** for EC2, in-use IPv4, encrypted gp3 and added throughput, against a USD 0.20 limit. The final [host sample](../results/byoc-web/transfer.json) reported 3,512,135 transmitted bytes. This counter does not determine billable egress. Eligible credits were checked before and after. Actual transfer charges, taxes and credit allocation await settlement.

[Host sources](../results/byoc-web/sources.txt) · [Browser sources](../results/byoc-web/web-sources.txt) · [Screenshot hashes](../results/byoc-web/screenshots.txt)

## What actually disconnects

```text
Mac                                              dedicated EC2 host
Chrome → 127.0.0.1:8759 → private socket  ═ SSH ═  private socket → Fleet → Virtax 0.1.25
                                                              ↳ local PostgreSQL
```

The browser runs the [same React wizard](../web/src/Cloud.tsx) and [job UI](../web/src/Fleet.tsx). The [loopback bridge](../scripts/byoc_web.py) accepts only the trial owner and fixed requests. Its upstream is one private Unix socket, with no client-specified URL. The host [service](../scripts/byoc_service.py) exposes only a Unix socket. It binds an empty one-server installation to the existing [Fleet scheduler](../server/fleet.py), [placement checks](../server/native_pool.py) and [SDK adapter](../server/native.py). The browser receives neither SSH keys nor the installation proof.

- The worker page sends a pulse every 3 s while its grant is active. Each lease renewal requires a successful SDK read. GET requests alone cannot extend authority. The [host gate](../server/web_pool.py) refuses new dispatches at 8 s without a valid pulse. After 45 s the grant is stale. In-flight work and existing VMs can remain allocated.
- For observation, the trial holds the second dispatch for 12 s after the first VM appears. This artificial interval gives the operator time to cut the link. It is included in the elapsed time. Silence beyond that interval prevents further dispatch independently.
- Closing only the dedicated SSH forwarding process breaks the actual browser-to-worker path. The separate supervision session stays up. This leaves PostgreSQL, Fleet, Virtax and the original guest running. The Mac clocks the gap between confirmed socket removal and the replacement listener. The host separately measures time since the last accepted pulse. The two clocks are never subtracted across machines.
- The current single-worker UI hides cached **Ready** badges as soon as a read or heartbeat detects a lost link. It stops renewing that generation and remembers the interruption across reloads in the same tab. Keep a single owner tab open. The browser guard does not revoke other clients or stop the host. A heartbeat delayed by the worker lock shows **Checking** until the next pulse.
- Rebuilding the tunnel restores read access. If you see **Reconnect required** while the old grant is still current, open **Compute** and choose **Disconnect** or wait for **Stale**. Then choose **Reconnect**. A failed check leaves dispatch blocked. **Reconnect** checks the same installation and worker, VM ownership and boot disk, then re-reads the guest marker, progress, source digest and test results before renewing the grant. The new generation and policy supersede the old ones.
- The job executes two deterministic repair strategies inside real guests. The operator selects one tested file and downloads it. **Cancel job** then releases compute while retaining the selected result in the trial ledger. There is no publication, payment or model call.

## Reproduce only on a disposable, authorized installation

This path creates real VMs, disks and Points. Arrange an independent cost cutoff and teardown before starting. Use a trusted single-user Mac and a dedicated **empty** AWS Linux host with Virtax 0.1.25 installed. Follow the [one-server prerequisites](byoc-native.md#reproduce-on-an-authorized-single-server) through the two read-only checks. Do not run the other trial on this installation. Keep the SDK proof in the protected host process environment. Use an existing verified SSH host identity with agent forwarding off. Neither web service needs public ingress.

1. On the host, from the repository root with Python dependencies and PostgreSQL binaries ready, confirm the installation ID and run the service in a separate session. It requires a fresh `.local/web-trial` directory name and will refuse to overwrite one.

```sh
umask 077
python -B -m scripts.byoc_service --confirm-installation "$RELAY_ONE_SERVER_ID" --worker worker-0
```

2. On the Mac, activate an environment with [the pinned dependencies](../requirements.txt), then run the following from the repository root. Keep cloud credentials out of this environment. Port 8759 is fixed.

```sh
umask 077
mkdir -p .local
mkdir -m 700 .local/byoc-web
npm --prefix web ci
npm --prefix web run build
python -I -B scripts/byoc_web.py
```

3. In a separate terminal on the Mac, set `RELAY_SSH_HOST` to the previously verified SSH destination and `REMOTE_RELAY` to the absolute path of the remote Relay directory. Use a short local path for the Unix socket. Run the forward in the foreground.

```sh
ssh -N -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ExitOnForwardFailure=yes \
  -L "$PWD/.local/byoc-web/link.sock:$REMOTE_RELAY/.local/web-trial/fleet.sock" "$RELAY_SSH_HOST"
```

4. Open [the local console](http://127.0.0.1:8759/). Choose **Add compute → Virtax single server**, inspect the checks, choose **worker-0** and grant native dispatch. Link it. Use **New job** to submit **Duration parser** to that pool. Keep only this tab open and in the foreground.
5. When the first 3/8 result appears, stop only the forwarding process. Observe the offline warning and leave the connection down for over 45 s. Confirm the old listener is gone. If SSH left its socket behind, remove only that inactive trial socket. Reopen the same forward. Under **Compute**, check the stale pool before clicking **Reconnect**. Return to **Fleet** and the same run. Compare candidates, select the passing result and download `duration.py`.
6. Cancel the job, wait for release, disconnect and unlink. Preserve the host’s `.local/web-trial/web.json` if needed. Verify all machine, Point and disk inventories independently. Close the browser, tunnel and both services. Remove only this trial’s resources, including the dedicated host, its storage and network rules. Stopping the UI alone does not stop the host. If a write times out, inspect the original run and provider objects before acting.

For automation, [the Chrome test](../scripts/browser-byoc-native.cjs) takes a fresh output directory. An independent supervisor closes the dedicated tunnel on `cut.request`, confirms listener removal with `cut.done`, rebuilds on `restore.request` and signals `restore.done`. It records tunnel transitions separately. Use a single browser owner. The browser test never provisions AWS.

## Limits

This is a local single-owner experiment. Local OS access to the bridge is privileged. The fixed workspace profile is a trial identity, without production identity management, tenant authentication or an outbound production connector. The UI cannot discover hosts, install Virtax, import unrelated VMs or submit shell commands. One dispatch slot can schedule several separate branch VMs. Losing the browser link is distinct from controller restart, host loss, packet loss across the whole network or shared-storage recovery. The guest marker here is a state consistency check. For the separate anonymous-pipe process continuity test see [Agent Point](agent-point.md).
