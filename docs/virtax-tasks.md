# Execution for public Next.js tasks

An owner can bind one pre-authorized Virtax allocation to a private, single-task controller. The default for this workflow is **Virtax required**. Without an allocation, Projects offers setup and the API refuses task creation. Relay never creates a machine, picks a replacement worker or retries a guest command locally.

| Entry | Execution | What it demonstrates |
| --- | --- | --- |
| `./demo --cloud --port 8744` | Local sample workspace | Open projects → Set up Virtax shows prerequisites. Sample pools exercise scheduling only. |
| [Private launcher with explicit local development](brief.md) | Mac, locked offline kit and Chrome | Review a public revision and prepare a local draft. No real GitHub App binding. |
| Private launcher composed with an operator lane | Three dedicated offline guests on one authorized worker | A1 original, B1 proposed change and B2 only for an approved repair. One stage per guest, even when a reply is lost. |

The last row is an integration path. This iteration exercised the SDK boundary with a local double and tested the sandboxed Mac builds and Chrome separately. A Linux guest image and a live Virtax cluster were unavailable. Previous native trials cover other workloads.

## Operator setup

A trusted operator supplies a compatible Virtax cluster, reviewed immutable guest image and current authorization. No host keys, guest shell, service addresses or API tokens are collected in the web app. The session is restricted to the Atlas owner on a private loopback controller. These are prototype roles. A shared or exposed service would need separate authentication and tenant isolation.

1. Prepare three distinct running guests with unique boot disks and **only** the boot block device. Place them on the same worker. Do not reuse them across authorizations. Provision the image and enforce resource limits outside Relay. Reserve adequate disk, CPU and memory for offline Next.js and Chrome. No RAM or placement guarantee comes from the Atlas scheduling slot.
2. The image must supply Linux, a non-root `relay` user, a fresh writable `/var/lib/relay`, only loopback networking, isolated temporary storage, Python 3.13, Node 24 and npm under `/usr/bin`, Chrome, Playwright, the pinned Python dependencies and Relay's matching server, scripts and web dependencies including the TypeScript checker. Preload the Linux npm cache in `/opt/relay/cache` for `server/flow_kit/package-lock.json`. No secrets, private mounts, SSH or build-time service dependencies. Validate this image independently. Labels alone cannot attest its contents.
3. Install a fixed operator-owned executable at `/opt/relay/bin/static-check` invoking the installed `server.virtax_guest` module via the isolated Python interpreter. Keep the package and scripts read-only, with the same relative layout as this tree. It only accepts a bounded JSON stream over the SDK. It claims an exclusive consumed marker, validates the snapshot and changed source, installs the reviewed kit offline with scripts disabled, builds a static export and drives Chrome. Loaded repository package scripts and arbitrary commands are outside the protocol. Reserve the marker directory and clear guests only through the operator's own resource process.
4. Apply machine labels `relay-pool`, `relay-slot` (A1, B1 or B2), `relay-image` (image SHA-256), `relay-tenant` (atlas), `relay-grant` (public grant ID, never a bearer secret) and `relay-generation` (decimal string). The externally managed callback must verify the original exclusive reservation, grant, generation, ownership, image, lease and capacity. It returns `ready`, `busy`, `disconnected`, `unsupported` or `revoked`. It must continue to account for consumed slots during the same run. Retain all three guests through review and any separately authorized delivery. Revocation and release invalidate further actions.

Compose the launcher in a trusted Python entry point with an already authorized SDK 0.1.25 client. Names ending in `_id` are nonsecret identifiers. The operator supplies the variables below. This is an integration example, with no installation or credential discovery.

```python
from server import brief_launcher
from server.virtax_lane import Lane

allocation = Lane(
    client, tenant="atlas", pool=pool_id, worker=worker_id,
    generation=grant_generation, grant=grant_id, image=image_sha256,
    machines={"A1": original_id, "B1": proposal_id, "B2": repair_id},
    authorize=check_current_reservation,
)
brief_launcher.main(task_lane=allocation)
```

Use the CLI arguments in [the private launcher guide](brief.md) without `--local-development`. For an independently configured [GitHub App](factory-blueprints.md), pass `github_app=wire` to the same function. Leave this out for ZIP-only work. The one-run terminal confirmation, source-sharing consent, agent pair and fresh ledger are still required. The default demo does not create this binding.

## Owner decisions and evidence

Choose **Projects → Set up Virtax**. When the operator session is ready, link Atlas Linux in Compute for the existing local scheduling lease. Use **Blueprints** to save a Next.js version with browser QA. Choose **New GitHub task** and inspect a trusted public MIT branch. Attach the matching issue if configured. Select the browser version, confirm the worker and sharing boundary, then prepare the plan. Approval and dispatch remain separate. The scope is limited to the existing static Next.js subset with no server routes, external services or Tailwind compiler. Only one editable file may change.

The Mac retains authority, the CLI pair, policy, budget reservations, human decisions, receipts and a local POSIX isolation check on source bytes. Build and browser observations come from the assigned guest in native mode. Guest events bind the worker, allocation, stage and per-attempt nonce to the build and ordered screenshot digests. Review them under **Pinned compute → Guest evidence** and in the export's `evidence.json` report. A stage with an intent and no verified response stays unresolved. Do not restart it automatically.

An unavailable pool blocks dispatch. A changed grant requires a fresh task and approval. A failed or unverifiable check cannot authorize delivery. Approving a result unlocks the local export only. GitHub delivery has its own explicit authorization. These fresh guests do not provide a Point, forked guest memory, migration, recovery from host loss or proof a source worker can drain.
