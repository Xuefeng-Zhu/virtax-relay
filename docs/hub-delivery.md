# G01–G04 · Candidate delivery and reconciliation

Run these from the repository root. They need Git with `merge-tree --write-tree` and the controller's
Python environment. The harness has no GitHub write client, uses a new temporary bare Git repository
and makes no network requests.

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_delivery.py
.venv-sqlite/bin/python -m scripts.hub_delivery
```

The printed directory contains `summary.json`. The drill assembles a two-file change in a temporary
Git repository. A synthetic PR provider loses its first reply. A newly opened journal locates that PR
and a second accepted version updates it. Two independent target changes invalidate previous test
receipts. Actual Git merge trees are checked against the current dependency in a temporary directory.
An incompatible edit produces a real Git conflict and leaves the candidate branch unchanged. The
example exercises a simulated close and a separate simulated merge observation. It never performs a
GitHub merge or deploys software.

## Integration points

Use [hub_delivery.py](../server/hub_delivery.py) with trusted server-side records.

1. On explicit owner acceptance of a fixed candidate, read the existing acceptance and project grant.
   Persist `binding(candidate, grant)` as the delivery intent in that transaction. This function
   cannot create approval. Its inputs bind actor, membership, service authorization, task, candidate,
   QA report, repository, installation, source directory, target branch and permission generation.
2. Call `apply(store, candidate, approval, grant_reader, transport, files=files)` with the persisted
   binding and the complete mapping of repository-relative paths to bytes in the approved directory.
   A new candidate needs new test evidence and acceptance. A newer base alone goes through integration
   again. Authorization is checked again after reading the provider and before reserving a write.
3. The store implements `reserve`, `confirmed` and `suggest_base`. The local SQLite journal demonstrates
   durable intent and duplicate handling across reopen. Multi-controller production dispatch needs
   the same operations in the authoritative transactional store. An uncertain outcome remains on
   readback even after restart. No blind second create is attempted.
4. A provider implements `lookup(plan)` and `write(plan, files, previous=...)`. Search the exact
   repository and task branch, check target and PR identity, and report the observed tree digest.
   Updates must compare the prior head and preserve files outside the authorized directory.
   `draft` must be false. The local provider implements root-directory updates only.
5. Recompute `integration_target(live)` whenever the base tip, head, prospective tree or dependencies
   change. `merge_check(live, receipt)` keeps the test verdict separate from verified strict required
   checks. No branch protection was established on the private lab repositories.
6. On periodic checks and notifications, `observe(store, source, grant_reader, transport, prior_main)`
   queries current provider state. A changed main tip yields one suggested Development Base refresh
   per project, immutable repository ID and commit. A closed PR leaves its Task intact. Explicit
   abandonment belongs to the Task lifecycle. No production action is implied by this observation.

The local [example provider](../scripts/hub_delivery.py) exercises the adapter contract. Real PR
creation, remote required-check enforcement, production delivery and public network access are
outside this drill.
