"""No SSH or Ceph writes. Inspect commands and validate the drill's gate."""

import json
import shlex
import subprocess
from uuid import uuid4

import pytest

from scripts.ha.storage import cluster

HOSTS = ["172.31.3.10", "172.31.3.11", "172.31.3.12"]


class Lab:
    down = None
    corrupt = False
    image = b"shared-id"
    seed = str(uuid4()).encode() + b"\nmon\nadmin\nmap\n"

    def __init__(self):
        self.commands = []

    def status(self):
        live = [i for i in cluster.NODES if i != self.down]
        monitors = [f"relay{i}" for i in live]
        status = dict(
            quorum_names=monitors,
            mgrmap=dict(available=True),
            pgmap=dict(
                pgs_by_state=[
                    dict(
                        state_name="active+clean" if len(live) == 3 else "active+undersized+degraded",
                        count=32,
                    )
                ]
            ),
        )
        pools = [dict(pool_name="relay", size=3, min_size=2)]
        nodes = [dict(type="host", children=[i]) for i in cluster.NODES]
        nodes.extend(dict(type="osd", id=i, status="up" if i in live else "down") for i in cluster.NODES)
        image = dict(features=["layering"], size=40 << 30, id="shared-id")
        manager = dict(available=True, active_name=monitors[0])
        return [status, pools, dict(nodes=nodes), image, manager]

    def run(self, index, command, *, data, limit):
        assert index != self.down and 0 < limit <= 130
        argv = shlex.split(command)
        assert argv[:6] == ["sudo", "-n", "bash", "-euo", "pipefail", "-c"]
        assert argv[7:] == ["ceph", str(index), *HOSTS]
        script = argv[6]
        subprocess.run(["bash", "-n"], input=script.encode(), check=True)
        assert script.startswith(cluster._HEADER)
        stage = script.removeprefix(cluster._HEADER)
        self.commands.append((index, stage))
        assert data == (self.seed if stage == cluster._MON else None)
        assert self.seed.decode() not in command
        if stage == cluster._SEED:
            return self.seed
        if stage == cluster._PROBE:
            return str(index).encode() + b"\n" + self.seed.splitlines()[0] + b"\n" + self.image + b"\n"
        if stage == cluster._STATUS:
            assert stage.count(r"printf '\036'") == 4
            assert stage.strip().endswith("ceph mgr dump -f json")
            return b"\x1e".join(json.dumps(x, indent=2).encode() for x in self.status())
        if stage in (cluster._READ, cluster._WRITE):
            return (b"b" if self.corrupt and stage == cluster._READ else b"a") * 64 + b"\n"
        return b""


def test_three_nodes_degraded_read_write_and_rejoin():
    lab = Lab()
    initial = cluster.bootstrap(lab.run, HOSTS)
    assert initial["up_osds"] == [0, 1, 2]
    assert initial["replicas"] == 3 and initial["min_size"] == 2
    assert initial["manager"] == "relay0"
    lab.down = 0
    degraded = cluster.check(lab.run, HOSTS, expected_down=0)
    assert degraded["monitors"] == ["relay1", "relay2"] and degraded["up_osds"] == [1, 2]
    assert degraded["manager"] == "relay1"
    lab.down = None
    before = len(lab.commands)
    assert cluster.rejoin(lab.run, HOSTS, 0) == initial
    assert not any("mkfs" in command for _, command in lab.commands[before:])


def test_corrupt_remote_read_fails():
    lab = Lab()
    lab.corrupt = True
    with pytest.raises(RuntimeError, match="cross-host"):
        cluster.check(lab.run, HOSTS)


@pytest.mark.parametrize("hosts", [HOSTS[:2], [*HOSTS[:2], HOSTS[0]], [*HOSTS[:2], "127.0.0.1"]])
def test_reject_unknown_topology_before_ssh(hosts):
    lab = Lab()
    with pytest.raises(ValueError):
        cluster.bootstrap(lab.run, hosts)
    assert not lab.commands


def test_reject_unsafe_or_stale_attestation():
    state = Lab().status()
    status, pools, _, image, _ = state
    live = [0, 1, 2]
    status["quorum_names"].pop()
    assert cluster._topology(*state, live, live) is None
    status["quorum_names"].append("relay2")
    status["pgmap"]["pgs_by_state"][0]["state_name"] = "inactive"
    assert cluster._topology(*state, live, live) is None
    status["pgmap"]["pgs_by_state"][0]["state_name"] = "active+clean"
    pools[0]["min_size"] = 1
    with pytest.raises(RuntimeError, match="replication"):
        cluster._topology(*state, live, live)
    pools[0]["min_size"] = 2
    image["features"].append("exclusive-lock")
    with pytest.raises(RuntimeError, match="image"):
        cluster._topology(*state, live, live)


@pytest.mark.parametrize(
    "summary, manager",
    [
        ({"available": False}, {"available": True, "active_name": "relay1"}),
        ({"available": True}, {"available": False, "active_name": "relay1"}),
        ({"available": True}, {"available": True, "active_name": "relay0"}),
        ({"available": True, "active_name": "relay1"}, {"available": True}),
    ],
)
def test_reject_unavailable_or_stale_manager(summary, manager):
    lab = Lab()
    lab.down = 0
    status, pools, tree, image, _ = lab.status()
    status["mgrmap"] = summary
    live = [1, 2]
    assert cluster._topology(status, pools, tree, image, manager, live, live) is None


def test_stale_local_image_is_rejected_before_writing():
    lab = Lab()
    lab.image = b"different-id"
    with pytest.raises(RuntimeError, match="Mapped device"):
        cluster.check(lab.run, HOSTS)
    assert all(stage != cluster._WRITE for _, stage in lab.commands)


def test_storage_operator_exposes_only_verified_paths(monkeypatch):
    from scripts.ha.storage import admin

    specs = dict(
        installation="demo-cluster",
        public=["198.51.100.1", "198.51.100.2", "198.51.100.3"],
        controls=HOSTS,
        workers=["10.1.0.1", "10.1.0.2", "10.1.0.3"],
        devices=["ens5"] * 3,
        ids=[str(uuid4()) for _ in range(4)],
    )
    lab, targets, verified, enabled = Lab(), [], [], []

    def run(node, command, *, data=None, limit=60):
        if command.startswith("cd /home/ubuntu/relay/scripts/ha/storage && "):
            if "sha256sum" in command:
                assert [row.split()[1] for row in data.splitlines()] == [b"rejoin.py", b"target.sh"]
                verified.append(node)
                return b""
            assert verified == [0, 1, 2]
            assert shlex.split(command)[3:] == [
                "sudo",
                "-n",
                "python3",
                "-I",
                "-S",
                "-B",
                "rejoin.py",
                "install",
                HOSTS[node],
                specs["ids"][0],
                specs["ids"][1 + node],
                "shared-id",
            ]
            enabled.append(node)
            return b""
        if command.startswith("sudo -n bash -s -- "):
            assert shlex.split(command)[5:] == [HOSTS[node], specs["ids"][0], specs["ids"][1 + node]]
            subprocess.run(["bash", "-n"], input=data, check=True)
            targets.append(node)
            return b"restricted to one initiator"
        return lab.run(node, command, data=data, limit=limit)

    monkeypatch.setattr(admin, "transport", lambda public: run)
    assert "[[control]]" in admin.configure(specs, "topology")
    assert not lab.commands
    admin.configure(specs, "bootstrap")
    assert targets == [0, 1, 2]
    assert not enabled
    admin.configure(specs, "enable-rejoin")
    assert enabled == [0, 1, 2]
    lab.down = 1
    admin.configure(specs, "check", 1)
    assert targets == [0, 1, 2]
    lab.down = None
    admin.configure(specs, "rejoin", 1)
    assert targets == [0, 1, 2, 1]
    lab.image = b"wrong"
    with pytest.raises(RuntimeError, match="Mapped device"):
        admin.configure(specs, "enable-rejoin")
    assert enabled == [0, 1, 2]
    with pytest.raises(RuntimeError, match="Mapped device"):
        admin.configure(specs, "rejoin", 2)
    assert targets == [0, 1, 2, 1]


@pytest.fixture
def reboot(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from scripts.ha.storage import rejoin

    state = tmp_path / "state"
    state.mkdir()
    for name in ("mon.ready", "osd.ready"):
        (state / name).touch()
    (state / "hosts").write_text("1 " + " ".join(HOSTS))
    (state / "osd.id").write_text("2\n")
    (state / "fsid").write_text(str(uuid4()))
    monkeypatch.setattr(rejoin, "STATE", state)
    monkeypatch.setattr(rejoin, "HOME", state / "rejoin")
    monkeypatch.setattr(rejoin, "SYSTEM", tmp_path / "system")
    monkeypatch.setattr(rejoin, "BUS", tmp_path / "bus")
    rejoin.SYSTEM.mkdir()
    pin = rejoin.identity(HOSTS[1], str(uuid4()), str(uuid4()), "ab845f037")
    sys = rejoin.BUS / "3"
    sys.mkdir(parents=True)
    fields = dict(pool="relay", name="pool", cluster_fsid=pin["fsid"], image_id=pin["image"])
    for name, value in fields.items():
        (sys / name).write_text(value + "\n")
    device = Mock()
    device.is_block_device.return_value = True
    device.resolve.return_value = "/dev/rbd3"
    monkeypatch.setattr(rejoin, "DEVICE", device)
    commands = []
    info = dict(id=pin["image"], size=40 << 30, features=["layering"])

    def run(*args, **kwargs):
        commands.append(args)
        if args[:2] == ("ceph", "fsid"):
            return pin["fsid"]
        if args[:2] == ("rbd", "info"):
            return json.dumps(info)
        if args[:3] == ("rbd", "device", "map"):
            device.is_block_device.return_value = True
            sys.mkdir()
            for name, value in fields.items():
                (sys / name).write_text(value)
        return ""

    monkeypatch.setattr(rejoin, "run", run)
    return rejoin, pin, commands, sys, info


def test_reboot_installs_without_restart_then_maps_existing_image(reboot):
    r, pin, commands, sys, _ = reboot
    r.install(pin)
    r.install(pin)
    assert not any(c[:2] == ("systemctl", "restart") or "map" in c for c in commands)
    assert all("--verify" in c for c in commands if c[0] == "bash")
    unit = (r.SYSTEM / r.SERVICE).read_text()
    assert "ceph-mon@relay1.service ceph-mgr@relay1.service ceph-osd@2.service" in unit
    assert "RemainAfterExit=yes" in unit and "TimeoutStartSec=infinity" in unit
    for consumer in r.CONSUMERS:
        dependency = (r.SYSTEM / (consumer + ".d") / "relay-storage.conf").read_text()
        assert f"Requires={r.SERVICE}" in dependency and f"After={r.SERVICE}" in dependency
    commands.clear()
    sys.rename(sys.parent.parent / "previous")
    r.DEVICE.is_block_device.return_value = False
    r.boot()
    assert commands[-1] == (
        "bash",
        str(r.HOME / "target.sh"),
        pin["addr"],
        pin["nguid"],
        pin["host"],
    )
    assert commands[-3] == (
        "rbd",
        "device",
        "map",
        "--id",
        "relay",
        "-o",
        "ms_mode=secure",
        "relay/pool",
    )
    assert all("mkfs" not in c and "create" not in c for c in commands)
    r.boot()
    assert sum("map" in c for c in commands) == 1


def test_reboot_waits_through_ceph_election_and_delayed_udev(reboot, monkeypatch):
    r, pin, commands, _, _ = reboot
    r.install(pin)
    commands.clear()
    original = r.run
    waits = []

    def flaky(*args, **kwargs):
        if not waits:
            raise subprocess.TimeoutExpired("ceph", 30)
        return original(*args, **kwargs)

    monkeypatch.setattr(r, "run", flaky)
    monkeypatch.setattr(r.time, "sleep", waits.append)
    r.DEVICE.is_block_device.side_effect = (False, False, True, True)
    r.boot()
    assert waits == [4, 4]
    assert not any("map" in c for c in commands)
    assert commands[-1][0] == "bash"


@pytest.mark.parametrize("fault", ["fsid", "image", "device", "features", "host"])
def test_reboot_refuses_replacements_before_exposing(reboot, fault):
    r, pin, commands, sys, info = reboot
    r.install(pin)
    commands.clear()
    if fault == "fsid":
        (r.STATE / "fsid").write_text(str(uuid4()))
    elif fault == "image":
        info["id"] = "caa134de45"
    elif fault == "device":
        (sys / "image_id").write_text("another-image")
    elif fault == "features":
        info["features"].append("exclusive-lock")
    else:
        (r.STATE / "hosts").write_text("0 " + " ".join(HOSTS))
    with pytest.raises(ValueError):
        r.boot()
    assert not any(c[0] == "bash" or "map" in c for c in commands)


def test_bootstrap_does_not_overwrite_other_installations(reboot):
    r, pin, commands, _, _ = reboot
    path = r.SYSTEM / r.SERVICE
    path.write_text("existing unit")
    with pytest.raises(ValueError, match="Refusing to replace"):
        r.install(pin)
    assert path.read_text() == "existing unit"
    assert not r.HOME.exists()
    assert ("systemctl", "daemon-reload") not in commands
