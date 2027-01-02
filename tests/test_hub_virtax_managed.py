"""Base worker boundary tests. No cloud or Docker calls."""

import io
import json
import subprocess
import sys
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest
import virtax

from scripts import hub_virtax as cli
from scripts import hub_virtax_base_disk as base_disk
from scripts import hub_virtax_base_upload as base_upload
from scripts import hub_virtax_managed as managed
from scripts import hub_virtax_payload as payload
from scripts.hub_virtax_base_guest import SEED, BaseHost
from server.hub_build import BuildError, digest, northwind_services, revision
from server.hub_build_local import import_oci
from server.hub_host import HostingError
from server.provider import Pending, ReviewRequired


def test_minimal_efi_operator_needs_no_web_models():
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys; sys.modules['pydantic'] = None; "
            "from scripts import hub_virtax_managed, hub_virtax_base_upload",
        ],
        check=True,
        timeout=15,
    )


def lab_pool(local=7 << 30, peer=10 << 30):
    shares = tuple(
        virtax.PoolHandedTo(node=node, handed=20 << 30, used=used)
        for node, used in (("worker-1", peer), ("worker-0", local))
    )
    volume = virtax.PoolVolumeSeen(
        volume="lab", size=40 << 30, used=local + peer, handed=40 << 30, by=shares
    )
    return virtax.PoolAnswer(volumes=(volume,), reserve=10 << 30)


@pytest.mark.parametrize(
    "samples,expected",
    [
        # Room on the peer does not help the selected worker.
        ([lab_pool(local=13_757_317_120, peer=0)], "worker storage"),
        ([lab_pool(local=(7 << 30) + 1, peer=0)], "worker storage"),
        ([lab_pool(peer=(10 << 30) + 1)], "pool reserve"),
        ([None], "Unknown"),
        ([lab_pool(), lab_pool(peer=11 << 30)], "pool reserve"),
        ([lab_pool(), lab_pool()], None),  # Exactly 13 GiB local and 10 GiB reserve after.
    ],
)
def test_provision_checks_space_before_staging_and_upload(tmp_path, monkeypatch, samples, expected):
    calls = []
    client = SimpleNamespace(cluster=SimpleNamespace(pool=iter(samples).__next__))
    provider = managed.Provider(SimpleNamespace(client=client), None, tmp_path, tmp_path, tmp_path)
    placement = SimpleNamespace(source_worker="worker-0")
    monkeypatch.setattr(base_disk, "stage_image", lambda *a, **kw: calls.append("stage") or "sha")
    monkeypatch.setattr(base_upload, "upload", lambda *a: calls.append("upload") or "boot")

    def allocate(*args, memory):
        assert memory == 2 << 30
        calls.append("allocate")
        return "machine"

    monkeypatch.setattr(managed, "allocate", allocate)

    def provision():
        return provider._provision({}, placement, tmp_path / "payload", lambda: True, binding="bound")

    if expected:
        with pytest.raises(ReviewRequired, match=expected):
            provision()
        assert calls == (["stage"] if len(samples) == 2 else [])
    else:
        assert provision() == "machine"
        assert calls == ["stage", "upload", "allocate"]


def test_base_space_requires_unambiguous_worker_and_valid_byte_counts():
    pool = lab_pool()
    (volume,) = pool.volumes
    for sample in (
        replace(pool, reserve=False),
        replace(pool, volumes=(volume, volume)),
        replace(pool, volumes=(replace(volume, by=volume.by[:1]),)),
        replace(pool, volumes=(replace(volume, by=volume.by * 2),)),
        replace(pool, volumes=(replace(volume, used=-1),)),
        lab_pool(local=-1),
    ):
        with pytest.raises(ReviewRequired, match="Base storage capacity"):
            managed._check_base_space(sample, "worker-0")


@pytest.mark.parametrize("scope", [("p", "e", True), ("p", "e", 2), ("p",), ("", "e", 1), "abc"])
def test_reject_invalid_base_scope_before_import(tmp_path, scope):
    with pytest.raises(BuildError, match="Wrong Base generation"):
        payload.prepare(tmp_path / "new", None, {"generation": 1}, scope, tmp_path, lambda: True)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("deny", [0, 1])
def test_denied_payload_lease_never_imports(tmp_path, deny):
    permit = iter([True] * deny + [False])
    target = tmp_path / "new"
    with pytest.raises(BuildError, match="lease refused"):
        payload.prepare(target, None, {"generation": 1}, ("p", "e", 1), tmp_path, lambda: next(permit))
    assert not target.exists() or not list(target.iterdir())


def test_cancel_threaded_console_without_a_second_mutation():
    closed = threading.Event()
    client = SimpleNamespace(
        machine=SimpleNamespace(console=lambda mid: closing(SimpleNamespace(close=closed.set)))
    )

    def block():
        with cli._serial(client, "m", 0.05):
            assert closed.wait(2)

    with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(TimeoutError):
        worker.submit(block).result(timeout=3)


def test_worker_reads_one_frame_from_the_right_guest():
    requests = []

    class Port:
        def send(self, chunk):
            raw = json.loads(chunk.bytes.strip()[len(cli.PREFIX) :])
            requests.append(raw["action"])
            self.nonce = raw["nonce"]

        def close(self):
            pass

        def __iter__(self):
            raw = cli.PREFIX + json.dumps(dict(nonce=self.nonce, data={"ok": True})).encode()
            yield virtax.Chunk(bytes=b"boot\n" + raw[:17])
            yield virtax.Chunk(bytes=raw[17:] + b"\n")

    client = SimpleNamespace(machine=SimpleNamespace(console=lambda mid: closing(Port())))
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(cli.console, client, "mid", "base-ready", "binding").result() == {"ok": True}
    assert requests == ["base-ready"]


@pytest.mark.parametrize("fault", ["other", "missing", "second", "default", "none"])
def test_import_only_accepts_attestations_of_the_selected_manifest(tmp_path, fault):
    image = dict(digest="sha256:" + "1" * 64, mediaType="manifest", size=1)
    subject = "io.containerd.manifest.subject"
    extra = image | dict(digest="sha256:" + "2" * 64, annotations={subject: image["digest"]})
    if fault == "other":
        extra["annotations"][subject] = extra["digest"]
    if fault == "missing":
        extra.pop("annotations")
    raw = json.dumps(
        {"manifests": [image, extra] + ([dict(image)] if fault == "second" else [])}
    ).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        row = tarfile.TarInfo("index.json")
        row.size = len(raw)
        archive.addfile(row, io.BytesIO(raw))
    buf.seek(0)
    if fault == "none":
        assert import_oci(tmp_path, buf, allow_attestations=True) == image
    else:
        with pytest.raises(BuildError):
            import_oci(tmp_path, buf, allow_attestations=fault != "default")


@pytest.fixture
def guest(monkeypatch):
    refs = {n: "sha256:" + digest(n) for n in ("api", "web", "worker")}
    release = revision(northwind_services(refs))
    spec = dict(release=release, scope=["p", "e", 1], configs={"pg": digest("pg")})
    live = managed.Guest("sdk", "mid", spec)
    seen = []
    result = dict(
        ready=True,
        tls=True,
        domain="relay-h-" + "a" * 16 + ".northwind.test",
        target=live.target(release),
        migrations=["orders-v1"],
        configs=dict(spec["configs"]),
        gateway=dict(epoch="b" * 32, inventory=digest("snapshot"), container_id=digest("gateway")),
        services={
            k: dict(
                ready=True, container_id=digest(k), image=v["image"], version=digest(v), started="now"
            )
            for k, v in release["services"].items()
        },
    )

    def console(client, machine, action, binding):
        assert (client, machine, binding) == ("sdk", "mid", live.binding)
        seen.append(action)
        if action == "base-seed":
            raise Pending()
        if action == "base-data":
            return dict(binding=binding, result=dict(seed=SEED, revision_id=release["id"]))
        return dict(binding=binding, result=result)

    monkeypatch.setattr(managed, "console", console)
    return live, release, result, seen


@pytest.mark.parametrize(
    "fault",
    ["target", "tls", "ready", "domain", "migrations", "configs", "image", "id", "extra", "none"],
)
def test_reject_partial_or_inconsistent_observations(guest, fault):
    live, release, actual, calls = guest
    if fault == "none":
        assert live.inspect(release) == actual
        return
    if fault in ("tls", "ready"):
        actual[fault] = False
    elif fault == "image":
        actual["services"]["pg"]["image"] = "other"
    elif fault == "id":
        actual["services"]["web"]["container_id"] = actual["services"]["api"]["container_id"]
    else:
        actual[fault] = "changed"
    with pytest.raises(ReviewRequired):
        live.inspect(release)
    assert calls == ["base-inspect"]


def test_boot_stops_on_lost_lease_or_failed_receipt(guest, monkeypatch):
    live, _, _, calls = guest
    with pytest.raises(ReviewRequired, match="Boot lease refused"):
        live.wait(lambda: False)
    assert not calls

    def failed(action):
        calls.append(action)
        return False

    monkeypatch.setattr(live, "call", failed)
    with pytest.raises(ReviewRequired, match="Invalid boot receipt"):
        live.wait(lambda: True)
    assert calls == ["base-ready"]


@pytest.mark.parametrize("stage", ["image-import", "untrusted", ["inspect"], None])
def test_boot_reports_only_the_local_stage_name(guest, monkeypatch, stage):
    live, _, _, _ = guest
    failure = {"result": False, "binding": live.binding, "stage": stage}
    monkeypatch.setattr(managed, "console", lambda *_: failure)
    with pytest.raises(ReviewRequired) as error:
        live.wait(lambda: True)
    expected = (
        "Base boot failed during image-import" if stage == "image-import" else "Invalid boot receipt"
    )
    assert str(error.value) == expected


def test_seed_lost_receipt_reads_but_never_posts_twice(guest):
    live, release, _, calls = guest
    with pytest.raises(ReviewRequired):
        managed.Provider.seed(live, release, lambda: False)
    assert calls == []
    managed.Provider.seed(live, release, lambda: True)
    assert calls == ["base-seed", "base-data"]


@pytest.mark.parametrize(
    "fault",
    [
        "args",
        "env",
        "duplicate",
        "image",
        "mount",
        "port",
        "peer",
        "privileged",
        "hub.scope",
        "hub.version",
        "Memory",
        "NanoCpus",
        "PidsLimit",
        "none",
    ],
)
def test_verify_private_container(fault):
    live = object.__new__(BaseHost)
    live.name = "test"
    live.scope = ("p", "e", 1)
    live.images = {"observer": "expected"}
    live.records = {
        "expected": {
            "Id": "sha256:expected",
            "Config": {"Env": ["KEY=data"], "Cmd": ["python", "app.py"]},
        }
    }
    row = dict(
        Config=dict(
            Env=["KEY=data"],
            User="",
            WorkingDir="",
            Labels={"hub.scope": digest(live.scope), "hub.version": "expected"},
        ),
        Image="sha256:expected",
        Path="python",
        Args=["app.py"],
        State={"Running": True},
        NetworkSettings={"Networks": {"test": {}}},
        Mounts=[],
        HostConfig=dict(
            PortBindings={}, Privileged=False, Memory=512 << 20, NanoCpus=1_000_000_000, PidsLimit=256
        ),
    )
    if fault == "none":
        live._check_container(row, "observer")
        return
    if fault == "args":
        row["Args"] = ["other.py"]
    elif fault in ("env", "duplicate"):
        row["Config"]["Env"].append("OTHER=value" if fault == "env" else "KEY=data")
    elif fault == "image":
        row["Image"] = "other"
    elif fault == "mount":
        row["Mounts"] = [{"Source": "shared"}]
    elif fault == "port":
        row["HostConfig"]["PortBindings"] = {"port": "one"}
    elif fault == "peer":
        row["NetworkSettings"]["Networks"]["outside"] = {}
    elif fault == "privileged":
        row["HostConfig"]["Privileged"] = True
    elif fault.startswith("hub."):
        row["Config"]["Labels"][fault] = "stale"
    else:
        row["HostConfig"][fault] = 0
    with pytest.raises(HostingError):
        live._check_container(row, "observer")
