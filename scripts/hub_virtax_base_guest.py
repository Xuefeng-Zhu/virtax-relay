"""Runtime on a dedicated Docker EFI guest. No Hub credentials or network API."""

import copy
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tty
from pathlib import Path

from scripts import hub_virtax_guest as probe
from scripts.hub_host_docker import BOOT, DockerHost, command, local_endpoint, wait
from server.hub_build import SERVICES, digest, northwind_services, revision
from server.hub_host import require

ROLES = (SERVICES - {"cron"}) | {"observer"}
DATA = {"pg": ("postgres", "/var/lib/postgresql/data"), "redis": ("redis", "/data")}
SEED = "northwind-standard-1121"
RELEASE_LAB = "release-lab"
WORKER_V17 = "northwind/worker@sha256:266062724a2187b1de28e419b095bab693d39e2e15d93fdfc3406f1cb0aaa2d2"
WORKER_CONFIG = "sha256:a266135b53ac8bdee4f0cfeb015ce7182040bafe40382ef13058b4415548fbb9"
BOOT_STAGES = frozenset(
    {"boot-guard", "disk-mount", "image-import", "credentials", "startup", "inspect"}
)


def _scope(value):
    require(
        isinstance(value, (tuple, list))
        and len(value) == 3
        and all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", x) for x in value[:2])
        and type(value[2]) is int
        and value[2] > 0,
        "Invalid synthetic release scope",
    )
    return list(value)


def release_spec(base_spec, scope, launch_id, revision_id):
    """Bind the approved v42 configuration to new disks, identity and credentials.

    The caller supplies a verified build and owns approval and allocation checks.
    This function never adopts the development VM or changes an image.
    """
    require(
        set(base_spec) == {"operation", "scope", "plan", "release", "configs", "archives"},
        "Expected a managed Base build",
    )
    origin, target = _scope(base_spec["scope"]), _scope(scope)
    require(
        origin[0] == target[0]
        and origin[1] != target[1]
        and all(
            isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", x)
            for x in (base_spec["operation"], launch_id)
        )
        and launch_id != base_spec["operation"],
        "Expected a separate synthetic launch",
    )
    source = base_spec["release"]
    refs = {name: source["services"][name]["image"] for name in ("api", "web", "worker")}
    version = DockerHost.version(source)
    approved = revision(northwind_services(refs, 42))
    require(
        version in (41, 42)
        and source == revision(northwind_services(refs, version))
        and refs["worker"] == WORKER_V17
        and base_spec["configs"]["worker"] == WORKER_CONFIG
        and approved["id"] == revision_id,
        "Expected the approved API v42 and Worker v17",
    )
    return dict(
        copy.deepcopy(base_spec),
        role=RELEASE_LAB,
        scope=target,
        operation=launch_id,
        release=approved,
        base_scope=origin,
        base_operation=base_spec["operation"],
        base_version=version,
        base_binding=digest(base_spec),
    )


def release_lab(spec):
    """Recheck the complete role binding both before staging and in the guest."""
    if "role" not in spec:
        require(not any(k.startswith("base_") for k in spec), "Missing release role")
        return False
    require(spec["role"] == RELEASE_LAB, "Unknown guest role")
    refs = {name: spec["release"]["services"][name]["image"] for name in ("api", "web", "worker")}
    original = dict(
        scope=spec["base_scope"],
        operation=spec["base_operation"],
        release=revision(northwind_services(refs, spec["base_version"])),
        plan=spec["plan"],
        configs=spec["configs"],
        archives=spec["archives"],
    )
    require(
        digest(original) == spec["base_binding"]
        and spec == release_spec(original, spec["scope"], spec["operation"], spec["release"]["id"]),
        "Invalid release binding",
    )
    return True


def _config_id(endpoint, identity):
    """The containerd store returns a new manifest digest for a classic Docker import."""
    with tempfile.TemporaryFile() as tmp:
        subprocess.run(
            ["docker", "--host", endpoint, "image", "save", identity],
            stdout=tmp,
            check=True,
            timeout=150,
        )
        tmp.seek(0)
        with tarfile.open(fileobj=tmp) as archive:

            def read(key):
                member = archive.getmember("blobs/sha256/" + key[7:])
                require(member.isfile() and 0 < member.size < 1 << 20, "Invalid import metadata")
                raw = archive.extractfile(member).read()
                require("sha256:" + hashlib.sha256(raw).hexdigest() == key, "Imported blob changed")
                return json.loads(raw)

            config = read(identity)["config"]["digest"]
            read(config)
            return config


def images(root, spec, *, install=False, cleanup=None):
    """Map approved release references to exact Docker engine IDs. No tag reaches docker run."""
    endpoint = local_endpoint()
    engine = ("docker", "--host", endpoint, "image")
    require(set(spec["archives"]) == ROLES, "Missing image archive")
    require(set(spec["configs"]) == SERVICES | {"observer"}, "Missing config identity")
    require(spec["configs"]["cron"] == spec["configs"]["api"], "Unexpected Cron image")
    refs = {key: item["image"] for key, item in spec["release"]["services"].items()}
    refs["observer"] = spec["configs"]["observer"]
    require(refs["api"] == refs["cron"] and len(set(refs.values())) == len(ROLES), "Wrong image set")
    result = {}
    for role in sorted(ROLES):
        tag = f"relay-efi-{role}:fixture"
        if install:
            with (root / (role + ".tar")).open("rb") as source:
                require(
                    hashlib.file_digest(source, "sha256").hexdigest() == spec["archives"][role],
                    "Changed EFI image archive",
                )
                source.seek(0)
                require(not command(*engine, "ls", "-q", tag), "Already imported")
                subprocess.run([*engine, "load", "-q"], stdin=source, check=True, timeout=180)
            if cleanup is not None:
                cleanup.callback(command, *engine, "rm", "--no-prune", tag)
        (item,) = json.loads(command(*engine, "inspect", tag))
        identity = item["Id"]
        require(
            item["Os"] == "linux"
            and item["Architecture"] == "amd64"
            and re.fullmatch(r"sha256:[0-9a-f]{64}", identity),
            "Wrong guest image platform",
        )
        wanted = spec["configs"][role]
        require(identity == wanted or _config_id(endpoint, identity) == wanted, "Wrong imported config")
        result[refs[role]] = item
    return result


def _environment(entries):
    pairs = [pair.split("=", 1) for pair in entries or ()]
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate environment key")
    return result


class BaseHost(DockerHost):
    """Bind the two data paths exclusively to the guest's two non-boot disks."""

    def __init__(self, directory, spec, records):
        self.lab = release_lab(spec)
        self.binding = digest(spec)
        self.spec = spec
        self.records = records
        self.release = spec["release"]
        images = {k: self.release["services"][k]["image"] for k in ("api", "web", "worker")}
        images["observer"] = spec["configs"]["observer"]
        super().__init__(tuple(spec["scope"]), directory, images, certificate_days=30)
        self.validate(self.release)

    def _image_ref(self, image):
        return self.records[image]["Id"]

    def _private(self):
        self._network()

    def _data_mount(self, service, destination):
        role, dest = DATA[service]
        require(dest == destination, "Unrecognized data path")
        return "--mount", f"type=bind,src={probe.ROOTS[role] / 'data'},dst={dest}"

    def cache(self, *args):
        return self._exec("redis", "redis-cli", "--raw", *args)

    def _check_container(self, row, name):
        cfg, host = row["Config"], row["HostConfig"]
        args = []
        if name == "gateway":
            ref = self.images["web"]
            version = self._gateway_version
            args = ["python", "-B", "-u", "-c", BOOT + self._gateway_source, "run"]
            extra = {"LAB_DOMAIN": self.domain}
        elif name == "observer":
            ref, extra = self.images[name], {}
            version = ref
        else:
            spec = self.release["services"][name]
            version = digest(spec)
            ref, args = spec["image"], spec["command"]
            extra = {k: self.creds.get(v, v.split("/")[-1]) for k, v in spec["config_refs"].items()}
        image = self.records[ref]
        defaults = image["Config"]
        argv = (defaults.get("Entrypoint") or []) + (args or defaults.get("Cmd") or [])
        require(
            row["State"]["Running"] is True
            and row["Image"] == image["Id"]
            and cfg["Labels"].get("hub.version") == version
            and cfg["Labels"].get("hub.scope") == digest(self.scope)
            and host["Memory"] == 512 << 20
            and host["NanoCpus"] == 1_000_000_000
            and host["PidsLimit"] == 256
            and [row["Path"], *row["Args"]] == argv
            and (cfg.get("Entrypoint") or []) == (defaults.get("Entrypoint") or [])
            and cfg["User"] == defaults.get("User", "")
            and cfg["WorkingDir"] == (defaults.get("WorkingDir") or "")
            and _environment(cfg["Env"]) == _environment(defaults.get("Env")) | extra
            and list(row["NetworkSettings"]["Networks"]) == [self.name]
            and not host["PortBindings"]
            and not host["Privileged"]
            and not host.get("CapAdd")
            and not host.get("Devices")
            and not host.get("PidMode")
            and not host.get("VolumesFrom"),
            "Container configuration changed",
        )
        mounts = row["Mounts"]
        if name in DATA:
            role, dest = DATA[name]
            require(
                len(mounts) == 1
                and mounts[0]["Type"] == "bind"
                and mounts[0]["Source"] == str(probe.ROOTS[role] / "data")
                and mounts[0]["Destination"] == dest
                and mounts[0]["RW"] is True,
                "Wrong data disk",
            )
        else:
            require(not mounts, "Unexpected application mount")

    def verify_network(self):
        ids = self.inventory()
        target = self.target(self.release)
        expected = (SERVICES - {"api"}) | {"observer", "gateway", target}
        require(ids.keys() == expected, "Unexpected container inventory")
        (net,) = json.loads(self.docker("network", "inspect", self.name))
        require(
            net["Internal"] is True and set(net["Containers"]) == set(ids.values()),
            "Foreign participant or external network",
        )
        rows = json.loads(self.docker("inspect", *ids.values()))
        for (alias, cid), row in zip(ids.items(), rows, strict=True):
            require(row["Id"] == cid, "Docker identity changed")
            self._check_container(row, "api" if alias == target else alias)
        return ids

    def observe(self):
        ids = self.verify_network()
        actual = self.inspect(self.release)
        require(
            self.inventory() == ids
            and self.cache("PING") == "PONG"
            and not self._sql("SHOW synchronous_standby_names")
            and self._sql("SELECT count(*) FROM pg_stat_replication") == "0",
            "Base data services changed",
        )
        return dict(
            ready=actual["ready"],
            target=actual["target"],
            tls=actual["tls"],
            domain=actual["domain"],
            migrations=actual["migrations"],
            gateway=actual["gateway"],
            services=actual["services"],
            configs=self.spec["configs"],
        )

    def seed(self):
        require(self._sql("SELECT count(*) FROM orders") == "0", "Existing order")
        require(self.cache("DBSIZE") == "1" and self.cache("GET", "ticks").isdigit(), "Unexpected data")
        result = self.tls({"id": 1121, "shipping": "standard"})
        require(result == {"id": 1121, "created": True}, "Unexpected seed receipt")
        wait(lambda: self.tls()["orders"] == [[1121, "shipped"]])
        return self.read_seed()

    def read_seed(self):
        self.verify_network()
        point = self.development_point(self.release)
        require(
            self.tls()["orders"] == [[1121, "shipped"]]
            and self._sql("SELECT id,format,state FROM orders") == "1121|1|shipped"
            and self.cache("GET", "ticks").isdigit()
            and self.cache("EXISTS", "dead", "dispatch") == "0"
            and self.cache("DBSIZE") == "2",
            "Unexpected business data",
        )
        return {"seed": point["seed"], "revision_id": point["revision_id"]}

    def _lab_writer(self):
        self.verify_network()
        require(
            self.read_route() == self.target(self.release)
            and not self._sql("SHOW synchronous_standby_names")
            and self._sql("SELECT count(*) FROM pg_stat_replication") == "0"
            and self._sql("SELECT pg_is_in_recovery()") == "f",
            "Unexpected release route or database",
        )

    def _lab_probe(self):
        """Only the fixed synthetic case can leave the guest, never raw database output."""
        self._lab_writer()
        raw = self._sql("SELECT id,format,state FROM orders ORDER BY id LIMIT 2")
        row = re.fullmatch(r"1105\|([12])\|(ready|queued|incompatible|shipped|failed)", raw)
        require(not raw or row, "Unrecognized synthetic order")
        state = row[2] if row else None
        fmt = int(row[1]) if row else None
        cached = self.cache("HGET", "status", "1105")
        dead = self.cache("LLEN", "dead")
        queued = self.cache("LLEN", "dispatch")
        require(
            cached in ("", "pending", "shipped") and dead in ("0", "1") and queued in ("0", "1"),
            "Unrecognized synthetic queue",
        )
        if dead == "1":
            require(
                self.cache("LINDEX", "dead", "0") == '{"format": 2, "shipment_id": 1105}',
                "Unrecognized dead letter",
            )
        mismatch = (state, fmt, cached, dead, queued) == ("incompatible", 2, "pending", "1", "0")
        shipped = (state, fmt, cached, dead, queued) == ("shipped", 1, "shipped", "0", "0")
        return dict(
            revision_id=self.release["id"],
            api_image=self.images["api"],
            order_id=1105,
            postgres=state,
            format=fmt,
            redis=cached or None,
            dead=int(dead),
            dispatch=int(queued),
            ready=mismatch or shipped,
            mismatch=mismatch,
        )

    def _lab_order(self):
        before = self._lab_probe()
        require(
            before["postgres"] is None
            and self.cache("DBSIZE") == "1"
            and self.cache("GET", "ticks").isdigit(),
            "Expected a fresh synthetic writer",
        )
        # Persist before POST so retries and incident forks cannot post the same order.
        probe.persist(self.directory / "lab-order", self.binding, exclusive=True)
        require(
            self.tls({"id": 1105, "shipping": "express"}) == {"id": 1105, "created": True},
            "Unconfirmed synthetic order",
        )
        wait(
            lambda: (
                self._sql("SELECT state FROM orders WHERE id=1105")
                in ("shipped", "incompatible", "failed")
            ),
            timeout=12,
        )
        return self._lab_probe()

    def _lab_diagnose(self):
        """Read the complete one- or three-order fixture without writing to either datastore."""
        self._lab_writer()
        rows = self._sql("SELECT id,format,state FROM orders ORDER BY id LIMIT 4").splitlines()
        if not rows:
            require(
                self.cache("EXISTS", "status", "dispatch", "dead") == "0",
                "Unmatched queue state",
            )
            return dict(revision_id=self.release["id"], api_image=self.images["api"], orders=[])
        orders = [1105] if len(rows) == 1 else [1105, 1106, 1107]
        require(rows == [f"{i}|2|incompatible" for i in orders], "Unexpected synthetic orders")
        ids = [str(i) for i in orders]
        require(
            {"role:master", "connected_slaves:0"} <= set(self.cache("INFO", "replication").splitlines())
            and self.cache("LLEN", "dispatch") == "0"
            and self.cache("HLEN", "status") == str(len(ids))
            and self.cache("LLEN", "dead") == str(len(ids)),
            "Unexpected synthetic queue",
        )
        states = json.loads(self._exec("redis", "redis-cli", "--json", "HMGET", "status", *ids))
        dead = json.loads(self._exec("redis", "redis-cli", "--json", "LRANGE", "dead", "0", "2"))
        require(
            states == ["pending"] * len(ids)
            and dead == [json.dumps({"format": 2, "shipment_id": i}) for i in orders],
            "Unexpected synthetic payloads",
        )
        ttl = {}
        for key in ("status", "dead"):
            raw = self.cache("PTTL", key)
            require(
                re.fullmatch(r"-1|0|[1-9][0-9]{0,18}", raw) and int(raw) < 1 << 63,
                "Missing or invalid synthetic TTL",
            )
            ttl[key] = int(raw)
        return dict(
            revision_id=self.release["id"],
            api_image=self.images["api"],
            orders=orders,
            clock_ms=time.time_ns() // 1_000_000,
            ttl_ms=ttl,
            postgres={i: "incompatible" for i in ids},
            redis=dict(zip(ids, states, strict=True)),
            pending=orders,
        )

    def _lab_expand(self):
        """Explicitly grow the synthetic incident, with one dispatch budget for both POSTs."""
        require(
            self._lab_diagnose()["orders"] == [1105]
            and (self.directory / "lab-order").read_text() == self.binding,
            "Expected the initial failed lab order",
        )
        probe.persist(self.directory / "lab-expand", self.binding, exclusive=True)
        for order in (1106, 1107):
            require(
                self.tls({"id": order, "shipping": "express"}) == {"id": order, "created": True},
                "Unconfirmed synthetic order",
            )
        wait(
            lambda: self._sql("SELECT count(*) FROM orders WHERE state='incompatible'") == "3",
            timeout=12,
        )
        result = self._lab_diagnose()
        require(len(result["orders"]) == 3, "Unconfirmed synthetic batch")
        return result

    def handle(self, memory, action, arg):
        require(
            self.binding == digest(self.spec) and tuple(self.spec["scope"]) == self.scope,
            "Changed guest scope",
        )
        if action == "attest":
            return probe.attest(memory, arg, query=self._sql)
        if not self.lab and action == "prepare-base":
            self.verify_network()
            return probe.prepare_base(arg, query=self._sql, cache=self.cache)
        binding = digest(self.spec)
        require(arg == binding, "Wrong Base binding")
        if self.lab and action == "lab-order":
            result = self._lab_order()
        elif self.lab and action == "lab-probe":
            result = self._lab_probe()
        elif self.lab and action == "lab-expand":
            result = self._lab_expand()
        elif self.lab and action == "lab-diagnose":
            result = self._lab_diagnose()
        elif action == "base-inspect":
            result = self.observe()
        elif action == "base-route":
            result = self.read_route()
        elif not self.lab and action == "base-seed":
            result = self.seed()
        elif not self.lab and action == "base-data":
            result = self.read_seed()
        elif action == "base-ready":
            result = True
        else:
            raise ValueError("Unknown Base command")
        return {"binding": binding, "result": result}


def check_disks():
    require(
        len({path.stat().st_dev for path in probe.ROOTS.values()}) == 3
        and probe.ROOTS["boot"].stat().st_dev == Path("/").stat().st_dev
        and len(Path("/proc/swaps").read_text().splitlines()) == 1,
        "Expected three independent guest disks",
    )
    for role, _ in DATA.values():
        path = probe.ROOTS[role]
        dev = command("findmnt", "-n", "-o", "SOURCE", str(path))
        require(
            dev in ("/dev/vdb", "/dev/vdc")
            and Path("/sys/class/block", dev[5:], "serial").read_text().strip() == role
            and (path / "data").stat().st_dev == path.stat().st_dev,
            "Guest disk role changed",
        )


def _boot_ready(run, timeout=630):
    # Allow Docker to start before the 600-second container unit. A missing
    # result (for example, systemd killed the launcher) also fails closed.
    deadline = time.monotonic() + timeout
    while not (run / "northwind-base-failed").exists():
        if (run / "northwind-base-ready").exists():
            return True
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    return False


def _failed_probe(spec, run=None):
    binding = digest(spec)
    receipt = {"binding": binding, "result": False}
    # The serial protocol can disclose only a fixed stage name. Never copy logs
    # or exceptions, even if the launcher was interrupted while writing the file.
    if run is not None:
        try:
            fd = os.open(run / "northwind-base-stage", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if stat.S_ISREG(info.st_mode) and info.st_size < 32:
                    raw = file.read(32)
                    for stage in BOOT_STAGES:
                        if raw == (stage + "\n").encode():
                            receipt["stage"] = stage
        except OSError:
            pass

    def dispatch(memory, action, arg):
        require(action == "base-ready" and arg == binding, "Invalid startup probe")
        return receipt.copy()

    return dispatch


def _serve(dispatch):
    with open("/dev/ttyS0", "r+b", buffering=0) as port:
        tty.setraw(port)
        probe.serve(port, dispatch=dispatch)


def _start(root, spec, directory, run):
    lab = release_lab(spec)
    stage = run / "northwind-base-stage"
    stage.write_text("image-import\n")
    records = images(root, spec, install=True)
    stage.write_text("credentials\n")
    host = BaseHost(directory, spec, records)
    stage.write_text("startup\n")
    host.ensure(host.release)
    stage.write_text("inspect\n")
    host.observe()
    if lab:
        markers = {name: secrets.token_hex(32) for name in probe.ROOTS}
        probe.prepare_base(markers, query=host._sql, cache=host.cache)


def main():
    root = Path("/opt/northwind/base")
    require(
        os.geteuid() == 0
        and Path.cwd() == root
        and os.uname().machine == "x86_64"
        and os.uname().nodename == "northwind-efi"
        and sys.argv[1:] in (["start"], ["serve"]),
        "Only for a dedicated Northwind EFI Base",
    )
    os.umask(0o077)
    start = sys.argv[1] == "start"
    spec = json.loads((root / "base.json").read_bytes())
    run = Path("/run")
    if not start and not _boot_ready(run):
        return _serve(_failed_probe(spec, run))
    check_disks()
    directory = probe.ROOTS["boot"] / "base"
    if start:
        return _start(root, spec, directory, run)
    require(
        all((directory / file).is_file() for file in ("credentials.json", "server.crt", "ca.crt")),
        "Missing Base credentials",
    )
    host = BaseHost(directory, spec, images(root, spec))

    def dispatch(memory, action, arg):
        check_disks()
        return host.handle(memory, action, arg)

    _serve(dispatch)


if __name__ == "__main__":
    main()
