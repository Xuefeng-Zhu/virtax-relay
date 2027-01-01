# Northwind lab resources (C03)

The [inventory](../examples/hub/lab-resources.json) lists the scope and minimum reservations for
each live rehearsal. Start from the repository root with no credentials or network access.

```sh
python3 -I -B -S scripts/check_hub_resources.py
python3 -I -B -S scripts/compute_check.py --host
python3 -I -B -S scripts/check_hub_resources.py --require P01
```

The first command reports local OS, device and source file presence and marks live resources `unverified`
until receipts are supplied. The second screens this machine for Linux worker prerequisites.
The third exits 1 if P01 lacks evidence. None of these commands provisions a resource, opens
a network connection, verifies a running VM or authorizes a rehearsal.

## W1 scope

The initial inspection found a Darwin arm64 machine without a KVM device or Virtax host module.
No physical workers, independent observers, remote protection capacity or external test assets
were assigned for this check. Historical [two-worker results](aws-pair.md) describe another
trial. They cannot establish current placement or capacity.

* C02 can prepare separate local [Web](../examples/hub/northwind/web/) and
  [API](../examples/hub/northwind/api/) repositories, the fixed
  [Worker](../examples/hub/northwind/worker/) image and an isolated [Atlas](../examples/hub/atlas/)
  project. Its [observer](../examples/hub/northwind/observer/) exercises client and delivery
  receipts locally. Independent physical placement still needs its own evidence.
* For B02, restrict the builder and registry to the lab project. For H02, bind a lab-only
  certificate to the assigned test subdomain. For G02 and G03, use the API repository for the
  repair scenario. Q03 also needs a separate Web test repository. Limit each Task to one writable
  repository, with explicit authorization, Relay acceptance before PR creation and team merge
  on GitHub. Production release requires separate approval.
* Keep local fixture, UI and contract tests runnable. A missing resource affects only the live
  checks naming it in `checks`. For example, P01 can run without a takeover reservation, P02
  needs continued synchronous protection, and P03 tests Redis independently. A missing registry
  affects B02 and Q03. Read `required_slots_unmet` as required totals and compare with
  `matched_slots` for the available count.

## Review evidence before a live trial

1. Obtain the approved lab allocation and a separate current placement export. Resolve each
   worker and each observer to an independently attested physical host. A new worker name,
   VM ID, address or guest hostname cannot establish a different host. Omit unprovable rows.
   Use the same opaque physical identity on both sides, across all roles and worker aliases.
2. The inventory separates development, simulated primary, protection, continued protection
   and observation onto distinct physical machines. Roles within each group may share a
   machine. This layout uses three simulated production hosts for P02 so the surviving writer
   can still replicate after the original host is lost. P01 needs two. Reserve CPU, memory,
   storage and I/O for each simultaneous workload before counting its slot. Check that WAL
   receivers use independently durable storage. Check base backup and WAL archive independence
   separately. Never count a control database standby as business PostgreSQL protection.
3. Capture a distinct timestamped sample for each required observation channel outside the
   affected hosts. Keep the original ledger and clock evidence accessible during host loss.
   Confirm the client records attempts including timeouts, the sink records retries, and egress
   denials are visible even when the sink receives nothing. Check the point, destination writes
   and replication journals against the tested environment and generation. Recheck after any
   move, loss of visibility or change of reservation. Serialize load and fault tests sharing
   capacity or evidence paths.
4. Verify asset ownership, namespace boundaries, TLS name and validity, required GitHub checks
   and write authorization in the original records. Keep raw identities, endpoints, private keys
   and credentials outside the report. A receipt match checks consistency only. Reviewers must
   verify original provenance, physical identities, sample contents and actual trial outcomes.

## Offline receipt format

Create two private JSON files using the [test fixture](../tests/test_hub_resources.py) as a
format example. Use new evidence from the approved trial. Each document contains these fields.

| Field | Value |
| --- | --- |
| `kind` | `allocation` for the reservation or `observation` for the independent export |
| `scope` | `relay-northwind-lab-v1` |
| `trial_id` | Fresh lab batch identifier, 1–64 lowercase letters, digits or hyphens |
| `issued_at`, `valid_until` | UTC Unix seconds, inclusive start and exclusive expiry |
| `source_sha256` | Digest of the underlying evidence, different for the two documents |
| `resources` | Object keyed by the inventory's role names, such as `primary`, `sync` and `client` |

Each row contains `subject_sha256` and integer `slots`. Hash the opaque physical identity
for a physical role or the scoped asset identity for an asset. Use 64 lowercase hexadecimal
characters for every digest. Count simultaneous full-stack VMs for `dev`, individual reserved
streams for replication, and one unit for each usable asset or channel. Observation rows for
the six channels also need `sample_sha256`, a digest of that channel's own sample. Never
populate these fields from the inventory itself.

```sh
python3 -I -B -S scripts/check_hub_resources.py --trial-id "$TRIAL_ID" \
  --allocation "$ALLOCATION" --observation "$OBSERVATION" --require P01 --require V01
.venv/bin/python -m pytest -q tests/test_hub_resources.py
```

Exit 0 means a report was produced and each explicitly requested check matched. With no
`--require` it only confirms report generation. Exit 1 means at least one requested check
is unverified. Exit 2 means invalid arguments, unreadable input, malformed receipts, a scope
or trial mismatch, or reuse of a single source. No receipt is bundled with the inventory.
