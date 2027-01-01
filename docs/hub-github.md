# G01–G04 · Hub GitHub App delivery

The opt-in [GitHubDelivery](../server/hub/github.py) driver uses the Hub ledger and the
[GitHub REST adapter](../server/hub_github.py). The HTTP process has no installation token.
A project owner accepts the reviewed candidate and separately selects **Open PR**. The
Runner's `deliver` operation binds both decisions. Checking a PR, worker reconciliation and
integration verdicts have no repository write path.

```python
driver = GitHubDelivery(database, grant_reader, files_reader, app_jwt,
                        integration_reader=integration_reader)
worker = Worker(database, "private-github", {"deliver": driver})
```

* `grant_reader(op)` reads current installation authority from a trusted service. Use the same
  project, service, repository ID, branch, directory and grant generation recorded by the
  [workspace editor](../server/hub/agent.py). The candidate manifest pins this source. A repository
  with the same name and a new ID needs another review. The owner, membership, environment,
  approved QA digest and service version are rechecked before mutations and projection.
* `files_reader(op, candidate)` returns the full immutable mapping of repository-relative paths
  to bytes **inside the authorized directory**. Fetch by candidate digest from controlled storage.
  Never take a browser's file map. The adapter compares its hashes to the manifest and rebuilds
  the approved UTF-8 diff against the original commit or the previous reviewed head. Missing files
  require reviewed deletions. Existing executable modes are preserved. Edited base blobs must fit
  AppWire's 256 KiB read limit. Truncated trees, symlinks and submodules inside the scope, workflow
  edits and out-of-directory changes fail closed.
* `app_jwt()` provides a short-lived GitHub App JWT from the operator's signer. Each operation
  [requests a single repository](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app)
  with Contents and Pull requests permissions. Both are read-only for observation. A dispatch
  requests write permission on both. The token may also have metadata read access. The adapter
  verifies the resulting installation lists exactly that private repository. It uses AppWire's
  fixed GitHub host, API version and redirect policy. Credentials stay out of receipts and files.
* `integration_reader(op, pr)` optionally returns the current dependency snapshot and a trusted
  test receipt with `target` and `passed`. Compute the target with `merge_result(pr, dependencies,
  None)` when the provider has a [test merge commit](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request).
  The driver's second provider read invalidates the verdict if either branch or merge tree changed.
  An unconfigured test reader leaves the status pending. A conflict blocks a positive verdict.
  The token lacks administrative permissions, so required check enforcement remains unverified.

## Recovery boundaries

Use one durable `hub_external_state` entry per project and Task. Reserve before sending Git
objects. Persist the exact commit, parent and tree before changing the branch. This is separate
from committing the final receipt and Task projection together. With a held operation use
`worker.reconcile(project_id, operation_id)`. Reconciliation obtains a read token, requires the
original intent and compares the observed PR to the prepared objects. Missing receipts, an orphan
branch and ambiguous identities need independent review. A timeout never justifies another create.

An accepted revision can advance the same open PR using a commit whose sole parent is the prior
verified head. New and deleted files use the [Git trees API](https://docs.github.com/en/rest/git/trees#create-a-tree).
The driver checks both latest refs before mutations and [requires a fast-forward](https://docs.github.com/en/rest/git/refs#update-a-reference).
GitHub REST does not offer a combined compare-and-set over both refs. Restrict other writers on
Relay branches. A changed target during dispatch requires reconciliation. A tip that has advanced
from the approved base can be examined against a fresh test merge tree. Changes to the approved
candidate's own base commit require separate review. A confirmed merged PR is distinguished from
a closed PR using the detail endpoint. The driver has no merge, deployment, archive or Development
Base update endpoint.

## Repeatable offline checks

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_github.py tests/test_hub_delivery.py tests/test_github_wire.py
```

The test suite uses a temporary PostgreSQL ledger and HTTPX MockTransport. Cases include lost
acknowledgements, a restarted Worker, a replaced head, revoked grants, two base movements, changed
dependencies, read-only closed/merged observations and a second reviewed version. It never contacts
GitHub. Provider-side authorization, branch rules and live PR creation require separate verification.
