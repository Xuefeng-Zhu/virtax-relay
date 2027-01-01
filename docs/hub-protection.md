# P01–P03 · Order protection drills

Use a local Docker engine with the [C02 image pins](../scripts/hub_orders.py) already present. From
the repository root, run the following commands. Replace `all` with `postgres` or `redis` for one drill.

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_protection*.py
.venv-sqlite/bin/python -m scripts.hub_protection all
```

Each drill creates a fresh internal Docker network, containers, storage and credentials. No ports are
published. Only the lab's own container IDs can be killed. Normal exit and exceptions remove the
containers and their volumes. The printed `output/hub-protection-*` directory retains receipts, digests,
recovered rows and a summary. The backup itself is temporary. A failed check exits nonzero.

## PostgreSQL

1. Start independent PostgreSQL 17 processes for the order writer and its named physical standby.
   Both use fsync. The writer requires `synchronous_commit=on` and `FIRST 1 (standby)`. An external
   client issues separate transactions and reads each row and its WAL fence only after COMMIT returns.
   The host fsyncs `confirmed.jsonl` before the fault. It records transaction ID, order, format, state
   and a post-commit LSN. Verify cluster identifiers, sender and receiver timeline, flush and replay.
2. After 100 confirmations, stream WAL to an independent archive with
   [pg_receivewal](https://www.postgresql.org/docs/17/app-pgreceivewal.html) and take a base backup
   without bundled WAL. Record named restore targets at 100 and 103. Use the actual manifest and
   segment size to enumerate the continuous range, verify segment hashes and run
   [pg_verifybackup](https://www.postgresql.org/docs/17/app-pgverifybackup.html).
   Withhold a segment and pass a conflicting timeline to check rejection before recovery.
   Recover two separate read-only copies. Compare every row at each target.
3. Stop the eligible standby. Confirm order 104 remains blocked on `SyncRep` beyond the external
   500 ms observation deadline despite the asynchronous archive receiver. Keep the outcome separate
   in `uncertain.jsonl`. Hard-stop the writer container and verify its exit before promotion.
4. Restart the surviving standby. Before promotion verify its recovery state, system ID, timeline,
   replay position and every confirmed row. Promote with a named replacement standby already required.
   Reconcile orders 1–103 again and inspect 104 separately. Never replay 104 blindly.
5. Submit order 105 before the new synchronous standby exists. Verify the promoted database waits on
   `SyncRep` and the client remains blocked. Provision a fresh standby. Check that the client receives
   success and the new timeline 2 replication evidence covers the post-commit WAL fence.
   Record the first read and poll fresh snapshots for up to 45 seconds before comparing the full ledger.
   In both PostgreSQL 17 and 18 trials that first read sometimes lacked order 105 even after WAL replay.
   Route traffic only after exact reconciliation. Inspect `resync-first-read.json`, `visibility.json`
   and `resync.json` separately. The observation window is a trial timeout, not an availability target.

The guard in [hub_protection.py](../server/hub_protection.py) intentionally rejects multi-timeline
archive inputs until a trusted history chain is available. The lab uses trusted, fixed SQL, and its
LSN check covers the confirmed batch. A real deployment must also enforce the client write policy,
replication identity, independent failure domains, fencing and backup retention.

## Redis

The Redis 7.4 drill uses ordinary `redis-cli` commands without per-write replication extensions. Cache
starts empty after a crash and reloads all 17 status values from a separate synthetic origin.
Persistent enables AOF with `appendfsync always` on both processes. After initial convergence, detach
the replica network, consume an order, update a status, add a session and enqueue more work. Observe
the primary and replica offsets, issue one request without observing a response, and hard-stop the
primary. Promote and restart the survivor to verify its AOF. Compare actual records using
`redis-observer.jsonl`. A separate simulated carrier records both delivery attempts and uses the order
ID to suppress the duplicate effect. See `carrier.jsonl`.

**Persistent Redis can lose recently acknowledged writes.** [Replication is asynchronous](https://redis.io/docs/latest/operate/oss_and_stack/management/replication/).
The measured offset gap includes protocol traffic and is reported as bytes. Missing or stale keys,
queue losses, repeated delivery and the unknown tail after the last sample are separate results.

## Dedicated private hosts

An operator with a separate, approved lab can run the same checks on Ubuntu 26.04 amd64. The lab
provides a trusted `machine.py INDEX 'python3 -'` transport pinned to the assigned SSH keys. It
forwards stdin and enforces its own lifetime. The second line of each private `relayN.ip` file gives
that guest's private IPv4 address. The input directory stays outside the repository.

```sh
.venv-sqlite/bin/python -m scripts.hub_protection_azure --lab "$LAB_DIR" all
.venv-sqlite/bin/python -m scripts.hub_protection_azure --lab "$LAB_DIR" --host-loss postgres
```

The first command uses relay1 for the disposable primary, relay2 for the replica and relay0 for the
client, WAL archive and later synchronous peer. The independent local process fsyncs the receipts.
PG 18 and Redis 8 packages and libraries are extracted privately under `~/relay-pg-trial`. Package
hashes must match across machines. The helper binds only the assigned private addresses on ports
45431, 45433 and 46379. It creates random per-run credentials, installs no system services and
changes no network rules. It interrupts the single disposable Redis replication session and withholds
reauthentication. For crash tests it checks the trial process identity, sends SIGKILL by pidfd and
checks that the process and listener disappeared. Cleanup is scoped to the trial directory and its
owner marker. Check `events.jsonl` and the cleanup section of `summary.json`.

The second command reserves a separate primary on relay3 and uses only relay0 and relay2 as peers.
The standby stays online for this single-VM fault. This variant excludes the simultaneous replication
outage and does not submit order 104. At `request-host-loss.json` an independent operator confirms
the dedicated guest's identity and performs a separately authorized hard stop and deallocation.
This harness has no cloud power or provisioning commands. It waits up to 15 minutes for the operator's
`host-loss.json` containing the exact trial directory name as `trial`, `host` equal to `relay3`,
`state` equal to `PowerState/deallocated`, `skip_shutdown` equal to true and `confirmed_at` in Unix
seconds after the request. It also requires no response from the old database on two separate hosts
before promotion. Keep the independent cloud event for audit. The stopped guest is never accessed
after confirmation. Its test disk remains the operator's responsibility.

## Scope

Local and private-host process drills measure deliberately constructed process failures. A confirmed
Azure VM deallocation tests loss of one guest. It does not establish a physical machine power cut,
independent hardware placement, a regional outage, application idempotency or automatic fencing.
PostgreSQL's checkpoint at 100 is a named database recovery target. Virtax Point validation and full
physical acceptance remain separate [resource and observation checks](hub-lab-resources.md).
