# B01–B03 · Northwind builds and revision evidence

Run from the repository root with a local Docker context using the Docker Buildx driver and the
containerd image store. The default uses the two [C02 fixtures](hub-w1.md). The optional GitHub
read requires access to the two dedicated private lab repositories from the existing `gh` session.

```sh
.venv-sqlite/bin/python -m pytest -q tests/test_hub_build.py
.venv-sqlite/bin/python -m scripts.hub_build
.venv-sqlite/bin/python -m scripts.hub_build --github
```

## Source authority

The control plane supplies a fresh trusted installation grant for the project using a
`grant_reader()` callback. [authorize_source](../server/hub_build.py) matches the project, current
installation ID and generation, repository name and numeric ID, exact directory and branch.
A task can have one `write_repo_id`. Call with `repair=True` before preparing a repair. An image-only
service cannot grant repository writes. Recheck both before and after retrieving the pinned tree.

The local [GitHub reader](../server/hub_build_local.py) allows GET on the two lab sources only.
It checks the current numeric repository identity and pull availability, resolves the branch once
and reads the approved directory at that commit. In this drill the installation membership and
revocation are test inputs. The branch contents and identities in GitHub mode are real reads.
The script refuses drift from C02. It does not create a branch, change repository settings or
publish a package.

## Build and storage

`Builder(root).build(source, commit, files, grant_reader)` accepts the complete file map for the
reviewed directory. It owns a dedicated single-writer local OCI image layout. The key includes the
revision, SHA-256 file map digest, authorized source, target architecture, trusted recipe, base image
and exact wheel digests. A change to an uncommitted API file is distinguished from its base commit.

The broker fetches public wheels separately and checks their pinned hashes. The build context
contains only application Python files, allowlisted wheels and a generated recipe. The application
Dockerfile and Git credentials stay outside. Build steps run with networking disabled, using the
local BuildKit driver. Base image resolution and dependency download can contact public registries.
Build results use an unprivileged UID. The broker checks an injected test marker against raw build
output, exported configuration and image layers, then records only phase statuses and the raw log
digest. This tests a specific propagation path and cannot establish that arbitrary user source is
free of sensitive content.

Inspect the printed `output/hub-build-*` directory. The `oci/index.json` references content-verified
Docker schema 2 manifests and blobs in the OCI layout. Each build record binds its inputs to an
image descriptor. A cached read verifies the reference and all blobs again. Docker scratch tags are
removed after export. A failed syntax check leaves a separate `*.failed.json` and no image entry.
This is a local file repository. External registry distribution and production builder isolation
remain unverified.

## Version identity

`northwind_services(images, api_version=41)` maps Web, API, Worker, Cron, PostgreSQL and Redis.
The worker stays at its pinned v17 image. Cron can continue running the previous API image and
settings while the HTTP service changes. `revision(services)` returns a detached, content-addressed
manifest. Changes to a service image, command, versioned configuration references, ordered migrations
or dependency set change its ID. The graph must be complete and acyclic.

`observed_revision(active)` takes one verified source revision per running service. A single desired
revision cannot identify a partial rollout. Retain both the actual combination and each service's
origin. The drill generates `active.json`, `desired.json` and `mixed.json` with a simulated partial
rollout. The runtime controller must supply actual observations for live evidence. Only Web and API
images enter this build store. The other services reference existing pins.
