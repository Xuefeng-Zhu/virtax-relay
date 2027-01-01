# Compute compatibility

The local workspace demo uses a [fixed synthetic catalog](../server/compatibility.py).
Each workspace has two cluster workers, one Linux worker and a rejected legacy host.
The legacy fixture fails the kernel and host module checks. Selecting demo workers
affects simulated scheduling only. No device, control API or credential is consulted.
The separate [read-only checker](../scripts/compute_check.py) has no link or import
operation. Its output never changes the workspace.

## Inspect the current machine

Run from the repository root on a machine you are authorized to inspect. This command uses
the Python standard library and makes no connection.

```sh
python3 -I -B -S scripts/compute_check.py --host
```

It checks Linux 6.17+, x86-64 or arm64 with 4 KiB pages, the Relay trial floor
of 6 GiB visible memory, the presence of the KVM character device and the loaded
`virtax_host` module. A Mac is controller-only. A host awaiting installation
can fail this screen. The checker never opens KVM, builds a module or installs
software. See the [native prerequisites](native.md) for distribution, headers,
module signing, compiler, KVM API and other checks outside this screen.

## Inspect an existing local control

Only use this on a trusted Linux installation with an authorized
[local control configuration](native.md#optional-local-control-on-a-dedicated-one-server-host)
already in place. For a multi-server installation run it on the control host.
The command accepts no addresses or secrets. It reuses the existing provider
and its local identity, assigned private IPv4, loopback route, proxy and dial
restrictions. The provider checks local addresses via the system `ip` utility.
Confirm the identity of the local listener and absence of forwarding separately.
Remote HTTPS configurations are outside this command's scope.

```sh
.venv/bin/python -I -B scripts/compute_check.py --configured
```

The check uses Virtax Python SDK 0.1.25 and the public
[cluster read methods](https://github.com/boxd-sh/virtax/blob/v0.1.25/sdk/python/src/virtax/_sync/cluster.py).
The provider checks topology first. The checker then reads the following
reports within the same 15-second deadline.

| Read | Evidence requested |
| --- | --- |
| `cluster.version()` | Uniform build `14b855de77d891b0` and cluster rules 5 through 13. The checker also recognizes explicit `0.1.25` and `v0.1.25` version labels. |
| `cluster.nodes()` | One elected control without a hold. One worker in single-server mode or at least two distinct workers in cluster mode. Each must report a matching build, applicable rules, alive, serving, included and free of holds. |
| Worker fields in the same report | x86-64 or arm64 with a supported interrupt controller, at least one CPU and 1 GiB of reported memory headroom. |
| `cluster.pool()` | Positive total unused space above reserve. |

The [0.1.25 release manifest](https://storage.googleapis.com/virtax-releases/releases/0.1.25/manifest.json)
names the cluster source build in `cluster` and the supported rule interval in
`applies`. The [release script](https://github.com/boxd-sh/virtax/blob/v0.1.25/release/build#L72-L98)
records the build reported by the nodes. The checker pins these values locally.
An unknown opaque build yields an inconclusive result. A build match alone
cannot identify every installed binary or prove its provenance.

Each worker appears by ordinal. The output omits node names, addresses, held
messages and exception text. An observation can be stale. These reads provide
no reservation and cannot prove shared pool access, VM placement, Point
durability, wake, live move or host-loss recovery. No workload inventory is read.

## Interpret the result

Exit 0 means the requested screen passed. Exit 1 means a check blocked it.
Exit 2 indicates an invalid invocation, unavailable read, timeout or missing
evidence. JSON check values are true, false or null for unknown. Review all
checks, including explicit failures if another check is unknown. Only a
separately authorized workload trial can establish runtime behavior.

The [offline tests](../tests/test_compatibility.py) use real SDK response types
and a local test double. From the repository root run
`.venv/bin/python -B -m pytest -q tests/test_compatibility.py`.
