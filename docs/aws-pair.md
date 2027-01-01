# Live move and recovery on two EC2 workers

**December 28, 2026 · Virtax 0.1.25 · us-east-1a.** Relay moved a running coding fixture between workers. A different networked fixture retained its inbound stream. We saw no new acknowledgements on the old outbound stream after placement. In a separate abrupt EC2 stop, a replacement recovered the last shared Point and had to redo one edit.

Run `python3 scripts/verify_pair.py` from the project root to recalculate the findings offline. It checks consistency between the recorded files. These logs are unsigned. The [single-worker trial](aws-trial.md) is separate. All workloads here were synthetic, with no real accounts, credentials or model in the guests.

## 1. Relay controller crash and move

The [HTTP trial](../results/pair/controller.json) ran through the normal Relay API and reconciler. A Linux observer checked the controller PID and executable, opened a pidfd and sent SIGKILL while the first start was running with both machine and disk IDs committed. The replacement controller responded after **524 ms**. PostgreSQL retained its start timestamp. Attempt 3 finished the same operation with the same allocation. The [ledger](../results/pair/ledger.json) shows one machine resource and a successful destroy.

The robust patch passed 8/8 tests on worker-0. The move to worker-1 took **4,155.74 ms** from enqueue to verified completion, including a reconciliation wait. A fresh read matched the branch, generation, machine ID, memory marker, revision, file and tests. A further edit advanced progress on worker-1. This workload had no NIC. The process crash happened during allocation, before the move.

## 2. Independent connection observations

A [separate SDK probe](../scripts/move.py) moved a networked guest in the reverse direction. The clock from SDK request to observed settled placement measured **215.085 ms**, including polling. This measures placement latency. It cannot measure the exact time the guest was paused. The in-memory marker and SHA-256 of a new 65,536-byte boot file matched. Its 50 ms counter advanced from 86 to 191 across observations.

A stationary peer on worker-1 tested private inbound TCP. Two Python observers bound to private EC2 aliases on opposite hosts accepted TCP 28741 from allowlisted test addresses only. Each retained its own clock. Persistent streams stop on a disconnect after their first ACK. Fresh streams open a new socket per request. Stage boundaries are local observer signals and can differ slightly. The [trace](../results/pair/network.json) includes sequence numbers, preceding ACKs, observer-local times, connection IDs and guest observations. The [second observer](../results/pair/observer.json) saved its own log.

| Stream | Before | Moving | After | Interpretation |
| --- | ---: | ---: | ---: | --- |
| Existing private inbound | 60 | 4 | 98 | One connection, consecutive responses, longest gap 82.691 ms |
| New private inbound | 15 | 1 | 26 | 42 distinct successful connections |
| Existing outbound | 85 | 3 | 0 | Last guest ACK 88. No further ACK observed during the 5 s follow-up |
| Fresh outbound to the first listener | 22 | 1 | 0 | Guest reported a timeout |
| Fresh outbound to the other listener | 0 | 0 | 25 | New connections succeeded. Guest snapshot had confirmed ACK 24 |

The first listener became local to the destination worker. The two paths therefore do not establish continuity to a fixed independent internet destination. The initial [setup trace](../results/pair/network-setup.json) lacked an outbound baseline because the observer expected only the primary address. The next trial admitted the actual secondary NAT addresses and required a baseline ACK before moving. IPs in the records use consistent host labels. No public ingress service was provisioned.

**Follow-up with an independent receiver.** A [separate controlled move](egress.md) reproduced the worker-local timeout alongside 295 post-move replies on the existing socket to a third private host. The table above describes the original pair only.

**Keep the source available.** Relay sets `safe_to_drain=false`. [Virtax move semantics](https://docs.virtax.dev/build/move) allow existing outbound connections to depend on the source for up to an hour. We did not measure full drain, resets after the observation window, public ingress, or zero interruption.

## 3. Two distinct source failures

The [failure probe](../scripts/worker_loss.py) used the native SDK directly. A test supervisor created a new VM from a shared Point while Virtax reported the source dead. The controller did not automatically fail over a production run.

| Measured boundary | [Worker service stopped](../results/pair/service.json) | [Abrupt EC2 stop](../results/pair/hard.json) |
| --- | ---: | ---: |
| Capture request to verified shared readiness | 615.69 ms | 617.15 ms |
| Intervention to observed dead, approximately | 30.48 s | 24.20 s |
| Dead observed to restored guest verified | 618.97 ms | 643.55 ms |
| Revisions rewound | 1 | 1 |

Each attempt recorded the capture request and API reply, then polled Point readiness. Local usability was not timed separately. Per [Point semantics](https://docs.virtax.dev/concepts/points#capture-a-point), a source may be able to use a Point before other workers can. A [guest flush](https://docs.virtax.dev/internals/storage#writes-and-flushes) alone cannot establish shared durability.

Both source guests reached revision 2 with the quick patch after saving revision 1. Before intervention and while the source was marked dead, the inventory showed only the revision 1 ready Point. The replacement on worker-0 matched revision 1, including marker, digest and 3/8 tests. A new robust edit then passed 8/8 while worker-1 remained dead. The last reported phase on the original machine still said running. Operators must fence the old generation before allowing external actions.

- After the service restarted the original guest still had its revision 2 quick patch and marker. It coexisted with the replacement. These fixtures had no external effects.
- The second experiment issued an EC2 stop with OS shutdown skipped. From the stop request to verification was about **24.85 s** across host clocks. The replacement passed its new tests before restart was requested. EC2 first returned stopped to our observer after guest verification. The original instance restarted with the same ID and SSH host key and a new boot ID. The old guest read returned `NoSuchMachine` and its status could not be verified.

The surviving host ran control, PostgreSQL and the NVMe target. This design cannot survive loss of that host. Recovery from a Point may roll back work. The experiment gives no HA or zero-loss guarantee.

## Reproduction and cleanup

Use only two explicitly approved disposable Linux workers and a new ledger. Follow [multi-server installation](https://docs.virtax.dev/setup/install/servers) and [native setup](native.md). The [host log](../results/pair/hosts.txt) and [EC2 record](../results/pair/ec2.json) give the measured configuration. Both c7i.2xlarge instances used nested virtualization, KVM API 12, matching headers and an encrypted 80 GiB gp3 disk. SSH used a single operator IPv4 /32 with host keys verified against EC2 console output. Intra-group traffic was private.

1. Put ctl-0 and worker-0 on separate private addresses on host A and worker-1 on B. Add a separate private alias per host for observers. Use each host’s actual default Ethernet NIC. Omit ingress. Virtax refuses an ingress node sharing a worker host in a multi-server topology.
2. On A the Linux NVMe/TCP target served one new 40 GiB loop-backed namespace with a 4096-byte logical sector, two allowed host NQNs and one shared NGUID. Both workers connected to A:4420. Assign non-overlapping fixed stretches 0–20 and 20–40 GiB. Never point the installer at an existing user volume. Pin the installer and release to 0.1.25. Validate with a dry run and check both workers are alive.
3. On A set `RELAY_CLUSTER_ID`, the private local `VIRTAX_API` and the separate operator proof. Start `./demo --native --empty` with the one-restart wrapper in [relay_move.py](../scripts/relay_move.py). Use a fresh private output directory. The trial needs a Linux observer with Python pidfd support. The stock Ubuntu Python supplied it here.
4. Run the probes sequentially. Replace environment variables below with verified private addresses. Include each actual NAT alias. Inspect the inventory between trials.

```sh
# A, with the serving controller's exact PID
python3 scripts/relay_move.py --native --target-worker worker-0 --target-worker worker-1 \
  --controller-pid "$PID" --output controller.json --cleanup
# B, no controller proof
python3 scripts/move.py observe --listener "$B_ALIAS" --control "$A_PRIMARY" \
  --peer "$A_WORKER" --duration 350 --output observer.json
# A, while B observes
.venv/bin/python scripts/move.py --source worker-1 --target worker-0 \
  --listener "$A_ALIAS" --remote-listener "$B_ALIAS" --observer "$B_PRIMARY" \
  --source-alias "$B_NAT" --output network.json
# A, one fresh output/ready pair per incident
.venv/bin/python scripts/worker_loss.py --scenario worker-service \
  --ready-file service.ready --output service.json
```

Only an authorized external operator performs the fault. Wait for the fresh ready record, recheck exactly one matching guest on B and no pending moves, and pre-arm a recovery watchdog. For a service trial stop only the worker service. For the separate host trial use `--scenario host-stop` and a disposable B. Restore B at the rejoin or failure event, retain its original host pin and verify the [final inventory](../results/pair/inventory.json). Normal controller setup here uses the local trusted demo API. No cloud command is bundled into the probes.

Both instances were terminated. Live guests, Points, disks and networks were empty before termination. Tag and original-ID checks found no remaining EC2 volumes or interfaces. The test security group and key pair were deleted. At the recorded AWS rates the two instances through cleanup verification cost approximately **$0.12 before credits**, counting the stopped interval too. Final billing and credit allocation were unavailable. See [rate SKUs, timeline and cleanup](../results/pair/ec2.json) and [tested source hashes](../results/pair/sources.txt). The later scoped operator and agent changes have local coverage only.

To reconstruct the 16 measured source files for the final host-stop experiment, work in a **disposable copy**. Run `patch -p0 -i docs/before-cloud.patch` to restore the pre-preview launcher and API. Then apply `patch -p0 -i results/pair/tested-sources.patch` there and run `shasum -a 256 -c results/pair/sources.txt`. Use separate copies for each historical trial. The earlier service interruption used the same recovery logic before adding the host-stop option and its longer rejoin wait.
