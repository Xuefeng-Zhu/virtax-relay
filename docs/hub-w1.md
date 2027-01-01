# Relay Software Hub W1

Run from the Relay checkout. Each integration command creates a fresh evidence directory
under `output/`. Keep the directory for subsequent comparisons. The synthetic fixtures have
no remote repository, production routes or payment/shipping integrations.

| Work | Entry | What it proves |
| --- | --- | --- |
| C01 | [Controller compatibility](hub-w1-c01.md) | Replays a common flow on a fresh PostgreSQL ledger and on a reconstructed legacy ledger. |
| C02 | [Order harness](../scripts/hub_orders.py) | Verifies the same input against healthy, incompatible and freshly provisioned application stacks. |
| C03 | [Lab inventory](hub-lab-resources.md) | Checks reservation and observation receipts by resource, with unobserved roles reported explicitly. |
| U00 | [UI runner](../scripts/hub_ui_baseline.py) and [browser assertions](../scripts/browser-hub-baseline.cjs) | Captures application states and browser evidence on disposable ledgers. |

## C02 · Run the local acceptance project

Use Python 3.13, Git, and a running **local** Linux Docker engine with Buildx and
the containerd image store. The first build needs access to the public image registry
and Python package index. Leave DOCKER_HOST unset. No host ports are published.

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_orders.py
.venv-sqlite/bin/python scripts/hub_orders.py
```

The tests exercise the observer assertions, including missing dispatch receipts, mismatched
orders, retries with altered content, clock errors and duplicate seeding. The second command
starts real containers and checks the output. It creates isolated local Git repositories in
the evidence directory for [Web](../examples/hub/northwind/web/) and
[API with Cron](../examples/hub/northwind/api/). Their default branches contain deterministic
initial commits. The [v17 worker lock](../examples/hub/northwind/worker/v17.json) pins Docker
manifest and config digests for arm64 and amd64 image stores. A builder producing an unknown
image ID stops the run. Review the image and its source independently before changing the lock.

Each Northwind environment has a private internal network, ephemeral PostgreSQL and Redis
storage, fresh credentials and a separate HTTP observer container. The observer has no
database credentials. A fourth network serves Atlas Docs as an unrelated control. The harness
compares the following outcomes using Web, PostgreSQL, Redis and the mock carrier's journal.

| Input | API v41 in dev and fresh stacks | API v42 in fault stack |
| --- | --- | --- |
| Express #1105–1120 | v1 payloads, 16 accepted shipments | v2 payloads rejected by Worker v17, 16 dead letters, stale cache retained |
| Same IDs after API restart | No additions or new dispatches | No additions or new dispatches |
| Standard #1121 | Accepted | Accepted, proving the worker and observer are live |

The mock carrier deliberately returns HTTP 503 on the first request per order. The retry
must preserve both the idempotency key and payload and produce exactly one HTTP 200. API
success alone cannot satisfy that check. The harness checks all stacks again after the
last clean replay and releases only its own containers, networks and temporary image tags.
Docker can retain downloaded base images and build cache.

Read `inputs.json` for source commits and image IDs, `revision.json` for the Relay tree,
and `summary.json` for the joint result. Per-environment JSON includes order-level
HTTP and delivery latency in milliseconds, retry counts, page content and datastore state.
The observer's `*-client.jsonl` and `*-receipts.jsonl` use its monotonic clock in
nanoseconds. An incompatible order has null delivery latency. Failed runs may have only
partial journals. Require a successful process exit and a passing summary.

This fixture intentionally injects an application-level format mismatch. Disposable
container networks on a single host do not establish Virtax isolation, capture fidelity,
production latency, crash recovery or remote PostgreSQL durability. Use C03 before those trials.

## U00 · Record and replay the interface

Use the same Python environment as C01, plus Node 24, installed web dependencies and Chrome.
Build locally first. Pass the fresh directory printed by the first run to the second.

```sh
npm --prefix web run build
.venv-sqlite/bin/python -m scripts.hub_ui_baseline
.venv-sqlite/bin/python -m scripts.hub_ui_baseline --compare output/hub-w1-u00-EXAMPLE
```

Inspect `run.json`, `baseline.json` and the named PNGs together. Compare the recorded
entry, URL, navigation, controls, permissions and focus after reload, Back and role changes.
The native connection and run-list flows use real UI with read-only list fixtures. They do
not provision a machine. Screenshots support visual inspection, while the comparison
checks normalized page state. A clean comparison should return no differences.
