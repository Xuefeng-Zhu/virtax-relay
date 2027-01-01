# Run a task under a versioned workflow

Start in a fresh extraction with the dependencies in [Run locally](../README.md#run-locally). The following demo runs on loopback. It does not need GitHub access, a model, a VM or a cloud account.

```sh
mkdir -p .local
RELAY_DEMO_RECEIVER="$PWD/.local/mock.sqlite" ./demo --cloud --port 19085
```

1. Open [Relay](http://127.0.0.1:19085/) → **Open projects**. Confirm **Atlas · Owner** and the local simulation label. In **Compute → Add compute**, inspect **Atlas Linux**, select the node, consent to simulated dispatch and link it.
2. In **Blueprints → Bug Fix**, set the deadline to 10 minutes and save v2. Use the version selector to inspect v1. Existing tasks keep their original digest. The four workflow families start with the same supported capabilities. They are independent version histories.
3. Open **Settings → GitHub · repository access → Start from an issue**. Choose **Bug Fix · v2**, link **sample/durations**, and import issue **1**. This target is an isolated SQLite simulation seeded with the pinned vercel/ms revision. The source is still vercel/ms. The issue and optional title describe the exercise. Local replay only tests the bundled duration-parser changes.
4. **Save spec → Approve spec → Run candidates**. Inspect the failing attempts, compare the test results and select the passing B file. **Download PR draft** creates a local ZIP only.
5. **Review destination** checks current authority and shows the exact base, file digest, branch, commit message and PR description. Opt in separately and choose **Create simulated PR**. **Check status** reads the same target. Reload and review the destination again to inspect its receipt. A missing or ambiguous outcome stays under review. Do not resend it.

To use a replay blueprint directly, choose **Use this version**. The project is already selected. Enter a **Requirement** and choose **Create task**. The saved blueprint supplies the compute pool, deadline and repair policy. Review the plan before approving it.

With a **fresh, unused** demo already running, the same path can be driven in Chrome from a second terminal. The output directory must be new.

```sh
node scripts/browser-blueprints.cjs 19085 .local/blueprint-check
./demo --test tests/test_factory_release.py tests/test_github_wire.py tests/test_field_labels.py
./relay verify
```

The browser script verifies the downloaded draft offline before it attempts simulated publication. To repeat that check, run `python3 -BS -m scripts.verify_workstream .local/blueprint-check/draft.zip`. The verifier checks the pinned blueprint, the request or linked issue, and the selected candidate against the recorded approval. It does not contact GitHub.

The script refuses a missing or non-simulated destination. Keep the same database and receiver together for a restart. For a new blank workspace use another extraction. Stop the server with Ctrl-C. The last command separately checks nine historical evidence sets offline.

## Limits and implementation

- The standard task path remains available. A pinned task stores the full, normalized definition plus its SHA-256 in its spec. A later blueprint edit creates a new tenant-scoped version. Switching a task to another supported version requires a revised plan, approval and explicit start. The existing Fleet queue, branches, evidence and selection gates remain authoritative. No custom commands, scripts, YAML or drag-to-skip transitions.
- Replay uses local POSIX work, recorded proposals and fresh tests. Choose Linux or cluster sample capacity, 5/10/15 minutes for the run, two evaluations plus zero or one repair. The deadline gates new work and commits of progress. It does not guarantee immediate process termination. The evaluation count is separate from model spending. An unknown result cannot authorize a retry.
- Browser QA requires the [private Next.js launcher](brief.md) and its [execution target](virtax-tasks.md), eligible reviewed public source, the Linux grant, a pinned coding/QA CLI pair and one allowed repair. This private session needs separate authorization. It can run without GitHub writes. The GitHub App path is an operator integration seam, disabled in stock launches.
- For scoped QA, the browser retains the area and visible row with the step. A numeric assertion compares the complete normalized field label, sign, units and amount. A longer label is a different field. Conflicting instances block a decision. Ordinary prose still supports phrase matching. The browser cannot prove a value it cannot see.

## GitHub App boundary

The [GitHub App permissions guide](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app) describes repository grants. Browsing with an existing read-only CLI does not install an App. The sample role selector is not production identity. Do not expose it to the internet or attach a production write grant.

For an independently authenticated private host integration, the operator supplies a short-lived installation token callback for **one public repository**, and a separate per-mutation authorization callback that checks the authenticated principal and exact plan. Each callback runs outside the guest. The host must provide these callbacks and verify App installation identity. Relay supplies no token minting, installation UI or secret store. Before the existing ASGI lifespan starts, the embedding application can register the adapter on its own task service.

```python
from server.factory_routes import configure_app, webhook_app
from server.github_wire import AppWire

wire = AppWire(repository_id, full_name, installation_id, installation_token, check=authorize_plan)
configure_app(application.state.workstreams, tenant, wire)
events = webhook_app(application.state.workstreams.database, wire, webhook_secret_bytes)
```

Use the existing owner-only native Next.js session and inspect the authorized repository's default branch at the same revision. Link the matching App target at creation. A source mismatch, stale base or revoked grant blocks work. The adapter checks repository identity and ref on reads. Metadata, Contents and Issues read access support inspection. For branch and PR delivery it also needs Contents and Pull requests write access. Without an independent current grant callback the adapter refuses writes. Close the adapter at shutdown.

The separate ASGI handler accepts signed POST /github/events with a configured secret of at least 32 bytes. It verifies the original bytes, deduplicates delivery IDs and restricts revoked or removed installations. Follow [GitHub webhook guidance](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks). No public webhook endpoint is started by the demo. Reauthorization after revocation is deliberately not automated.

A publication is limited to one verified changed source file and one [ready-for-review PR](https://docs.github.com/en/rest/pulls/pulls) per run. Relay commits intent before dispatch. The Git data adapter prepares the tree and commit, creates a fresh ref, checks the observed head and opens the PR. It verifies the sole changed path, file bytes, commit parent, title, description, repository and refs on readback. A partial branch or uncertain reply may need manual review. GitHub's separate API calls are not a transaction. Relay neither merges nor automatically deletes partial remote work. The integration has been exercised with local simulation and stubbed REST responses only.

The bounded stages draw on [Warp's Factory Blueprints](https://www.warp.dev/blog/factory-blueprints-a-new-format-for-defining-software-factories-as-code). This internal format does not load external workflow specifications.
