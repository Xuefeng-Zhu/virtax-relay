# Northwind EFI Point and fork acceptance

This opt-in adapter targets a dedicated Virtax 0.1.25 Linux lab. For a fresh
checkout, start with the [archived two-worker trial](hub-repair.md#cross-host-repair-result).
To exercise the adapter locally, install the [Hub prerequisites](hub.md#start-a-local-control-plane)
and run the tests below. The second command checks for lab receipts without
creating an SDK client. Expect exit 1 on a machine without those receipts.

```sh
./demo --test tests/test_hub_virtax.py tests/test_hub_resources.py
.venv/bin/python -B -m scripts.hub_virtax check
```

The tests exercise actual SDK Create request encoding up to a stub transport, an in-memory
inventory, local file markers and serial framing. The first W1 inspection found no eligible
hardware on this Mac. The separate Linux exercise below uses an operator-assigned cluster.
Do not infer worker identity, availability or current production readiness from an earlier run.

## Control-plane boundary

[HubVirtax](../server/hub_virtax.py) accepts a server-owned SDK client, a mutable JSON state per
reservation, a guard, a durable journal and a bounded guest callback. Serialize access across
controllers for the entire operation. Load state again after any journal or transport failure.

* Supply an Intent with operation ID, environment ID, generation, actor, current lease and expected
  source. The guard receives the intent and action and must recheck authorization, the lease,
  generation, source and operator evidence on each call. Return a current Placement or raise.
  Revalidate in the authoritative store when wiring this to the control-plane operation worker.
* The journal receives the intent, event and state. Commit in a transaction before returning.
  Never record the lease. Every SDK mutation is preceded by an intent and followed by the result.
  The [CLI](../scripts/hub_virtax.py) uses an exclusive local lock, atomic JSON replacement and
  fsync on the file and parent directory. Only use that journal on one controller.
* Capture records the original disks, Point ID, source, shared-ready time and source guest
  evidence. Fork takes the exact Point ID and a Unix expiry. It produces a new machine, host
  fingerprint and named writable disk and network IDs. Retain the Point until all references
  are gone. Release and reconcile address the exact environment generation. Reconcile checks
  active clones, reclaims partial or expired clones and resumes interrupted release. Lost create
  replies require exactly one inventory match by owner and role. Missing or duplicate matches
  keep the reservation for operator review. Retire explicitly releases the last retained Point.

## Preparing the authorized lab

1. Use [local control](compute-check.md) in multi-worker mode on the authorized Linux controller.
   Provide the [C03 allocation and observation receipts](hub-lab-resources.md). Independently
   verify each worker-to-physical-host mapping, every network and the operator's control, storage,
   routing, stale connection and egress fences. Never run this drill on production or on data
   containing real credentials. The SDK targets a worker by name and cannot attest physical identity.
2. Prepare a disposable EFI Linux VM with a boot disk and two writable block devices named
   `postgres` and `redis`. Set machine labels `relay-hub=<trial-id>` and
   `hub-role=northwind-source`. Mount the two data disks at `/srv/northwind/postgres`
   and `/srv/northwind/redis`. Create each disk's `data` subdirectory and
   `/var/lib/relay-lab` on the boot filesystem. Disable swap and core dumps.
3. Run the [C02 containers](../scripts/hub_orders.py) with the same private aliases, disposable
   accounts and API v42. Name them `northwind-web`, `northwind-api`, `northwind-worker`,
   `northwind-cron`, `northwind-pg`, `northwind-redis` and `northwind-observer`. Bind the two
   data subdirectories to `/var/lib/postgresql/data` and `/data`, respectively. Persist the Redis
   queue with AOF for the cold control. Configure startup on reboot, leave orders empty and use
   only a synthetic carrier. Exercise requires independent synchronous PostgreSQL protection.
4. Install [the guest probe](../scripts/hub_virtax_guest.py) on the VM. Dedicate ttyS0 to this
   protocol without a login shell. Start `python3 -B hub_virtax_guest.py --northwind-efi-lab`
   at boot after the services, with permission for the guest-local Docker socket. It accepts
   fixed lab actions only. The process generates its random memory challenge key every start.
5. Prepare a private JSON permit with `project` equal to `northwind-lab`, a fresh `trial_id`,
   `cluster_id` matching the local installation, `actor_id`, `source_id`, `source_worker`,
   `source_host` matching the primary physical fingerprint, `valid_until` in UTC epoch seconds
   and `allow` containing the approved commands. For exercise include `target_worker`,
   `target_host` matching the dev fingerprint, `nics` listing **all** source NIC names and
   `fences` listing verified `control`, `storage`, `routes`, `egress`, `old_connections`
   and `synthetic_only` safeguards. Keep the files write-protected from guests. The CLI checks
   consistency and expiration. Its inputs are operator attestations and require independent review.

## Live actions

Only after explicit authorization for this lab, set the four variables below to the trial ID
and private evidence paths. Use one unique trial ID per source. Preserve the directory
`output/hub-virtax-<trial-id>` between commands.

```sh
.venv/bin/python -B -m scripts.hub_virtax capture --trial-id "$TRIAL_ID" \
  --permit "$PERMIT" --allocation "$ALLOCATION" --observation "$OBSERVATION"
.venv/bin/python -B -m scripts.hub_virtax exercise --trial-id "$TRIAL_ID" \
  --permit "$PERMIT" --allocation "$ALLOCATION" --observation "$OBSERVATION"
```

| Stage | Acceptance evidence |
| --- | --- |
| V01 | Capture seeds #1105 and records memory, disk markers, stale cache, rejected message and shared readiness. Every frozen disk must be healthy. Restored memory is checked during exercise. |
| V02 | Before create, check independent physical fingerprints and fences, allocate a fresh unrouted network per NIC, explicitly deny egress, verify all disks and pin the target worker. Create starts the VM immediately. Check the resulting placement, NICs and public ports before any guest mutation. |
| V03 | Exercise reuses the Point or captures once, submits #1106 on the running source, tests a cold EFI boot, then resumes from the Point. Fresh challenges must match on resumed guests and differ on cold boot. Only the isolated resumed guest may detach synchronous replication. Verify the independent sink and egress logs separately. |
| V04 | Hold A and B concurrently and write the same file path, PG row and Redis key. Verify the source is unchanged and B survives deletion of A. Recheck the Point, release B, then retire the Point. |

After interruption use the same command arguments with `cleanup` instead of `exercise` and a
current cleanup permit. It only removes lineages in the journal and leaves the manually prepared
source and its contents intact. Review uncertain creates before releasing their reservations.
A successful guest drill still needs the independent receiver, destination-side write and egress
observations for the whole interval, including retries and existing connections. The CLI leaves
that verdict unverified.

## Dedicated three-zone exercise

The authorized lab used three Ubuntu 26.04 servers. The controller hosted the observer,
synchronous WAL receiver and a fresh 40 GiB loop-backed NVMe/TCP namespace. Workers had
disjoint 20 GiB ranges. The Azure VM identity digests matched the DMI values read over
three independently pinned SSH connections. Each VM was in a different availability zone.
The cloud provider does not expose the underlying hardware serials. This layout has a
single storage target and offers no protection against the loss of its controller disk.

The builder uses only a disposable guest image and new Virtax disks. The Python module
[hub_virtax_lab](../scripts/hub_virtax_lab.py) checks SHA-256 for the pinned installer, manifest,
Python wheel and official Ubuntu image. The storage module on this kernel was provided by
the installed Azure kernel modules. The installer dry run and both worker membership checks
must succeed before loading the guest. [Image preparation](../scripts/hub_virtax_image.sh)
runs in a private Linux mount namespace. The [loader](../scripts/hub_virtax_boot.py) has
no network interface. It checks the new secondary disk serial and size, writes one 32 MiB
chunk at a time and verifies each block by reading it back. Never use a machine containing
unrelated workloads or attach a pre-existing customer disk to this loader.

The two guest profiles have different scope. The systemd profile directly runs the synthetic
programs and has no separate synchronous receiver. The Docker profile loads the pinned Python,
PostgreSQL and Redis images offline, starts seven containers and uses a separate private OCI
witness. Only the witness shares the original source network. External HTTP reads and WAL
traffic traverse its Virtax channel. The receiver runs outside the source VM. Each restored
NIC is on its own network with egress disabled. The witness records only synthetic connection,
schedule and retry canaries. Those checks do not cover every application protocol or destination.

The W1 producer published to Redis before the enclosing PostgreSQL transaction committed.
With synchronous WAL enabled, order 1105 remained queued as the cron counter advanced.
The corrected image applies [committed_producer](../scripts/hub_virtax_install.py) only to
the disposable in-guest copy of cron.py. The original fixture stays unchanged. This moves
publication after successful commit. A crash between commit and publication still needs an
outbox or equivalent reconciliation before production use.

## What the January 1 lab established

The private experiment used the adapter at `f543c17` with SHA-256
`2ec008b33b22dc6bd07107136c8ea89e0654c2fe61c52ad2389d9580e7ce085e`.
The later controller hook in `bd9ef18` was tested locally and was not deployed in this
trial. The run began with a dirty working tree at `38bd93e`. Per-file hashes of the
actual lab deployment and local scripts, the original events and test results are in
`output/hub-virtax-live-t3hQhUfj/` on the operator workstation. Times below are UTC.

* The systemd run created a shared-ready Point in 8.88 s. The cold boot retained all
  three disks and failed the memory challenge as expected. Three online copies on the
  second worker retained the resident state, the old cache and backlog for order 1105.
  Only the source accepted 1106. Two copies wrote different values to the same path,
  probe table row and Redis key. A third and the source kept the original values.
  Dropped create and remove replies were reconciled. No extra resources remained after
  retiring the Point. The systemd guest had no synchronous replica. See
  `ledger-systemd.json` for the events, including a first cold boot that exceeded the old
  console buffer limit. The successful retry used separate stream and line limits.
* The Docker run used API v42, Worker v17, PostgreSQL 17 and AOF Redis. In the W1 image,
  the independent client read 1105 as queued at cron ticks 382 and 655. See
  `race-evidence.txt` and `queue.diff`. The original raw image SHA-256 starts with
  `3e1993a796f0`. The one with the transaction ordering change starts with
  `8d1b6286d7da`. The images also differ in generated filesystem metadata. Both used
  a private synchronous WAL stream. The corrected run confirmed 1105 as incompatible,
  the expected business incident, and captured the first three-disk Point in 21.57 s.
* During the next order the storage engine reported no free segment for a checkpoint.
  The first worker showed about 16.4 GB allocated out of its 21.47 GB range. The SDK
  reported a pool-wide reserve of 10 GiB. Nominal unallocated bytes did not establish
  writable headroom. The WAL receiver was reconnected during diagnosis. After the
  previous test's unused storage was released, the external client observed 1106 queued.
  The full guest health check still failed. The original timeout remains unconfirmed.
  See `storage-pressure.txt` and `ledger-pressure.json`. This batch ended with the
  original source retained. A [later protected trial](hub-performance.md#protected-northwind-measurements)
  used a separate template copy on the other worker.

The remaining measurement used the existing degraded source. A client on the controller
read the private Web endpoint via the witness, at five planned requests per second.
Each run lasted 60 seconds. There were no retries. Both runs received all 300 replies
within the three-second deadline. The request path includes the private SDK channel.
These numbers do not establish healthy-load Q02 acceptance.

| Measure | Baseline | Ten-second rolling |
| --- | ---: | ---: |
| First-attempt GET P99 | 27 ms | 520 ms |
| Timeouts | 0/300 | 0/300 |
| Ready scheduled Points | disabled | 4/6 |
| Longest gap between planned-window boundaries and captures | — | 29.987 s |
| Slowest shared readiness | — | 2.352 s |
| Largest observed reply gap spanning a capture | — | 1.007 s |
| Pool usage change over the interval | 0 bytes | +1,543,503,872 bytes |

P99 increased 1,825.93%. Coverage was 66.67%. Both miss the targets. The last two
slots stayed in the denominator. The collector skips an overdue slot or a worker above
12,500,000,000 used bytes. It did not persist which skip condition fired for each slot.
The raw measurements are `incident-baseline.json`, `incident-rolling.json` and
`incident-rolling-ledger.json`. The short sample omits alert and peak runs,
simultaneous protected forks and full independent destination audits.

Replaying the raw first attempts also shows an arrival mismatch. The baseline had
five sends in each second. Rolling seconds 0, 1, 20 and 21 had 2, 8, 4 and 6 sends.
The first requests issued after each of the four capture API replies took 830, 520,
685 and 550 ms. Their baseline IDs took 21, 16, 19 and 16 ms. The first Point stayed
retained, so the longest delay occurred even without its deletion. These observations
cannot distinguish the guest, storage or the observer path. See the
[optional paired observer](hub-performance.md#separate-http-and-tunnel-timing).

## Planning on a private development base

Use [the development drill](../scripts/hub_virtax_development.py) only in a reserved
Docker EFI lab with the two original incident cuts and their stopped machines.
The drill checks both journals, the builder, the image transfer receipt and the
five pinned Northwind inputs. It needs the Hub dependencies and bundled PostgreSQL
on the controller. Run the module from the private Docker fixture directory.
Each invocation starts a new private PostgreSQL ledger and calls the FastAPI app
in process. It creates no public listener, GitHub installation or repository grant.

```sh
python -m scripts.hub_virtax_development plan worker-1
python -m scripts.hub_virtax_development crash worker-1
python -m scripts.hub_virtax_development resume worker-1
```

The source worker argument applies to a fresh copy of the clean EFI image. The
driver creates two blank data disks and a private network without egress. It
checks seven running containers and an empty orders table before seeding order
1105. It deliberately preserves the incompatible order, pending Redis entry and
dead letter. All credentials and data are synthetic. There is no WAL receiver.

Ten simultaneous requests from the developer use the same Task version and
idempotency key. The worker restores the published Base on the other host and
records a checkpoint before read-only exploration. The `plan` mode loses the reply
after the journal commit. In `crash` mode a separate Python worker exits at that
point. The controller waits for the actual lease to expire. Reconciliation checks
the guest challenge and journal without dispatching a second create. One active
VM must match both the Hub register and the provider. A controlled write changes
the Task's boot file, PostgreSQL and Redis. All three values must still match
the original sample on the Base.

The January 1, 2027 run used a pair of Xeon 8573C workers. The first trial ran
at `48d49c4`, the process exit trial at `6e06b2a`. Both went from three stopped
machines to one running Base, then one additional Task. The same VM and Point
sets survived reconciliation. Each trial returned to 14 disks, three stopped
machines, two incident Points, one network and zero public ports. The local
evidence directory is `output/hub-placement-46kGWD9F/`. These results concern
the pinned synthetic fixture. The v42/v43 branch selection was tested locally.
They do not establish compatibility between different CPU models, a production
fork, repository checkout or a seven-day restore.

The third trial at `6e06b2a` used `resume`. The Hub captured the edited Task on
worker-0 and released its VM before restoring a new VM on worker-1 from the
sealed Point. The environment ID and plan review survived. A fresh read
confirmed the same memory challenge response and the edited file, order row,
probe row and Redis value. The Base stayed unchanged. The controller journal
recorded 6.245 seconds from suspend dispatch to completion and 5.249 seconds
from resume dispatch to completion. The independent readback finished another
2.114 seconds later. These are individual observations. The trial did not
measure a production latency distribution or synchronize a new Git revision.

Cleanup checks the batch and operation labels against creation records and
refuses to delete an original resource. If interrupted, inspect the batch ledger
and compare it with the live inventory. Use the module's `cleanup BATCH` mode
only for that open trial under the same placement. Stop on ambiguous ownership.

## Task and shared Preview archives

Run the [archive drill](../scripts/hub_virtax_archive.py) under the same
reservation. Allow four simultaneous guests on two workers. The Base and Task
start on opposite hosts. QA and Preview each fork the original pre-edit Point,
apply the synthetic marker and verify the guest memory challenge. QA submits
order 1106 through the guest web service and checks PostgreSQL and Redis.
Two members resolve the same Preview through the private Hub. The first writes
a distinct marker, the second submits order 1106, and both changes remain
confined to the Preview. The order intentionally goes to the dead-letter queue.

```sh
python -m scripts.hub_virtax_development archive worker-1
```

On January 1, 2027, revision `9ae0879` ran this flow on the two 8573C workers.
Abandoning the Task sealed two distinct Points before either original VM was
released. The restore requests were submitted twice with matching keys. Each
worker lost its reply after completing a real allocation. A replacement worker
reconciled the inventory. Each environment had exactly one new VM on the
opposite host. The Task retained marker `a` and order 1105. The Preview retained
marker `b` and both orders. The Base remained unchanged. From dispatch to
binding, the Task took 5.736 seconds and the Preview took 12.895 seconds.
Final readback completed 24.986 seconds after both originals were released.
The batch returned to the original inventory in 170.044 seconds overall.
See `output/hub-archive-HQBa631y/ledger.log` and `archive-live.log`.

The candidate was a marker on the pinned image. No source was built, browser
opened or external Preview published. The ledger recorded a seven-day period.
This drill restored immediately and removed its own temporary copies. G05
also uses controlled-clock tests for the 167-hour and 168-hour checks. Q01
still requires observations across seven actual days. Expired Points can be
reclaimed by the controller when configured with a trusted `point_remover`.
It schedules one background pass at a time with at least 60 seconds between
starts. Without the remover the controller issues no deletion requests.

## Incident preservation and UTC verification windows

The retained state comprises two cuts of **one incident**. Development Task and shared
preview retention (Q01) remain unverified. The first cut predates the unconfirmed 1106
and the second was captured while the source reported 1106 queued after storage pressure. Each Point includes
memory and three separately frozen disks. Verification checks the local journal against
the provider inventory. It cannot prove a successful guest-level restore.

| Cut | Captured on 2027-01-01 | 167-hour review on 2027-01-08 | 168-hour expiry on 2027-01-08 |
| --- | --- | --- | --- |
| Before 1106 | 10:05:13.298225 | 09:05:13.298225 | 10:05:13.298225 |
| Queued 1106 | 10:14:27.659238 | 09:14:27.659238 | 10:14:27.659238 |

For a joint in-window review, start early enough to complete storage verification before
09:14 UTC on January 8. Run the incident check between 09:15 and 10:05 UTC.
Use the updated checker on the authorized controller. It validates both Points and
six distinct frozen disks before reporting either result. It uses one UTC observation
time and computes each deadline from the provider creation time plus 604,800 seconds.
Keep both output lines and the exit status. At the first deadline expect
`original` expired and `incident` retained. At the second deadline expect both
expired. Either expiry fails the command. Missing lines indicate incomplete checks
and cannot establish expiry. The [boundary tests](../tests/test_hub_incident_retention.py)
use a simulated clock. The check does not erase either Point. Review outstanding
references and authorize disposal separately. No future run or cleanup is scheduled.
The first operational lease ended at 11:18:32 UTC on January 1. The later short
reservation left the Point deadlines unchanged.

The stop journal and provider inventory agreed on both Points, all six frozen disks,
zero running guests and zero public ports. The independent WAL receiver exited with
status 1 after the source stopped. Its last segment remained incomplete with a
`.partial` suffix. Preserve the segment for diagnosis. This run did not establish a
recoverable independent backup.

The first detach completed at 10:18:57 UTC. At 10:22:05 UTC the controller rebuilt the
existing private mapping with both workers disabled and zero connected initiators.
No guest started. The second detach completed at 10:23:12 UTC. The final readback at
10:23:19 UTC found no mapped loop or target listener. The two receipts matched for
inode, identifiers and all 42,949,672,960 bytes. The SHA-256 was
`e42aa881ae2cc19edb5ef80f1928a93c07e9ea813edaab48cfa3fbe8890923eb`.
See `shutdown.txt`. The remount test read the file with no application writes. It did
not enforce hardware write protection or exercise a VM reboot.

## Restoring the retained Docker cuts

The second Azure reservation on January 1 used the same three hosts across three
zones. The fourth host stayed deallocated. All times are UTC. Local evidence is in
`output/hub-azure-resume-vsUnyZ2g/`. The original two guest IDs, disk identities and
private network were verified before restarting them. The console reported all seven
services running with synchronous WAL streaming. The client still saw 1105 incompatible
and 1106 queued. The earlier timeout remains unconfirmed.

* [Two independent copies](../scripts/hub_virtax_pair.py) restored the first cut in
  13.478 and 7.756 seconds. They matched on two fresh memory challenges. Each kept
  order 1105, the dead letter and the stale Redis value `pending`. Both copies
  detached from synchronous replication after comparison. The writer remained
  protected. Six probes from the copies produced zero witness deliveries and the
  writer's three control deliveries succeeded. Peak concurrency was four guests.
* The [pressure measurements](hub-performance.md#retained-incident-diagnostics) left
  both cuts intact. The writer and witness then stopped. The receiver exited with
  code 0 and an incomplete WAL segment. No backup recovery claim follows.
* [Quarantine](../scripts/hub_virtax_quarantine.py) restored the two cuts separately
  while the original guests were stopped. It issued only status, health and read
  requests to a copy. On the second trial, the first copy reported ready after
  8.465 seconds, returned healthy and showed one order. The later cut reported ready
  after 9.006 seconds but returned neither health nor a sample. Health also failed
  on its first trial. The order count on that copy is **unknown**. No data was repaired.
* Neither legacy journal included the original memory challenge. Agreement between two
  copies cannot prove equality to the original process. Neither quarantine result
  authorized investigation. TTL and clock changes were unverified. The new
  [runtime probe](../scripts/hub_virtax_guest.py) was tested locally after the trial.
  An old captured image cannot acquire that capability from the controller.

The final inventory matched the initial three stopped machines, 14 disks, two
Points, one private network and zero public ports. Both worker stacks and the
controller were disabled before detaching storage. The updated full-disk digest is
in `storage-stop.log`. By 17:05:38 all four hosts were deallocated. The provider
confirmed this again at 17:05:50. The live run did not exercise the later changes
to reservation-specific journals.

## Fresh incident diagnosis

Use the same reserved [private EFI lab](#planning-on-a-private-development-base) and offline
image tools as [refund QA](hub-refund.md#cross-host-refund-qa). The installation step updates
only the guest probe in a new disk copy. The original template and legacy Points stay untouched.

```sh
python -m scripts.hub_virtax_development diagnose worker-1
```

The [driver](../scripts/hub_virtax_diagnosis.py) starts Northwind on an isolated worker,
registers that synthetic guest in a fresh project's production slot and injects a process-exit
signal. The existing monitor creates an incident, queues an additional capture and pins the
Point. Its investigation job reserves the other worker. The controller checks the source and
copy networks and verifies that the two VMs and the frozen Point have nine distinct disks.
Each VM has one private network with no peers, public ports or egress.

The guest answers a fresh memory challenge and reads disk markers, order states, dead letters,
the cache, Redis PTTL, wall time and five mounted source files. The driver samples the source
before capture, after capture and again during investigation. The control plane checks the guest
observations against each other and the pinned file digests before projecting the report.
The original and duplicate must agree on the mismatch. Tests also change a single side,
remove a clock or TTL reading, change the queue, damage an identity or expose a NIC. These
cases produce no usable report. A measured difference between the first source TTL and the
copy TTL is reported as changed. Repeated checks on the quiet source allow a remaining TTL
to decrease. A renewal that increases the remaining time, adding or removing an expiry,
or a missing key blocks the report. These observations cannot identify
a write that shortens an existing TTL. The countdown and renewal cases ran locally.

On January 1, 2027, batch `1736d5f581b930e3b9cf6dc4` at `8fead57` ran on two Xeon 8573C
workers with an independent controller. The source ran on `worker-1` and its copy on
`worker-0`. Order 1105 was `incompatible` in PostgreSQL and `pending` in Redis, with one
dead letter on both sides. Both `dead` and `status` reported PTTL −1 on each side. The keys
had no expiry. A separate controlled test covers changing TTLs. The guest clock advanced by
7.039 seconds from the first source observation to the copy observation.

| Controller interval | Elapsed |
|---|---:|
| Capture dispatch through confirmation and source check | 21.114 s |
| Investigation dispatch to VM binding | 11.916 s |
| Investigation dispatch through verified report | 14.648 s |
| Full trial through initial inventory restoration | 123.336 s |

These intervals overlap. The first one includes waiting for the Point to become ready.
It does not measure service pause. This isolated case used synthetic credentials, an injected
signal, a quiet source without synchronous replication and no external sessions. It did not
exercise automatic fault detection, takeover or restoration of the legacy Points. The observed
timings do not establish a production performance threshold. Local evidence in
`output/hub-guestqa-NPyhcN32/` includes `diagnosis1.log`, `diagnostic-receipt.log`,
`verify_diagnosis.py`, `diagnosis.json` and `audit.log`.

## Request isolation across workers

The [three-stage drill](../scripts/hub_virtax_phases.py) used a fresh private OCI
source and a separate witness. The source established a connection before sending
the request. The witness held its reply until the waiting cut was complete. A periodic
thread was already running at each capture. Every copy resumed on an empty private
network with outbound access disabled. Each copy attempted delivery on the inherited
socket, a fresh retry and a scheduled tick. Only one copy existed at a time.

| Cut | Capture to readable state | Cumulative witness requests | Copy deliveries |
| --- | ---: | ---: | ---: |
| Before sending | 2.898 s | 0 | 0 |
| Waiting for reply | 1.477 s | 1 | 0 |
| After reading reply | 1.659 s | 1 | 0 |

All three copies returned the same process marker as the source. The source then
made three successful control deliveries. The initial private witness request and
the controls accounted for all four receipts. See `forward.log` and `phase-audit.log`.
The [carrier replay tests](hub-incidents.md#using-the-tools-from-a-trusted-repair-policy)
used a separate local fixture.

Placement was directional. The first attempt from worker-1 (Xeon Platinum 8370C)
to worker-0 (8573C) failed before the copy ran. The worker rejected MSR 0x48.
The retry used worker-0 as source and worker-1 as target, matching the successful EFI
direction. Both batches restored the original inventory. Check a disposable Point in
each intended direction after host reallocation. These two observations cannot
establish compatibility for a CPU family, VM SKU or future allocation. The small
idle-lab drill requires 6 GiB of headroom on each worker. The rolling EFI sampler
retains its own high-water mark.

## Resuming the retained private lab

Use only with renewed authorization for the same three servers, storage and trial. The
provider owner handles VM allocation and deallocation. The controller's private lab
directory is `/home/relaylab/relay-lab`. The controller keeps the pinned SSH
identities and private `operator` key, limited to the controller's private source address,
and the installer-managed `.virtax-state/` in the restricted lab root. The original layout
is `relay-layout.json`. The guest experiment uses `docker/relay-layout.json` and
`docker/placement.json`. Its journals live in `docker/exercise/` and
`docker/incident-measurement/journal/`. Keep these on the OS disk. Keep Azure operator
access separate. No secret or host address belongs in a report or source control.

1. Re-establish operator access with verified host identities. Check the three zone and VM
   digests in the private assignment against current control-plane observations and DMI
   values. Check private addresses and worker names. If they changed, stop and review the
   cluster configuration before attaching storage. Do not rerun the installer to initialize
   an empty pool.
2. Renew only the operational reservation deadline in the controller and Docker layouts,
   after verifying authorization. Leave retention deadlines in the exercise journal intact.
   Ensure the two worker services on each worker are still stopped. Use the controller
   lab root as the current directory. Add the lab's `bin` and `.env/bin` directories to
   the front of the operator's PATH. Run `sudo -n python3 -m scripts.hub_virtax_quiesce resume`
   only for the original, unlinked backing file with its exclusive quiesce receipt. The
   helper compares file size, inode and full SHA-256 before rebuilding the same namespace,
   host allowlist and restricted private endpoint. A reused loop number is unnecessary.
   Verify with `sudo -n python3 -m scripts.hub_virtax_lab verify`.
3. Start `virtax-control.service` on the controller, then `virtax-storage.service` and
   `virtax-worker.service` on both workers. Leave `virtax-console.service` stopped. Keep
   public ingress disabled. In the private Docker trial directory run
   `.env/bin/python -m scripts.hub_virtax_resume incident-check` to verify two ready workers,
   stopped source inventory and both retained Points. This reads the original experiment and
   rolling journals, checks all six frozen disks, and does not start any machine.
   The separate `hold` and `restore` paths require a successful A/B development trial.
   Never use those commands to convert these incident cuts into Task evidence.
4. For a separately authorized cold restart, run `scripts.hub_virtax_wake check` with
   the lab Python module runner. Its `start --temporary-exclude-worker-1` action
   briefly excludes the second worker from scheduling and restores its prior placement.
   Confirm the private WAL receiver and source controls before a pair exercise. A
   completed prior reservation must have expired. Interrupted starts require review.
   For an idle cluster use `scripts.hub_virtax_quarantine exercise` or
   `scripts.hub_virtax_phases exercise` independently. Each verifies original
   inventory and records its own allocations. Review uncertain receipts before cleanup.
5. If guests are still running during shutdown use
   `.env/bin/python -m scripts.hub_virtax_resume incident-stop` from the Docker trial
   directory. Ensure the receiver has exited, then run the incident check again.
   Stop and disable the worker and storage services on both workers, followed by the
   controller services. Disable automatic startup to prevent a restart against an absent
   NVMe target. Confirm there are no active target connections.
6. From the controller lab root run `sudo -n python3 -m scripts.hub_virtax_quiesce quiesce`.
   Confirm the working link and loop mapping are absent and the new receipt is durable.
   Only then may the operator deallocate the assigned VMs. Retain the backing file, original
   labels and journal until the retention owner approves disposal. An immediate remount test
   cannot establish seven days of retention.
