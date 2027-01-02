"""Only disposable, regular files. The real ext4 test requires an unprivileged Linux user."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts import hub_virtax_base_disk as disk
from scripts import hub_virtax_refund_image as image


@pytest.fixture
def payload(tmp_path):
    root = tmp_path / "payload"
    root.mkdir()
    archives = {}
    for name in disk.ROLES:
        raw = b"opaque test archive " + name.encode()
        (root / (name + ".tar")).write_bytes(raw)
        archives[name] = hashlib.sha256(raw).hexdigest()
    (root / "base.json").write_text(json.dumps(dict(archives=archives)))
    return root


def expected_binding(payload):
    return disk.binding_digest(json.loads((payload / "base.json").read_bytes()))


def launch_inputs(payload):
    from test_hub_virtax_base_release import APPROVED, SCOPE, base

    from scripts.hub_virtax_base_guest import release_spec

    spec = dict(base(), archives=json.loads((payload / "base.json").read_bytes())["archives"])
    (payload / "base.json").write_text(json.dumps(spec))
    return release_spec(spec, SCOPE, "op_approved", APPROVED["id"])


def test_launch_rebinds_only_the_private_image_receipt(tmp_path, payload):
    launch = launch_inputs(payload)
    original = {file.name: file.read_bytes() for file in payload.iterdir()}
    staged = disk._inputs(payload, tmp_path, binding=expected_binding(payload), launch=launch)
    assert json.loads(staged[disk.BASE + "/base.json"][0].read_bytes()) == launch
    for name in disk.ROLES:
        path, mode, fingerprint = staged[disk.BASE + "/" + name + ".tar"]
        assert path.read_bytes() == original[name + ".tar"]
        assert mode == 0o400 and fingerprint == launch["archives"][name]
    assert original == {file.name: file.read_bytes() for file in payload.iterdir()}


def test_staging_rejects_a_release_for_another_approved_base(tmp_path, payload):
    launch = launch_inputs(payload)
    source = payload / "base.json"
    source.write_text(json.dumps(dict(json.loads(source.read_bytes()), operation="different-base")))
    with pytest.raises(ValueError, match="Wrong Base"):
        disk._inputs(payload, tmp_path, binding=expected_binding(payload), launch=launch)


@pytest.mark.parametrize("fault", ["scope", "operation", "archive"])
def test_replaced_receipt_cannot_reauthorize_itself(tmp_path, payload, fault):
    expected = expected_binding(payload)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    path = payload / "base.json"
    data = json.loads(path.read_bytes())
    if fault == "archive":
        (payload / "api.tar").write_bytes(b"other")
        data["archives"]["api"] = hashlib.sha256(b"other").hexdigest()
    else:
        data[fault] = "other"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="authorized build"):
        disk._inputs(payload, scratch, binding=expected)
    assert not list(scratch.iterdir())


def test_fixed_payload_and_permissions(tmp_path, payload):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    expected = {p.name: p.read_bytes() for p in payload.iterdir()}
    files = disk._inputs(payload, scratch, binding=expected_binding(payload))
    for name, original in expected.items():
        path, mode, digest = files[disk.BASE + "/" + name]
        assert path.read_bytes() == (payload / name).read_bytes() == original
        assert mode == 0o400 and digest == hashlib.sha256(original).hexdigest()
    assert files[image.APP + "/containers"][1] == 0o700
    dropin, mode, _ = files[disk.UNIT + "/timeout.conf"]
    assert mode == 0o644 and dropin.read_bytes() == b"[Service]\nTimeoutStartSec=600\n"
    assert files[image.APP + "/" + image.GUEST][0].read_bytes() == disk.LAUNCHER
    assert files[disk.BASE + "/server/__init__.py"][0].read_bytes() == b""
    for name in disk.MODULES:
        path, mode, digest = files[disk.BASE + "/" + name]
        assert mode == 0o644 and path.read_bytes() == (disk.ROOT / name).read_bytes()
        assert digest == hashlib.sha256(path.read_bytes()).hexdigest()


def test_boot_failure_is_bounded_and_bound_to_the_base(tmp_path):
    from scripts import hub_virtax_base_guest as guest
    from server.hub_host import HostingError

    assert not guest._boot_ready(tmp_path, timeout=0)
    (tmp_path / "northwind-base-ready").touch()
    assert guest._boot_ready(tmp_path)
    (tmp_path / "northwind-base-failed").touch()
    assert not guest._boot_ready(tmp_path)
    spec = {"scope": ["project", "environment", 1]}
    binding = guest.digest(spec)
    dispatch = guest._failed_probe(spec, tmp_path)
    assert dispatch(None, "base-ready", binding) == {"binding": binding, "result": False}
    for action, arg in (("base-seed", binding), ("base-ready", "other")):
        with pytest.raises(HostingError, match="Invalid startup probe"):
            dispatch(None, action, arg)


@pytest.mark.parametrize("fault", ["image-import", "credentials", "startup", "inspect"])
def test_failure_stage_excludes_private_details(monkeypatch, tmp_path, fault):
    from scripts import hub_virtax_base_guest as guest

    spec = {"scope": ["private-project", "environment", 1]}
    binding = guest.digest(spec)
    stages = []

    def step(name):
        stages.append(name)
        assert (tmp_path / "northwind-base-stage").read_text() == name + "\n"
        if fault == name:
            raise RuntimeError("private diagnostic")

    def images(root, payload, *, install):
        assert root == tmp_path and payload == spec and install
        step("image-import")
        return {}

    class Host:
        release = "fixture"

        def __init__(self, directory, payload, records):
            assert directory == tmp_path and payload == spec and records == {}
            step("credentials")

        def ensure(self, release):
            assert release == self.release
            step("startup")

        def observe(self):
            step("inspect")

    monkeypatch.setattr(guest, "images", images)
    monkeypatch.setattr(guest, "BaseHost", Host)
    with pytest.raises(RuntimeError, match="private diagnostic"):
        guest._start(tmp_path, spec, tmp_path, tmp_path)
    assert stages[-1] == fault
    dispatch = guest._failed_probe(spec, tmp_path)
    assert dispatch(None, "base-ready", binding) == {
        "binding": binding,
        "result": False,
        "stage": fault,
    }


@pytest.mark.parametrize(
    "raw", [b"", b"inspect", b"unknown\n", b"startup\nprivate", b"\xff", b"credentials\n" + b"x" * 4096]
)
def test_failure_stage_rejects_partial_or_untrusted_bytes(tmp_path, raw):
    from scripts import hub_virtax_base_guest as guest

    (tmp_path / "northwind-base-stage").write_bytes(raw)
    binding = guest.digest({})
    dispatch = guest._failed_probe({}, tmp_path)
    assert dispatch(None, "base-ready", binding) == {"binding": binding, "result": False}


@pytest.mark.parametrize("stage", ["boot-guard", "disk-mount"])
def test_launcher_stages_are_visible_only_to_bound_probe(tmp_path, stage):
    from scripts import hub_virtax_base_guest as guest
    from server.hub_host import HostingError

    launcher = (disk.ROOT / "scripts/hub_virtax_base_start.sh").read_text()
    assert f" {stage} > /run/northwind-base-stage" in launcher
    (tmp_path / "northwind-base-stage").write_text(stage + "\n")
    binding = guest.digest({})
    dispatch = guest._failed_probe({}, tmp_path)
    assert dispatch(None, "base-ready", binding)["stage"] == stage
    for action, arg in (("base-seed", binding), ("base-ready", "other")):
        with pytest.raises(HostingError, match="Invalid startup probe"):
            dispatch(None, action, arg)


def test_stage_probe_ignores_non_regular_files(tmp_path):
    from scripts import hub_virtax_base_guest as guest

    path = tmp_path / "northwind-base-stage"
    other = tmp_path / "other"
    other.write_text("startup\n")
    path.symlink_to(other)
    binding = guest.digest({})
    for attempt in range(2):
        if attempt:
            path.unlink()
            os.mkfifo(path)
        dispatch = guest._failed_probe({}, tmp_path)
        assert dispatch(None, "base-ready", binding) == {"binding": binding, "result": False}


@pytest.mark.parametrize("fault", ["missing", "changed", "hardlink", "symlink", "unknown", "duplicate"])
def test_invalid_payload(tmp_path, payload, fault):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    src = payload / "redis.tar"
    receipt = payload / "base.json"
    if fault == "missing":
        src.unlink()
    elif fault == "changed":
        src.write_bytes(b"changed")
    elif fault == "hardlink":
        os.link(src, tmp_path / "alias")
    elif fault == "symlink":
        src.symlink_to(src.rename(tmp_path / "elsewhere"))
    elif fault == "unknown":
        data = json.loads(receipt.read_bytes())
        data["archives"]["../redis"] = data["archives"].pop("redis")
        receipt.write_text(json.dumps(data))
    else:
        receipt.write_text('{"archives":{},' + receipt.read_text()[1:])
    with pytest.raises((ValueError, FileNotFoundError)):
        disk._inputs(payload, scratch, binding=expected_binding(payload))


@pytest.mark.parametrize("fault", ["type", "mode", "owner", "link"])
def test_unexpected_guest_metadata_prevents_edit(monkeypatch, tmp_path, fault):
    original = {"containers", image.GUEST}
    monkeypatch.setattr(image, "_directory", lambda _: original)

    def debug(root, request, *, write=False):
        assert not write and request.startswith("stat ")
        if request == "stat /opt" or request == "stat " + image.APP:
            return b"Type: directory Mode: 0755\nUser: 0 Group: 0"
        value = "Type: regular Mode: 0700\nUser: 0 Group: 0\nLinks: 1"
        change = {
            "type": ("regular", "symlink"),
            "mode": ("0700", "0777"),
            "owner": ("User: 0", "User: 1000"),
            "link": ("Links: 1", "Links: 2"),
        }
        return value.replace(*change[fault]).encode()

    monkeypatch.setattr(image, "_debug", debug)
    with pytest.raises(ValueError, match="Unexpected guest metadata"):
        disk._install(tmp_path, {})


def test_refuse_attached_partition(tmp_path, monkeypatch):
    partition = tmp_path / image.PARTITION
    partition.write_bytes(b"copy")
    backing = tmp_path / "backing_file"
    backing.write_bytes(os.fsencode(partition.resolve()) + b"\n")
    monkeypatch.setattr(Path, "glob", lambda root, pattern: [backing])
    with pytest.raises(ValueError, match="loop attachment"):
        disk._offline(partition, partition.stat())


def test_reject_readback_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(disk, "_metadata", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_directory", lambda _: {"containers", image.GUEST})

    def debug(root, request, *, write=False):
        if not write:
            command, guest, dump = request.split()
            assert command == "dump" and guest == disk.BASE + "/pg.tar"
            (root / dump).write_bytes(b"wrong bytes")

    monkeypatch.setattr(image, "_debug", debug)
    staged = {
        disk.BASE + "/pg.tar": (tmp_path / "pg.tar", 0o400, hashlib.sha256(b"expected").hexdigest())
    }
    with pytest.raises(ValueError, match="Guest readback"):
        disk._install(tmp_path, staged)


def tiny_template(tmp_path, monkeypatch):
    raw = b"A" * image.BLOCK + b"B" * (image.BLOCK * 2) + b"C" * 3584
    src = tmp_path / "template"
    src.write_bytes(raw)
    monkeypatch.setattr(image, "SIZE", len(raw))
    monkeypatch.setattr(image, "START", image.BLOCK)
    monkeypatch.setattr(image, "END", image.BLOCK * 3)
    monkeypatch.setattr(image, "IMAGE_SHA", hashlib.sha256(raw).hexdigest())
    return src, raw


def test_new_disk_preserves_efi_and_template(monkeypatch, tmp_path, payload):
    src, raw = tiny_template(tmp_path, monkeypatch)
    target = tmp_path / "final.raw"
    edited = b"D" * (image.END - image.START)

    def stage(work, directory, *, binding, launch=None):
        assert launch is None
        assert binding == expected_binding(payload)
        assert directory == payload and not target.exists()
        partition = work / image.PARTITION
        assert partition.read_bytes() == raw[image.START : image.END]
        partition.write_bytes(edited)

    monkeypatch.setattr(disk, "stage_partition", stage)
    digest = disk.stage_image(src, target, payload, binding=expected_binding(payload))
    assert target.read_bytes() == raw[: image.START] + edited + raw[image.END :]
    assert target.stat().st_nlink == 1 and target.stat().st_mode & 0o777 == 0o600
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    assert src.read_bytes() == raw
    for refused in (src, target, payload / "new.raw"):
        with pytest.raises(ValueError):
            disk.stage_image(src, refused, payload, binding=expected_binding(payload))
    assert src.read_bytes() == raw and not list(tmp_path.glob(".base-*"))


@pytest.mark.parametrize("fault", ["wrong_pin", "changed", "truncated", "replaced", "link", "race"])
def test_no_partial_or_overwritten_disk(monkeypatch, tmp_path, payload, fault):
    src, raw = tiny_template(tmp_path, monkeypatch)
    target = tmp_path / "out.raw"
    if fault == "wrong_pin":
        src.write_bytes(raw[:-1] + b"!")
    if fault == "link":
        src.symlink_to(src.rename(tmp_path / "other.raw"))

    def stage(work, directory, *, binding, launch=None):
        assert launch is None
        assert binding == expected_binding(payload)
        assert fault not in ("wrong_pin", "link")
        part = work / image.PARTITION
        part.write_bytes(b"D" * (image.END - image.START))
        if fault == "changed":
            src.write_bytes(b"!" + raw[1:])
        if fault == "truncated":
            part.write_bytes(b"short")
        if fault == "replaced":
            src.rename(tmp_path / "other.raw")
            src.write_bytes(raw)
        if fault == "race":
            target.write_bytes(b"existing")

    monkeypatch.setattr(disk, "stage_partition", stage)
    with pytest.raises((ValueError, FileExistsError)):
        disk.stage_image(src, target, payload, binding=expected_binding(payload))
    assert not list(tmp_path.glob(".base-*"))
    if fault == "race":
        assert target.read_bytes() == b"existing"
    else:
        assert not target.exists()


@pytest.mark.skipif(
    os.geteuid() == 0
    or not all(Path("/usr/sbin", tool).is_file() for tool in ("e2fsck", "debugfs", "mke2fs")),
    reason="Needs unprivileged Linux ext4 tools",
)
@pytest.mark.parametrize("release", [False, True])
def test_real_ext4_base(tmp_path, payload, release):
    launch = launch_inputs(payload) if release else None
    tree = tmp_path / "seed" / "opt" / "northwind"
    tree.mkdir(parents=True)
    (tmp_path / "seed" / "etc/systemd/system").mkdir(parents=True)
    tree.chmod(0o755)
    tree.parent.chmod(0o755)
    for name, mode in ((image.GUEST, 0o644), ("containers", 0o700), ("lan.json", 0o644)):
        (tree / name).write_bytes(b"preserved")
        (tree / name).chmod(mode)
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    src = work / image.PARTITION
    with src.open("xb") as stream:
        stream.truncate(32 << 20)
    subprocess.run(
        [
            "/usr/sbin/mke2fs",
            "-q",
            "-F",
            "-t",
            "ext4",
            "-b",
            "4096",
            "-d",
            str(tmp_path / "seed"),
            str(src),
        ],
        check=True,
    )
    for name in ("/opt", image.APP, image.APP + "/containers", image.APP + "/" + image.GUEST):
        for field in ("uid", "gid"):
            image._debug(work, f"set_inode_field {name} {field} 0", write=True)
    disk.stage_partition(work, payload, binding=expected_binding(payload), launch=launch)
    assert list(work.iterdir()) == [src]
    assert image._debug(work, f"cat {image.APP}/lan.json") == b"preserved"
    assert image._debug(work, f"cat {image.APP}/{image.GUEST}") == disk.LAUNCHER
    assert image._debug(work, f"cat {disk.UNIT}/timeout.conf") == b"[Service]\nTimeoutStartSec=600\n"
    assert (
        image._debug(work, f"cat {image.APP}/containers")
        == (disk.ROOT / "scripts/hub_virtax_base_start.sh").read_bytes()
    )
    for path in payload.iterdir():
        actual = image._debug(work, f"cat {disk.BASE}/{path.name}")
        if release and path.name == "base.json":
            assert json.loads(actual) == launch and actual != path.read_bytes()
        else:
            assert actual == path.read_bytes()
    for name in disk.MODULES:
        assert image._debug(work, f"cat {disk.BASE}/{name}") == (disk.ROOT / name).read_bytes()
    with pytest.raises(ValueError, match="Unexpected EFI tree"):
        disk.stage_partition(work, payload, binding=expected_binding(payload))
