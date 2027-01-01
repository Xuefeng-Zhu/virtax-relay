"""Exercise the fixed case protocol with a tiny saved image and no Docker socket."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_hub_virtax_refund_build import base, sha, unpack

from scripts import hub_virtax_case_guest as guest
from scripts import hub_virtax_refund_build as builder
from scripts.hub_orders import PROJECT
from scripts.hub_repair_lab import repair
from scripts.hub_virtax_install import committed_producer
from server.hub.workspace import tree_digest


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "hub_virtax_refund_build", builder)
    monkeypatch.setattr(guest, "os", SimpleNamespace(geteuid=lambda: 0))
    monkeypatch.setattr(guest, "ROOT", tmp_path)
    monkeypatch.setattr(guest, "HOSTNAME", tmp_path / "hostname")
    (tmp_path / "hostname").write_text("northwind-efi")
    app = tmp_path / "app"
    app.mkdir()
    (app / "api.py").write_bytes((PROJECT / "api/api.py").read_bytes())
    (app / "cron.py").write_text(committed_producer((PROJECT / "api/cron.py").read_text()))
    (tmp_path / "cache").mkdir()
    store = tmp_path / "private"
    store.mkdir()
    for name, value in (("value", "base"), ("db", "pg-only"), ("cache", "redis-only")):
        (store / name).write_text(value)
    monkeypatch.setattr(guest, "STORE", store)
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    host = SimpleNamespace(sysname="Linux", nodename="northwind-efi", machine="x86_64")
    monkeypatch.setattr(builder, "os", SimpleNamespace(uname=lambda: host))
    ident, config, _ = base(tmp_path)
    data = SimpleNamespace(
        base=ident, layers=config["rootfs"]["diff_ids"], files={}, calls=[], submitted=[]
    )

    def image(*args, stdin=None):
        if args[0] == "inspect":
            return data.base if args[-1] == builder.BASE else data.image
        assert args == ("load",)
        archive = unpack(stdin.read())
        (manifest,) = json.loads(archive["manifest.json"])
        key = sha(archive[manifest["Config"]])
        assert manifest["RepoTags"] == ["northwind-case:" + key]
        data.image = "sha256:" + key
        data.files = unpack(archive[manifest["Layers"][-1]])
        data.loaded = json.loads(archive[manifest["Config"]])["rootfs"]["diff_ids"]

    def launch(argv, **kw):
        assert argv[:4] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "run"]
        assert "--pull=never" in argv and "--read-only" in argv and data.image in argv
        assert kw["env"]["PGPASSWORD"] == "pg-only" and kw["env"]["QUEUE_PASSWORD"] == "redis-only"
        assert "pg-only" not in argv and "redis-only" not in argv
        data.calls.append(("launch",))

    monkeypatch.setattr(builder, "_docker", image)
    monkeypatch.setattr(guest, "subprocess", SimpleNamespace(run=launch, DEVNULL=-3))
    return data


def _calls(lab, variant, damage=None):
    fixed = variant == "fixed"
    state = "shipped" if fixed else "incompatible"

    def sql(query):
        if query == "SELECT value FROM relay_probe WHERE id=1":
            return "base"
        if query == "SHOW synchronous_standby_names":
            return ""
        assert query == guest.ORDERS
        if not lab.submitted:
            return "1105|2|incompatible" if damage == "dirty" else ""
        return f"7101|{1 if fixed else 2}|{state}\n7102|1|shipped"

    def redis(op, *keys):
        return {
            "GET": "base",
            "EXISTS": "1" if damage == "backlog" else "0",
            "HGETALL": "7102\nshipped\n7101\n"
            + ("stale" if damage == "cache" else "shipped" if fixed else "pending"),
            "LLEN": "1" if damage == "queue" else "0",
            "LRANGE": "" if fixed and damage != "dead" else '{"format": 2, "shipment_id": 7101}',
        }[op]

    def docker(*args):
        lab.calls.append(args)
        if args[0] in ("stop", "start", "rename"):
            return ""
        if args[:2] == ("image", "inspect"):
            if args[-2] == "{{.Id}}":
                return "other" if damage == "image" else lab.image
            return json.dumps(
                lab.layers if args[-1] == builder.BASE or damage == "layer" else lab.loaded
            )
        if args[0] == "inspect":
            if args[-1] == "northwind-worker":
                return "false" if damage == "worker" else "true"
            return json.dumps([lab.image, {"outside" if damage == "network" else "northwind": {}}, True])
        if args[:3] == ("exec", "northwind-api", "sha256sum"):
            return (
                "changed"
                if damage == "bytes"
                else "\n".join(sha(lab.files["case/" + k]) + "  " + k for k in args[3:])
            )
        assert args[:4] == ("exec", "northwind-observer", "python", "-c")
        if args[4] == guest.GET:
            if not lab.submitted or damage == "page":
                return "API v42"
            return f"API v42 <td>7101</td><td>{state}</td> <td>7102</td><td>shipped</td>"
        if args[4] == guest.POST:
            lab.submitted.append(args[5:])
            return json.dumps(
                dict(id=int(args[5]), created=damage == "duplicate" or len(lab.submitted) < 3)
            )
        assert args[4] == guest.RECEIPTS
        if not lab.submitted:
            return "old" if damage == "old" else ""
        rows = []
        for order in (7101, 7102) if fixed else (7102,):
            data = dict(id=order, key=f"ship-{order}")
            for code in (503, 200):
                digest = sha(json.dumps(data, sort_keys=True).encode())
                rows.append(
                    json.dumps(
                        dict(
                            data,
                            code=code,
                            at_ns=len(rows) + 1,
                            sha256="other" if damage == "receipt" else digest,
                        )
                    )
                )
        return "\n".join(rows[:-1] if damage == "retry" else rows)

    return docker, sql, redis


@pytest.mark.parametrize("variant", ["original", "fixed"])
def test_checked_build_install_and_probe(lab, variant):
    calls = _calls(lab, variant)
    api = (PROJECT / "api/api.py").read_text()
    files = {
        "api.py": (repair(api) if variant == "fixed" else api).encode(),
        "cron.py": Path("app/cron.py").read_bytes(),
    }
    built = guest.handle("case-build", variant, *calls)
    assert built == dict(image=lab.image, tree=tree_digest(files))
    assert lab.files == {"case/" + k: v for k, v in files.items()}
    assert guest.handle("case-build", variant, *calls) == built
    result = guest.handle("case-exercise", variant, *calls)
    assert result["image"] == built["image"] and result["tree"] == built["tree"]
    assert result["created"] == [True, True, False] and result["page"] and result["queue"] == 0
    assert lab.submitted == [("7101", "express"), ("7102", "standard"), ("7101", "express")]
    assert result["carrier"] == (
        {"7101": [503, 200], "7102": [503, 200]} if variant == "fixed" else {"7102": [503, 200]}
    )
    assert result["dead"] == ([] if variant == "fixed" else [{"format": 2, "shipment_id": 7101}])
    assert result["postgres"][0] == (
        [7101, 1, "shipped"] if variant == "fixed" else [7101, 2, "incompatible"]
    )
    assert result["redis"]["7101"] == ("shipped" if variant == "fixed" else "pending")
    assert Path("app/api.py").read_text() == api
    commands = [r[0] for r in lab.calls if r[0] in {"stop", "start", "rename", "launch"}]
    assert commands == ["stop", "rename", "launch", "start"]
    with pytest.raises(ValueError):
        guest.handle("case-exercise", variant, *calls)


@pytest.mark.parametrize(
    "damage",
    [
        "dirty",
        "old",
        "backlog",
        "image",
        "layer",
        "network",
        "worker",
        "bytes",
        "cache",
        "queue",
        "dead",
        "duplicate",
        "page",
        "receipt",
        "retry",
    ],
)
def test_reject_changed_or_incomplete_cases(lab, damage):
    guest.handle("case-build", "fixed", *_calls(lab, "fixed"))
    lab.calls.clear()
    with pytest.raises(ValueError):
        guest.handle("case-exercise", "fixed", *_calls(lab, "fixed", damage))
    if damage in ("dirty", "old", "backlog", "image", "layer"):
        assert not any(op[0] == "stop" for op in lab.calls)
    if damage in ("network", "bytes"):
        assert not lab.submitted


def test_refuse_unreviewed_payloads_or_missing_build(lab):
    calls = _calls(lab, "fixed")
    with pytest.raises(FileNotFoundError):
        guest.handle("case-exercise", "fixed", *calls)
    with pytest.raises(ValueError):
        guest.handle("case-build", "other", *calls)
    files = guest.sources("fixed", builder.CASE_TREES)
    for bad in (files | {"extra": b"unreviewed"}, files | {"api.py": b"unreviewed"}):
        with pytest.raises(ValueError):
            builder.build(bad, case="fixed")
    with pytest.raises(ValueError):
        builder.build(files, case="original")
    Path("app/api.py").write_bytes(files["api.py"])
    with pytest.raises(ValueError):
        guest.handle("case-build", "fixed", *calls)
    assert not lab.files and not any(op[0] == "stop" for op in lab.calls)
