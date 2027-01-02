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

### Build for the Virtax guest

The default target follows the Docker server. The Virtax guest image boots x86-64 EFI.
On an ARM development machine, use a local builder that can run AMD64 binaries and select
`Builder(build_root, platform="linux/amd64")`. For the fixture run use

```sh
.venv-sqlite/bin/python -B -m scripts.hub_build --platform linux/amd64
```

The target selects the API binary wheel and the v17 worker reference. The compiler builds Web,
API and its patch. Check `summary.json` for the target and the three build keys. The worker
reference alone does not install the worker in a guest. Local repair and refund drills use the
native Docker target and require a separate native build when the architectures differ.

The compiler, registry adapter and Docker importer compare the OS and architecture inside
the hashed image configuration with the expected target. An image for the wrong target
cannot be reused from the build cache or admitted to the runtime index.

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
This default store is local. Production builder isolation and external distribution remain unverified.

## Verify images through a registry

For a private [Distribution](https://github.com/opencontainers/distribution-spec/blob/main/spec.md)
endpoint, pass a [RegistryBuilder](../server/hub_registry.py) to the
[Base or merge builder](hub-github.md#connect-an-isolated-base-builder).
The operator supplies a verified HTTPS origin without a path, a project ID and
a callback returning a current Basic or Bearer authorization header. Scope the
credential to the project's repositories. Use a separate, private, single-writer
runtime cache. Keep the authorization callback out of the build and guest.

```python
from server.hub_build_local import Builder
from server.hub_registry import Registry, RegistryBuilder

images = Registry(origin, project_id, registry_authorization, ca_file=trusted_ca)
compiler = RegistryBuilder(Builder(build_root), images, runtime_cache)
```

The worker writes to `relay/<project_id>/<service>` by digest. It checks the
operation and source grant before each write, sends missing blobs first and
publishes the manifest last. The registry must support same-origin upload
locations, direct reads without redirects and HEAD with digest and length.
After a lost PUT reply the worker checks the digest without repeating the PUT.
Every successful build and lookup reads the manifest and each blob back into
the runtime cache. A missing or changed remote layer blocks admission even
when the local compiler still has a copy. This profile accepts single-platform
images up to 1 GiB total, 128 layers and 256 MiB per blob. Preserve both
the original build record and the registry content for the release lifetime.

The [local drill](../tests/hub_registry_oci.py) requires OpenSSL, `htpasswd`
with bcrypt support, and the exact local Registry image below. It creates a
temporary authenticated TLS listener on IPv4 loopback, using a disposable CA.
It checks a wrong password, a lost manifest reply and a repeated build with
zero additional registry writes. Each test removes its container and test data.

```sh
docker pull registry@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586
RELAY_HUB_TEST_REGISTRY=1 RELAY_HUB_TEST_CUTOVER=1 RELAY_HUB_TEST_IMPACT=1 \
  .venv-sqlite/bin/python -B -m pytest -q -s tests/hub_registry_oci.py tests/hub_base_oci.py tests/hub_merge_oci.py
```

The optional GitHub read flag applies only to the Base drill. The merge drill
uses local Git and simulated App and PR responses. A private local registry
does not test an external provider's authorization or retention policies.

With the same registry prerequisites and AMD64 execution support, run the
[guest image test](../tests/hub_guest_oci.py) separately.

```sh
.venv-sqlite/bin/python -B -m pytest -q -s tests/hub_guest_oci.py
```

It pulls each image into an independent cache, rejects the opposite target, then
executes Python offline on a read-only root filesystem as UID 65534. Both API
images load the PostgreSQL binary driver and Redis client. This checks container
execution on the local engine. Booting and provisioning a Virtax guest remain separate checks.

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
