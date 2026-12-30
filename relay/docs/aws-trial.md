# A native Virtax run on one EC2 worker

On December 28, 2026, Relay completed **30 checks across 40 operations** on a fresh EC2 host in `us-east-1a`. Virtax created five machines and two Points. The duration parser and report service were synthetic. The machines, guest process, Point capture, fork, hibernation, wake and restore used the native Virtax API.

[Trial JSON](../results/aws/trial.json) · [Run ledger](../results/aws/run.json) · [Selected Python file](../results/aws/duration.py) · [Host checks](../results/aws/host.txt) · [Resource inventory](../results/aws/inventory.json)

![Native console after cleanup, showing the second restore at progress 2, selected result and held budget](../results/aws/console.png)

The screenshot was taken after guest cleanup and a controller restart. The rows marked **off** still show their final test observations. The restore panel records policy v2 at the time of the restore. The right column shows the later v3.

## Verify the record without an AWS account

Run this from the project root. It uses Python’s standard library and reads the recorded JSON. It makes no network requests and runs no guest code.

```sh
python3 scripts/verify_native.py
```

The verifier checks consistency between the trial and two snapshots. It cannot establish the origin of an unsigned log. The [host record](../results/aws/host.txt) includes SHA-256 hashes of the backend and the evidence collector on the tested machine. The [installer excerpt](../results/aws/installer.txt) records the module build and worker readiness.

## What survived

1. **Memory and disk.** Main passed 3/8 tests. Both forks inherited its in-memory marker, progress 1 and file hash. The partial fix passed 6/8 at progress 2 and the complete fix passed 8/8. All four sibling isolation observations passed. Waking the complete fix retained its machine ID, generation, marker, progress and file hash.
2. **Two restores.** A new VM restored the baseline at progress 1. Another VM restored the partial fix at progress 2 without another edit. The three active branches remained separate. The [five local process restarts](../results/restart.json) preserved the file but changed the marker and reset progress every time.
3. **Authority and effects.** Permission revoked during sleep still blocked a report after wake and after restoring an older Point. Retrying a mock effect from another branch returned the original receipt. One unit was spent. An unknown delivery held the other unit for review, leaving the sibling unable to spend it. The downloaded file matched the selected SHA-256.
4. **Controller restart.** After all 40 operations had finished and all guests were gone, the Relay process received SIGKILL. PostgreSQL stayed running. Restarting the controller produced [the same parsed ledger](../results/aws/run-after.json) and [the same downloaded file hash](../results/aws/restart.json). The separate [local interruption experiment](../results/interruption.json) covers an in-flight delivery. The [later two-worker trial](aws-pair.md) interrupted native creation and tested a stopped host separately.

## Timings for this one run

The trial ran from 22:38:11 to 22:39:09 UTC. Controller time is the operation’s database enqueue-to-finish duration. Client time includes the HTTP calls, saving observations and polling on the same host. Both include validation and SDK process startup. Values are milliseconds in execution order.

| Operation | Controller (ms) | Client (ms) |
| --- | ---: | ---: |
| First OCI start | 8,386.61 | 8,601.48 |
| Capture baseline | 1,750.14 | 1,847.19 |
| Fork partial candidate | 749.29 | 790.28 |
| Fork complete candidate | 784.62 | 801.36 |
| Capture partial fix | 1,510.08 | 1,611.97 |
| Hibernate | 1,550.05 | 1,597.82 |
| Wake | 774.93 | 802.52 |
| Restore baseline | 777.38 | 809.14 |
| Restore partial fix | 747.40 | 816.75 |

There was one first start and one restore of each revision. The public `docker.io/library/python:3.12-slim` tag was used on x86-64. The resolved image digest, initial cache state and image pull time were not independently recorded. These observations cannot establish typical latency or a speedup ratio.

## Reproduction conditions

Provisioning incurs charges. Use an explicitly authorized disposable host and a cleanup deadline. The [EC2 configuration and cleanup summary](../results/aws/ec2.json) omits account IDs, resource IDs, public addresses and credentials.

- A single `c7i.2xlarge` used 8 vCPUs, 16 GiB of memory, an encrypted 80 GiB gp3 root volume and [EC2 nested virtualization](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/amazon-ec2-nested-virtualization.html) enabled at launch. The only inbound security group rule allowed SSH from the operator’s public IPv4 /32. The SSH host key was checked against EC2 console output before connecting.
- Ubuntu 26.04.1 LTS used the `7.0.0-1021-aws` kernel with matching headers, `CONFIG_MAPPING_DIRTY_HELPERS=y`, GCC, DKMS and KVM API 12. Run the [preflight](../scripts/preflight.sh) as an account with KVM access. The default kernel accepted the out-of-tree module but reported an untrusted signature and kernel taint. No signature enforcement setting was changed. A host requiring signed modules needs separate validation.
- The [one-server installer](https://docs.virtax.dev/setup/install/one-server) and cluster release were pinned to 0.1.25. This was a single-node experiment with a 40 GiB file pool. The [documented multi-host AWS deployment](https://docs.virtax.dev/setup/install/aws) uses a different topology. In the single-node template, set SSH to the verified public endpoint, use the primary private NIC address for `at`, both range blocks and the ingress address, and set `outside` to the interface on the default route. Leave at least 20 GiB free beyond the pool. Run the installer dry run before applying.
- Follow [the local-only native procedure](native.md) on the dedicated Linux host. This trial used `10.255.255.251` assigned to the host, a local route via `lo`, an isolated nonsecret installation ID, Python 3.13.12, Virtax SDK 0.1.25 and `./demo --native --empty`. Supply the operator proof separately. Forward only the loopback UI through verified SSH. Keep the control port private.
- Run [the collector](experiments.md) on the same machine with `--native --cleanup` and a new output path. Export the run JSON and selected artifact before teardown. Independently list machines, Points, writable and frozen disks. The [SDK inventory](../results/aws/inventory.json) showed zero of each. Termination and release of the root volume, interface, test security group and key pair were verified. The single worker cannot test cross-worker move or safe source drain.

After this trial the console began hiding the move action for dedicated single-server runs. The API now rejects those requests before the worker can lock a healthy branch. That guard was tested locally. The [historical difference](../results/aws/tested-app.patch) shows the tested API source relative to this release. The recorded JSON was left unchanged.

To reconstruct the 13 measured files from this release, use a **disposable copy** of the project. Run `patch -p0 -i docs/before-cloud.patch` first, then apply `patch -p0 -i results/aws/tested-sources.patch`, then compare the files to the hashes in [host.txt](../results/aws/host.txt). This cumulative patch includes the earlier app-only difference. The original reports and earlier app patch are preserved.
