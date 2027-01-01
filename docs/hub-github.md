# Hub GitHub App access and delivery

## Register one service

Use the service IDs from **Project settings → Set up** and the numeric installation and
repository IDs from the operator. Run these commands in the worker's Python environment,
against the same Hub database as the API. An explicitly attached Cloud ledger also needs
`--attach-cloud-ledger` before the subcommand and an explicit `RELAY_DATABASE_URL`.

```sh
python -m server.hub.source_operator --project PROJECT --actor OWNER --service SERVICE \
  verify --installation INSTALLATION_ID --repository REPOSITORY_ID --jwt-file /private/path/app.jwt
python -m server.hub.source_operator --project PROJECT --actor OWNER --service SERVICE status
```

Supply one short-lived App JWT from the operator's signer in a private, single-link,
regular file owned by the current user with mode `0600`. Use a path without symlinks.
Remove the temporary JWT file after verification. Keep credentials out of the browser,
service configuration, Git and command arguments.

Verification requests a read-only installation token scoped to one private repository and
checks its identity, branch and optional directory. It reads tree metadata for a subdirectory
without downloading blobs. A successful first verification creates a pending request.
Refresh **Service sources** and confirm **Approve access** as the project owner. Reconfirm
after a change of scope, expiry, failed verification or disconnection.

Use **Disconnect** or the following operator command with the latest status version.

```sh
python -m server.hub.source_operator --project PROJECT --actor OWNER --service SERVICE \
  revoke --version VERSION
```

Disconnection fences old operations and stops new provider requests. An in-flight provider
request can still complete. Inspect held operations before taking further action. Deployed
services keep running. Reconnecting cannot authorize a candidate from the prior grant.
Create a new Task for that checkout. A denied initial Base request can be submitted again
for the same SHA after approval. An existing project with a separately administered reader
keeps that path until enrollment. The App-backed reader always requires an active grant.

## Configure the project worker

Supply the operator's callable `app_jwt` to the same project controller that runs the
workspace drivers. It must obtain a fresh short-lived App JWT when called. This example
uses the operator-provided platform, isolated build and model adapters, durable checkout
root, telemetry and integration reader described in the [Hub setup](hub.md).

```python
from server.hub import base
from server.hub.app_source import AppSource
from server.hub.base_build import ProjectBuilder
from server.hub.editors import Editors
from server.hub.github import GitHubDelivery
from server.hub.orchestrator import Controller
from server.hub.sources import Registry
from server.hub_github import BranchTip

registry = Registry(database)
tip = BranchTip(registry.source, registry.read, app_jwt)
checkout = AppSource(registry, base.revision_reader(database), app_jwt)
builder = ProjectBuilder(
    database, checkout.read_base, compiler, service_profile, base_runtime,
    reuse={"cron": "api"},
)
drivers = platform.workspace_drivers(workloads, builder, tip)
edits = Editors(
    database, private_root, source_reader=checkout, sync_reader=read_synced_files,
    model_reader=model_for_task, build=build_candidate, grant_reader=registry,
)
drivers["agent"] = edits
drivers["deliver"] = GitHubDelivery(
    database, registry, edits.candidate_files, app_jwt,
    integration_reader=read_integration_result,
)
controller = Controller(
    database, actor_id, project_id, drivers, worker_id=worker_id,
    telemetry=telemetry, source_jwt=app_jwt,
)
```

Call `tick()` regularly. The background source lane checks once per minute and renews up
to 16 active grants per poll in the last 15 minutes of their one-hour verification window.
An unchanged renewal preserves the grant generation. Expired or revoked access requires
a fresh operator check and owner approval. Without a signer, reverify manually before expiry.

Approve each Git service before requesting a project Base. The primary branch
uses the requested commit. Services on that same branch use the same commit.
An independent branch retains its last published pin until its own refresh. A new
branch starts at its verified tip. Conflicting tips on a new branch require a
fresh verification. Runtime settings, pinned images and managed services are
also bound to the operation. A grant renewal can update the observed tip without
changing an in-flight build. Revocation or a new grant generation invalidates it.

### Connect an isolated Base builder

The [project builder](../server/hub/base_build.py) requires three operator integrations.

1. Supply an isolated compiler with `build(source, commit, files, scope)` and
   read-only `inspect(key)`. The [local OCI compiler](../server/hub_build_local.py)
   accepts the flat Northwind API and Web layouts and audited recipes. Use a single
   writer per OCI layout. Each input is relative to the selected service directory.
   Supply a compiler and artifact store for other workloads. This local compiler
   does not upload images. The optional [registry adapter](hub-build.md#verify-images-through-a-registry)
   verifies the distributed artifacts in a separate runtime cache.
2. Supply `service_profile(catalog, images)` to turn approved service declarations
   and immutable digests into a complete [service revision](../server/hub_build.py).
   Include commands, migrations, dependencies and development-only configuration
   references. Omit `reuse` unless a service explicitly shares another service's
   image. The example requires Cron and API to have the same repository, branch,
   path, commit and build configuration. Each service needs its own grant.
3. Supply `base_runtime.start(op, revision, guard)` and read-only
   `base_runtime.lookup(op, revision)`. Resolve the verified images, check the
   guard before mutations, create one isolated VM, apply the migrations and seed
   synthetic data. Report the operation, environment, generation, machine, verified
   isolation, synthetic data policy and lack of production access. Include TLS and
   health observations with the version and the actual image digest for every
   running service. See the [managed runtime](hub-host.md#managed-development-base). The
   platform captures the Point after these checks.

If the compiler fails before runtime dispatch, the old Base stays recommended.
The worker records a failed build and frees the queue. Automatic tracking skips
the same failed commit with unchanged inputs. A corrected commit, a changed input
or a new explicit initialization can proceed. After dispatch an uncertain result
stays held. Reconciliation inspects the journal, the content-addressed images,
the runtime and the Point. It cannot launch another machine or reissue a capture.

The [opt-in integration test](../tests/hub_base_oci.py) uses local Git repositories,
PostgreSQL, Docker and a disconnected Virtax inventory. It requires the pinned
PostgreSQL and Redis images on the local daemon. Run from the repository root.

```sh
.venv-sqlite/bin/python -B -m pytest -q -s tests/hub_base_oci.py
```

The optional `RELAY_HUB_TEST_GITHUB=1` mode reads only the two Northwind lab
repositories via `gh` and checks their original commits and bytes against the
fixtures. It uses simulated grants. The broken and repaired commits stay local.

The editor reads the commit pinned in the Task's Base. It checks each blob's identity
and size, caps the checkout at 2,048 files and 16 MiB, and limits reads to the selected
directory. It reuses the private checkout on QA retries. Keep the worker isolated and
review the approved model's file access before enabling it.

## Candidate QA evidence

Open **Task → Tests** to compare the planned tests with the observed results. Each
attempt shows its own pre-edit Point, tested service version and seven checks. An absent
check has no result and cannot pass. The [verification step](../server/hub/qa.py) compares
the candidate with one completed QA operation and its audit digest. It checks the
manifest, Task, QA environment, original Point, service, isolation flags and full report.
The API publishes only the check names and boolean results, Point ID, version and status.

Preview creation, worker dispatch, owner acceptance, PR actions and merge builds
recheck this evidence. A change before preview allocation retires the unused destination.
An ambiguous or outdated result blocks approval without consuming a pending review.
Use **Revise plan** to test a new candidate if budget remains. If the repository grant
has changed, follow the reconnection instructions above. Run the Hub migration before
upgrading workers to install the QA lookup indexes.

## Deliver a reviewed candidate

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
  Implement a read-only lookup. For a mergeable open PR the driver reads it twice, on
  either side of a provider refresh. Each call must return the current dependency snapshot.
  The last receipt applies only when both observations identify the same target. A moved
  branch, changed merge tree or dependency update leaves the result pending.
  An unconfigured test reader leaves the status pending. A conflict blocks a positive verdict.
  The token lacks administrative permissions, so required check enforcement remains unverified.

**Task → Delivery** displays the latest audited check for the current open PR, with
the two commits and observation time. Recheck after a dependency, branch or merge change.
Closing the PR or switching to a historical candidate hides the result.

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
candidate's own base commit require separate review. The driver distinguishes a merged PR from
a closed PR using the detail endpoint. The repository owner controls the merge.

## Reconciliation after a missed event

Register the delivery driver with the project controller. Every minute it checks for eligible
open PRs, up to eight per pass. A PR is eligible after five minutes without a Task update and
requires both Tasks and PR access. The controller must run as the owner who accepted that
candidate. It only queues `check_pr` for the confirmed PR. A close leaves the Task available.
An observed merge schedules archive and a Development Base refresh. An optional release build
can also be queued. Production stays unchanged.

For branch tracking, pass `BranchTip(source_reader, grant_reader, app_jwt)` from
[the GitHub adapter](../server/hub_github.py) as the publisher's tip reader. The first two
callbacks take project ID and service ID and return the current authorized source and installation
grant. The reader requests only contents read permission on one private repository.
With a recommended base and Tasks enabled, each minute the controller samples one service
per repository and branch. Previously unseen mainlines queue a clean build. A branch returning
to an older commit can build again after an intervening publication. The controller checks
the current tip before dispatch and publication. A delayed provider read runs separately
from incident handling. Each new Task uses the last successful recommendation.

## Build a merged revision

The Development Base tracks the branch tip. The [release builder](../server/hub/merge_build.py)
reads the confirmed PR's `merge_sha` with a read-only grant, even if the branch has moved.
It replaces only the selected service's image in the current production revision.
For example, rebuilding API leaves Cron on its previous image.

Register the build driver before creating the controller in the worker example above.
Automatic queueing defaults to off. To enable it, configure both drivers as shown.

```python
from server.hub.merge_build import MergeBuild

drivers["build"] = MergeBuild(database, checkout.read_merge, compiler, run_release_regression)
drivers["deliver"] = GitHubDelivery(
    database, registry, edits.candidate_files, app_jwt,
    integration_reader=read_integration_result, build_merged=True,
)
```

Use the same isolated compiler contract as for the Base. Supply
`run_release_regression(op, release, guard)` to exercise the exact proposed revision in
isolation. Check `guard()` before mutations. Return a mapping with these fields.

| Field | Required value |
|---|---|
| `operation_id`, `commit_sha` | `op["id"]` and `op["intent"]["commit_sha"]` |
| `revision_digest` | `server.hub.identity.digest(release)` |
| `repair` | `op["intent"]["repair"]`, including the incident ID and case digest when present, otherwise `None` |
| `passed`, `isolated`, `production_access` | Boolean test result, `True`, `False` respectively |
| `evidence` | 64 lowercase hexadecimal digits identifying the regression evidence |

The project needs a ready production revision, current repository and PR access, and
[release authorization for upgrades](hub.md#release-a-project). A closed release gate
preserves the merge and archive request. Once eligible, the owner can also queue a
build explicitly with the build driver registered and automatic queueing off.

```sh
.venv-sqlite/bin/python -m server.hub.operator --project "$PROJECT" --actor "$OWNER" \
  build-merge --task "$TASK"
```

The command returns `operation_id`, `status` and `commit_sha`. Owners requesting the same
build share an operation. A compiler rejection, failed regression or unchanged image
creates no deployment review. After a confirmed failure, append
`--retry-failed "$FAILED_OPERATION"` to request one new attempt on the same inputs.
Repeating that command returns the same retry. A held operation is ineligible.

A passing change requires separate owner
approval in **Reviews → Deployments**. Check the PR number, merge commit, build ID and
any incident reference. Approval and worker admission both recheck the build receipt,
source access, accepted QA report, incident case and production baseline. Reconcile held
builds against the stored receipt and any compiler artifact before taking further action.

## Repeatable offline checks

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_github.py tests/test_hub_delivery.py tests/test_github_wire.py
.venv-sqlite/bin/python -m pytest -q tests/test_hub_tracking.py tests/test_hub_branch_tip.py
.venv-sqlite/bin/python -m pytest -q tests/test_hub_merge_build.py
```

The test suite uses a temporary PostgreSQL ledger and HTTPX MockTransport. Cases include lost
acknowledgements, a restarted Worker, a replaced head, revoked grants, two base movements, changed
dependencies, read-only closed/merged observations and a second reviewed version. It never contacts
GitHub. Provider-side authorization, branch rules and live PR creation require separate verification.

The [opt-in Docker regression](../tests/hub_merge_oci.py) creates a real local Git merge
and advances the branch again. It uses a simulated GitHub App and PR, temporary PostgreSQL
and the local Docker daemon. It compares the faulty, mainline, candidate and merged images
against Worker v17 with duplicate orders. The final check expects one unapproved review
for the merged image and zero deployments. No image is published.

```sh
.venv-sqlite/bin/python -B -m pytest -q -s tests/hub_merge_oci.py
```

To exercise approval and live traffic on a disposable local Docker network, run

```sh
RELAY_HUB_TEST_CUTOVER=1 .venv-sqlite/bin/python -B -m pytest -q -s tests/hub_merge_oci.py
```

The extended check launches the faulty API, records one compatible order and one
incompatible order, and exercises the Hub approval endpoint with local test identities.
It verifies that a developer cannot approve the release. A test owner approves the
merged image. The gateway loses its reply after committing the switch. The test checks
one switch, a drained old API, the actual running image ID, unchanged non-API containers
and volumes, and one successful shipment after duplicate submission. The existing
incompatible order and Redis dead letter remain for separate compensation review.
Both modes simulate GitHub and use isolated local data. They publish no image
unless the local `RELAY_HUB_TEST_REGISTRY=1` drill is explicitly selected.
