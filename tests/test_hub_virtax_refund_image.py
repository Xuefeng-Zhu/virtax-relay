"""Check offline staging against a tiny fake disk and, on Linux, a real private ext4 image."""

import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import hub_virtax_refund_image as image

BLOCK = image.BLOCK
FILES = {
    image.GUEST: b"pass\n",
    "hub_virtax_refund_guest.py": b"def run(): pass\n",
    "hub_virtax_refund_build.py": b"def build(): pass\n",
    image.INPUTS: b'{"order":1105}',
}


def disk(monkeypatch, tmp_path, part):
    monkeypatch.chdir(tmp_path)
    raw = b"X" * BLOCK + part + b"Y" * (BLOCK + 3584)
    Path("ubuntu.raw").write_bytes(raw)
    monkeypatch.setattr(image, "START", BLOCK)
    monkeypatch.setattr(image, "END", BLOCK + len(part))
    monkeypatch.setattr(image, "SIZE", len(raw))
    monkeypatch.setattr(image, "IMAGE_SHA", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(image, "_files", lambda: dict(FILES))
    return raw


def test_pinned_layout():
    assert image.START == 2324480 * 512
    assert image.END % BLOCK == 0 and 0 < 16777183 * 512 - image.END < BLOCK
    assert image.SIZE == 8 << 30
    assert image.MAX_BLOCKS == 256


def test_staged_inputs_match_the_three_guest_builds():
    from scripts.hub_virtax_refund_build import TREES
    from server.hub.workspace import tree_digest

    files = image._files()
    assert set(files) == set(FILES)
    variants = json.loads(files[image.INPUTS])["variants"]
    assert set(variants) == {"original", "candidate1", "candidate2"}
    assert {
        tree_digest({name: value.encode() for name, value in source.items()})
        for source in variants.values()
    } == TREES


@pytest.mark.parametrize("probe_only", [False, True])
def test_prepare_whole_disk_offsets_and_unchanged_template(monkeypatch, tmp_path, probe_only):
    part = b"A" * BLOCK + bytes(1 << 20) + b"B" * BLOCK
    raw = disk(monkeypatch, tmp_path, part)
    if probe_only:
        monkeypatch.setattr(image, "_files", lambda: pytest.fail("probe imported refund fixtures"))
    probe = (Path(image.__file__).parent / image.GUEST).read_bytes()

    def stage(root, files):
        assert files == ({image.GUEST: probe} if probe_only else FILES)
        assert root.parent == tmp_path and root.stat().st_mode & 0o077 == 0
        path = root / image.PARTITION
        assert path.read_bytes() == part
        with path.open("r+b") as stream:
            stream.write(b"C")
            stream.seek(-1, 2)
            stream.write(b"D")

    monkeypatch.setattr(image, "_stage", stage)
    output = image.prepare(probe_only=probe_only)
    assert isinstance(output, bytes)
    first, last = json.loads(output)
    assert first[:2] == [BLOCK, hashlib.sha256(b"A" * BLOCK).hexdigest()]
    assert last[:2] == [len(part), hashlib.sha256(b"B" * BLOCK).hexdigest()]
    assert base64.b64decode(first[2], validate=True) == b"C" + b"A" * (BLOCK - 1)
    assert base64.b64decode(last[2], validate=True) == b"B" * (BLOCK - 1) + b"D"
    assert Path("ubuntu.raw").read_bytes() == raw
    assert list(tmp_path.iterdir()) == [tmp_path / "ubuntu.raw"]


@pytest.mark.parametrize("damage", ["digest", "short", "symlink", "hardlink", "missing"])
def test_reject_foreign_image_before_staging(monkeypatch, tmp_path, damage):
    raw = disk(monkeypatch, tmp_path, bytes(2 * BLOCK))
    path = Path("ubuntu.raw")
    if damage == "symlink":
        path.rename("original")
        path.symlink_to("original")
    elif damage == "hardlink":
        os.link(path, "other")
    elif damage == "missing":
        path.unlink()
    elif damage == "short":
        path.write_bytes(raw[:-1])
    else:
        path.write_bytes(raw[:-1] + b"Z")
    monkeypatch.setattr(image, "_stage", lambda *_: pytest.fail("foreign image staged"))
    with pytest.raises((ValueError, OSError)):
        image.prepare()
    assert not list(tmp_path.glob(".refund-image-*"))


@pytest.mark.parametrize("damage", ["none", "many", "resize", "source", "swap"])
def test_reject_empty_oversize_or_racing_overlay(monkeypatch, tmp_path, damage):
    raw = disk(monkeypatch, tmp_path, bytes(257 * BLOCK))

    def stage(root, files):
        path = root / image.PARTITION
        if damage == "none":
            return
        if damage == "many":
            path.write_bytes(b"!" * (257 * BLOCK))
        elif damage == "resize":
            path.write_bytes(b"!")
        else:
            with path.open("r+b") as stream:
                stream.write(b"!")
            if damage == "swap":
                Path("ubuntu.raw").rename("original")
                Path("ubuntu.raw").write_bytes(raw)
            else:
                Path("ubuntu.raw").write_bytes(raw[:-1] + b"!")

    monkeypatch.setattr(image, "_stage", stage)
    with pytest.raises(ValueError):
        image.prepare()
    assert not list(tmp_path.glob(".refund-image-*"))


def test_no_additional_files(tmp_path):
    with pytest.raises(ValueError, match="payload"):
        image._stage(tmp_path, FILES | {"unexpected": b"file"})


def test_debugfs_checks_stderr_despite_success(monkeypatch, tmp_path):
    def debug(*args, **kw):
        return SimpleNamespace(stderr=b"debugfs 1.47\nwrite: invalid path\n", stdout=b"")

    monkeypatch.setattr(subprocess, "run", debug)
    with pytest.raises(ValueError, match="Filesystem command"):
        image._debug(tmp_path, "stats")


@pytest.mark.parametrize(
    "damage", ["", "dirty", "sector", "missing", "extra", "link", "mode", "readback", "fsck"]
)
def test_stage_checks_all_receipts(monkeypatch, tmp_path, damage):
    contents = {image.GUEST: b"old", "lan.json": b"unchanged"}
    if damage == "missing":
        contents.pop(image.GUEST)
    if damage == "extra":
        contents[image.INPUTS] = b"preexisting"
    checked = []

    def run(args, *, cwd, check, **kw):
        assert cwd == tmp_path and args[-1] == image.PARTITION and check
        if args[0] == "/usr/sbin/e2fsck":
            assert args[1] == "-fn"
            if damage == "fsck":
                raise subprocess.CalledProcessError(4, args)
            checked.append("fsck")
            return
        assert args[0] == "/usr/sbin/debugfs" and args[-3] == "-R"
        op, *fields = args[-2].split()
        assert ("-w" in args) == (op in ("rm", "write", "set_inode_field"))
        data = b""
        if op == "stats":
            state = "not clean" if damage == "dirty" else "clean"
            size = 1024 if damage == "sector" else BLOCK
            data = f"Filesystem state:   {state}\nBlock size:    {size}\n".encode()
        elif op == "ls":
            data = b"".join(f"/27/100644/0/0/{name}/12/\n".encode() for name in contents)
        else:
            dest = next(f for f in fields if f.startswith("/"))
            assert str(Path(dest).parent) == image.APP
            name = Path(dest).name
            if op == "stat":
                mode = "0600" if damage == "mode" else "0644"
                links = 2 if damage == "link" else 1
                data = f"Inode: 2 Type: regular Mode:  {mode}\nUser:     0   Group:     0    Size: 1\nLinks: {links}  Blockcount: 8\n".encode()
            elif op == "rm":
                assert name == image.GUEST
                del contents[name]
            elif op == "write":
                assert name not in contents and fields[0] == name
                contents[name] = (cwd / name).read_bytes()
            elif op == "cat":
                data = b"incorrect" if damage == "readback" else contents[name]
            else:
                assert op == "set_inode_field" and fields[1] in ("uid", "gid") and fields[2] == "0"
        return SimpleNamespace(stdout=data, stderr=b"debugfs 1.47.2 (1-Jan-2025)\n")

    monkeypatch.setattr(subprocess, "run", run)
    if damage:
        with pytest.raises(subprocess.CalledProcessError if damage == "fsck" else ValueError):
            image._stage(tmp_path, FILES)
        assert not checked
    else:
        image._stage(tmp_path, FILES)
        assert contents == FILES | {"lan.json": b"unchanged"} and checked == ["fsck"]


@pytest.mark.skipif(
    not all(Path("/usr/sbin", executable).is_file() for executable in ("debugfs", "e2fsck", "mke2fs")),
    reason="Linux ext4 tools are required for the real offline filesystem check",
)
@pytest.mark.parametrize("probe_only", [False, True])
def test_real_ext4_unmounted_round_trip(monkeypatch, tmp_path, probe_only):
    tree = tmp_path / "seed" / "opt" / "northwind"
    tree.mkdir(parents=True)
    guest = tree / image.GUEST
    guest.write_bytes(b"old")
    guest.chmod(0o644)
    (tree / "lan.json").write_bytes(b"preserved")
    src = tmp_path / image.PARTITION
    with src.open("xb") as f:
        f.truncate(32 << 20)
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
    for field in ("uid", "gid"):
        image._debug(tmp_path, f"set_inode_field {image.APP}/{image.GUEST} {field} 0", write=True)
    raw = disk(monkeypatch, tmp_path, src.read_bytes())
    patched = bytearray(raw)
    for offset, old, encoded in json.loads(image.prepare(probe_only=probe_only)):
        assert hashlib.sha256(patched[offset : offset + BLOCK]).hexdigest() == old
        patched[offset : offset + BLOCK] = base64.b64decode(encoded, validate=True)
    src.write_bytes(patched[image.START : image.END])
    probe = (Path(image.__file__).parent / image.GUEST).read_bytes()
    expected = {image.GUEST: probe} if probe_only else FILES
    for name, data in (expected | {"lan.json": b"preserved"}).items():
        assert image._debug(tmp_path, f"cat {image.APP}/{name}") == data
    assert Path("ubuntu.raw").read_bytes() == raw
