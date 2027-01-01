# Why the original outbound socket stopped

**AWS · December 28–29, 2026 UTC · Virtax 0.1.25 · us-east-1a**

The original receiver was bound to an address on the **destination worker**. Moving the guest turned a remote destination into an address on its own host. In a controlled repeat, the guest's connection to that address timed out. Its simultaneous connection to a third private machine kept the same socket and received **295 more application acknowledgements** after placement. The corrected [probe](../scripts/move.py) keeps both paths active during the same move. No Virtax networking changes or host protection exceptions were needed.

## Check the result offline

Run these commands from the repository root. Python 3.11+ needs only its standard library.

```sh
python3 -I -S scripts/verify_egress.py
# Only in a disposable copy, restore the six files as measured before later ledger changes.
patch -p0 -i results/egress/tested-sources.patch
shasum -a 256 -c results/egress/sources.txt
```

The [verifier](../scripts/verify_egress.py) correlates the [guest and placement trace](../results/egress/network.json) with the [independent receiver](../results/egress/witness.json) and [source-side control](../results/egress/observer.json). Each recorder uses its own monotonic clock. The receiver echoes its phase in each reply. The controller signals `after` only once the machine is running on worker-0 and the move has settled. Sequence numbers are application messages. No TCP packet capture was taken.

| Path from moving guest | Before | Moving | After | What the evidence counts |
| --- | ---: | ---: | ---: | --- |
| Existing socket to independent C | 89 | 6 | **295** | Received and validated by guest. ACKs 1–390, one socket, no sequence breaks. |
| New sockets to C | 23 | 1 | **75** | Received and validated by guest. Fresh sockets switched to the new worker's address. |
| Existing socket to worker A | 90 | 2 | **0** | Replies sent by A. Guest stopped at ACK 92 and timed out waiting for 93. |
| New sockets to A | 23 | 1 | 0 | Replies sent by A. Guest reported timeout. |
| New sockets to worker B | 0 | 0 | 76 | Replies sent by B. Guest had confirmed 75 at its last snapshot. |

The last guest snapshot preceded listener shutdown. C logged 393 existing and 100 fresh replies. Only 390 and 99 appear in the guest's history. The four trailing sends stay unconfirmed. All three listeners recorded empty rejection lists.

* **Socket identity.** Both ends saw port 37642 on the existing connection to C. The same per-accept ID and guest marker spanned the move. All 390 guest samples read Linux TCP_INFO state 1 (established). After its first ACK, a persistent stream exits on error. It never silently reconnects. The [loopback regression](../tests/test_move_tcp.py) exercises this failure.
* **Progress.** The move request to settled placement took 310.909 ms including polling. The post-placement observation lasted 15.111 s. Confirmed existing ACKs 96–390 spanned 15.033 s, longer than the 8 s socket timeout. The longest interval between C's existing-socket replies was 90.755 ms. The largest guest ACK interval was 96.137 ms. Both include the probe's 50 ms pacing and scheduling. Neither measures VM downtime.
* **Placement and state.** The guest tick advanced from 89 to 376. Its memory marker and the SHA-256 of its 65,536-byte boot file matched. A stationary guest on B observed 59, 5 and 297 replies on one private inbound socket and 15, 1 and 75 successful new inbound connections across the three phases.
* **Source dependency.** C kept seeing `host-1-ip-2` on the original connection. Fresh connections changed from `host-1-ip-2` to `host-0-ip-3`. Both workers stayed up. [Virtax documents](https://docs.virtax.dev/build/move) that existing outbound flows may use the source for up to one hour. **Keep `safe_to_drain=false`.** This single private-network trial establishes neither safe source shutdown nor uninterrupted public internet traffic.

## What caused the difference?

In the [first two-host trial](aws-pair.md), the last application ACK was 88 and observation ended before the 8 s timeout. Repeating that path alongside C reproduced the stall and captured the timeout. New connections to A failed at the same time that new connections to B and C succeeded. Use an endpoint outside both worker hosts for a service that must remain reachable across moves.

The likely mechanism is Virtax's node-local traffic protection. In the pinned code, [worker addresses](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/network/src/here.rs#L86-L93) include aliases. The [TCP classifier](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/ebpf/src/nodes.rs#L15-L33) treats ACK-bearing packets as potential answers. For a local address, [the host check](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/ebpf/src/machine.rs#L106-L115) allows answers to flows the host opened. This flow was opened by the guest. That decision [precedes forwarding an existing flow back to the old worker](https://github.com/boxd-sh/virtax/blob/b04059eb6d59dd6b3a74f2d1f6763a46e4064843/worker/ebpf/src/machine.rs#L189-L228). The controlled comparison supports this explanation. We did not trace a per-packet drop reason. A timeout alone cannot establish a kernel TCP reset or identify a missing wire ACK.

## Repeat on authorized disposable hosts

1. Use the [two-worker shared-pool setup](aws-pair.md) and [local control prerequisites](native.md). Here A hosted control and worker-0, B ran worker-1, and C was a private-only Python observer outside Virtax. A and B were c7i.xlarge with nested virtualization. C was a t3.micro. The shared 40 GiB namespace was backed by A's test root volume. This network experiment does not test storage failure.
2. Restrict TCP 28741 to the private test group. Keep the operator proof on A. Set `VIRTAX_API` to A's local control IP and `RELAY_CLUSTER_ID` to this installation's identifier. Supply `VIRTAX_API_KEY` from the approved secret source on A only. Use the [measured sources](../results/egress/sources.txt) and the pinned requirements on A. Copy only `scripts/move.py` to B and C. Run each command in a fresh output directory or use fresh output paths.
3. Substitute actual assigned addresses. A has primary control address A0, worker address A1, alias A2 and listener A3. B has primary B0, listener B1 and aliases B2 and B3. C has one private address C0. Include all actual NAT addresses, even when the primary differs. The names here describe roles. The archived IP labels are anonymized.

```sh
# B, wait for "Observer ready".
python3 move.py observe --listener "$B1" --control "$A0" \
  --peer "$A1" --peer "$A2" --peer "$A3" --output observer.json

# C, wait for "Observer ready".
python3 move.py observe --listener "$C0" --control "$A0" \
  --peer "$A1" --peer "$A2" --peer "$A3" --peer "$B0" \
  --peer "$B1" --peer "$B2" --peer "$B3" --output witness.json

# A, from the repository root with VIRTAX_API set to A0.
.venv/bin/python scripts/move.py --source worker-1 --target worker-0 \
  --listener "$A3" --remote-listener "$B1" --observer "$B0" \
  --source-alias "$B2" --source-alias "$B3" --witness "$C0" --output network.json
```

Collect all three files into a new private directory. Run `python3 scripts/verify_egress.py /path/to/directory`. The worker-only mode omits the independent evidence. The probe restricts guest egress to the listener addresses and TCP port. It opens no public port. The test protocol relies on an isolated trusted network and IP allowlists. Use no sensitive payloads. For an unresolved allocation or move, inspect the recorded trial label and settle ownership and placement before cleanup.

## Cleanup and cost

The [initial](../results/egress/before.json) and [final](../results/egress/inventory.json) inventories were empty with both workers alive. The probe removed two guests, two disks and one network. [EC2 verification](../results/egress/ec2.json) recorded three terminated instances, zero remaining trial volumes and interfaces by tag and original ID, and no test security group or key pair. Temporary client keys and the isolated login cache were removed.

Earliest launch through cleanup verification took 376.882 s. At the recorded rates, three instances, two public IPv4 addresses and 172 GiB gp3 cost an estimated **$0.0415 before credits** for that interval. Eligible credit estimates were unchanged on immediate recheck. Final billing, credit application, taxes and any incidental transfer were unavailable.
