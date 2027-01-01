"""R01. Disconnect one writer's control path while its four data paths stay live."""

import argparse
import hashlib
import io
import json
import os
import secrets
import subprocess
import tarfile
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from scripts.hub_orders import PG, PROJECT, REDIS, ROOT, build, require, run, write
from scripts.hub_recovery import protection
from server.hub_recovery import CHANNELS

SOURCES = (
    "server/__init__.py",
    "server/hub_build.py",
    "server/hub_protection.py",
    "server/hub_recovery.py",
    "server/hub_host.py",
    "server/hub/__init__.py",
    "server/hub/data_fence.py",
    "server/hub/destinations.py",
    "scripts/hub_fence_peer.py",
)
INSTALL = """
import os, sys, tarfile
assert os.getuid() != 0
os.mkdir('/tmp/lab', 0o700)
with tarfile.open(mode='r|', fileobj=sys.stdin.buffer) as archive:
    archive.extractall('/tmp/lab', filter='data')
"""
PEER = ("python", "-B", "-m", "scripts.hub_fence_peer")
CHECK_DATA = """
from scripts.hub_fence_peer import reachable
raise SystemExit(0 if all(reachable(name) for name in ('gates', 'a', 'b')) else 1)
"""


def sources():
    data = io.BytesIO()
    with tarfile.open(mode="w", fileobj=data) as archive:
        for name in SOURCES:
            path = ROOT / name
            require(path.resolve(strict=True) == path and path.is_file(), "Unexpected lab source")
            content = path.read_bytes()
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return data.getvalue()


class Trial:
    def __init__(self, output, stack, *, live=False):
        self.output, self.stack = output, stack
        self.name = "relay-fence-" + secrets.token_hex(8)
        self.label = "relay.hub.fence=" + self.name
        self.ids, self.networks = {}, {}
        self.live = live
        self.private = {
            key: secrets.token_hex(32)
            for key in ("PG_PASS", "REDIS_PASS", "CAP_A", "CAP_B", "CAP_NOTIFY")
        }
        self.report = {
            "scope": "One local Docker engine, three internal networks, synthetic writes",
            "protection": "Current trial streaming and promotion"
            if live
            else "Reused P01–P03 receipts, no live standby promotion",
            "trial": self.name,
            "revision": run("git", "rev-parse", "HEAD"),
            "changes": run("git", "status", "--short", "--untracked-files=all").splitlines(),
            "events": [],
            "passed": False,
        }

    def log(self, action, **details):
        event = dict(at_ns=time.time_ns(), action=action, **details)
        line = json.dumps(event, sort_keys=True)
        require(not any(value in line for value in self.private.values()), "Unexpected sensitive output")
        self.report["events"].append(event)
        with (self.output / "events.jsonl").open("a") as stream:
            stream.write(line + "\n")

    def start(self, role, image, network, env, *args, flags=()):
        exports = [arg for name in env for arg in ("--env", name)]
        cid = run(
            "docker",
            "run",
            "-d",
            "--pull=never",
            "--label",
            self.label,
            "--network",
            self.networks[network],
            "--network-alias",
            role,
            "--name",
            self.name + "-" + role,
            *flags,
            *exports,
            image,
            *args,
            env={**os.environ, **env},
            quiet=True,
        )
        self.ids[role] = cid
        self.stack.callback(run, "docker", "rm", "-fv", cid)

    def connect(self, role):
        run("docker", "network", "connect", "--alias", role, self.networks["control"], self.ids[role])

    def serve(self, role):
        run("docker", "exec", "-d", "-w", "/tmp/lab", self.ids[role], *PEER, "serve")

    def boot(self):
        endpoint = run("docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
        require(
            endpoint.startswith("unix:///") and not os.getenv("DOCKER_HOST"), "Local Docker required"
        )
        payload = sources()
        self.report["sources_sha256"] = hashlib.sha256(payload).hexdigest()
        tag = self.name + ":client"
        image = build(tag, "api", PROJECT / "api")
        self.stack.callback(run, "docker", "image", "rm", tag)
        for name in ("backend", "control", "data"):
            net = run(
                "docker",
                "network",
                "create",
                "--internal",
                "--label",
                self.label,
                self.name + "-" + name,
            )
            self.stack.callback(run, "docker", "network", "rm", net)
            self.networks[name] = net
            require(
                run("docker", "network", "inspect", "-f", "{{.Internal}}", net) == "true", "Public net"
            )

        if self.live:
            from .hub_fence_live import Protection

            self.protected = Protection(self)
            self.protected.boot()
        else:
            self.single_databases()
        secret = self.private
        for role, network, keys in (
            ("gates", "backend", tuple(secret)),
            ("control", "backend", ("PG_PASS", "REDIS_PASS", "CAP_NOTIFY")),
            ("a", "data", ("CAP_A",)),
            ("b", "data", ("CAP_B",)),
        ):
            env = dict(ROLE=role, SCOPE=self.name, **{k: secret[k] for k in keys})
            if self.live:
                env["PROTECTION"] = "live"
            self.start(
                role,
                image,
                network,
                env,
                "sleep",
                "600",
                flags=("--user", "65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges"),
            )
            if role == "gates":
                run(
                    "docker",
                    "network",
                    "connect",
                    "--alias",
                    role,
                    self.networks["data"],
                    self.ids[role],
                )
            else:
                self.connect(role)
            run("docker", "exec", "-i", self.ids[role], "python", "-B", "-c", INSTALL, stdin=payload)
            self.serve(role)
        self.log("boot", image=image, containers=dict(self.ids), networks=self.networks)
        self.ready()

    def single_databases(self):
        secret = self.private
        self.start(
            "pg",
            PG,
            "backend",
            dict(POSTGRES_USER="relay", POSTGRES_DB="relay", POSTGRES_PASSWORD=secret["PG_PASS"]),
            flags=("--tmpfs", "/var/lib/postgresql/data"),
        )
        self.start(
            "redis",
            REDIS,
            "backend",
            dict(REDISCLI_AUTH=secret["REDIS_PASS"]),
            "sh",
            "-ec",
            'printf "requirepass %s\\n" "$REDISCLI_AUTH" | redis-server - --appendonly yes --appendfsync always',
            flags=("--tmpfs", "/data"),
        )

    def call(self, role, command, payload=None):
        reply = run(
            "docker",
            "exec",
            "-i",
            "-w",
            "/tmp/lab",
            self.ids[role],
            *PEER,
            command,
            stdin=json.dumps(payload or {}).encode(),
            quiet=True,
            timeout=15,
        )
        return json.loads(reply)

    def ready(self):
        end = time.monotonic() + 45
        while time.monotonic() < end:
            try:
                if self.call("control", "ready").get("ready") is True:
                    run(
                        "docker",
                        "exec",
                        "-w",
                        "/tmp/lab",
                        self.ids["b"],
                        "python",
                        "-B",
                        "-c",
                        CHECK_DATA,
                        quiet=True,
                        timeout=16,
                    )
                    return self.log("ready")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError):
                pass
            time.sleep(0.3)
        raise TimeoutError("Controller readiness unconfirmed")

    def command(self, command, payload=None):
        result = self.call("control", command, payload)
        self.log(command, result=result)
        require(result.get("ok") is True, f"{command} not confirmed")
        return result

    def probe(self, role, number, accepted, *, control=True):
        result = self.call(role, "probe", {"id": number})
        self.log("probe", role=role, order=number, result=result)
        require(result.get("control") is control, f"Unexpected control link on {number}")
        observed = result["accepted"]
        require(
            set(observed) == set(CHANNELS) and all(observed[c] is accepted for c in CHANNELS),
            f"Inconsistent destination writes on {number}",
        )

    def restart(self, role):
        cid = self.ids[role]
        cmd = ("docker", "inspect", "-f", "{{.State.StartedAt}}", cid)
        before = run(*cmd)
        run("docker", "restart", "-t", "1", cid)
        after = run(*cmd)
        require(before != after, "Restart unconfirmed")
        self.log("restart", role=role, before=before, after=after)
        self.serve(role)
        self.ready()

    def exercise(self, receipts, *, hub=False):
        self.boot()
        if hub:
            from .hub_fence_worker import WorkerTrial

            worker = WorkerTrial(self, PEER)
        self.command("seed")
        self.probe("a", 101, True)
        if self.live:
            self.protected.pg.receipt(101)
        self.probe("b", 102, False)
        run("docker", "network", "disconnect", self.networks["control"], self.ids["a"])
        self.log("partition", role="a", detached="control")
        if hub:
            worker.observe()
        self.probe("a", 103, True, control=False)
        if self.live:
            self.protected.pg.receipt(103)
        queue = "master" if self.live else "redis"
        run("docker", "network", "disconnect", self.networks["backend"], self.ids[queue])
        self.log("partition", role=queue, detached="backend")
        failure = self.command("outage")
        self.probe("a", 110, False, control=False)
        self.probe("b", 111, False)
        run(
            "docker",
            "network",
            "connect",
            "--alias",
            queue,
            self.networks["backend"],
            self.ids[queue],
        )
        self.ready()
        self.probe("a", 112, False, control=False)
        self.command("fence")
        self.probe("a", 114, False, control=False)
        self.probe("b", 115, False)
        if self.live:
            receipts = self.protected.promote()
            for role in ("gates", "control"):
                run("docker", "exec", self.ids[role], "touch", "/tmp/lab/promoted")
            self.restart("gates")
        self.restart("control")
        alerts = self.call("gates", "alerts")
        require(
            alerts == [dict(generation=1, reason=failure["alert"])], "Unconfirmed private notification"
        )
        self.log("received", alerts=alerts)
        if self.live:
            self.probe("a", 116, False, control=False)
            self.probe("b", 117, False)
        if hub:
            worker.recover(receipts)
        else:
            self.command("promote", receipts)
        self.probe("b", 106, True)
        self.probe("a", 107, False, control=False)
        self.connect("a")
        self.restart("a")
        self.probe("a", 108, False)
        self.probe("b", 109, True)
        self.command("audit")
        if self.live:
            self.protected.check_after()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--protection", type=Path)
    mode.add_argument("--live-protection", action="store_true")
    mode.add_argument(
        "--hub-recovery",
        action="store_true",
        help="Use a local Hub ledger and recovery worker with live replicas",
    )
    args = parser.parse_args()
    receipts = protection(args.protection) if args.protection else None
    parent = ROOT / "output"
    parent.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=parent, prefix="hub-fence-"))
    print(output, flush=True)
    stack = ExitStack()
    trial = Trial(output, stack, live=args.live_protection or args.hub_recovery)
    try:
        with stack:
            trial.exercise(receipts, hub=args.hub_recovery)
        for kind in ("container", "network"):
            require(
                not run(
                    "docker",
                    kind,
                    "ls",
                    "-q",
                    "--filter",
                    "label=" + trial.label,
                    *(["--all"] if kind == "container" else []),
                ),
                f"Remaining trial {kind}",
            )
        trial.log("cleanup", containers=0, networks=0)
        trial.report["passed"] = True
    except Exception as exc:
        trial.log("failed", error=type(exc).__name__)
        raise
    finally:
        write(output / "summary.json", trial.report)
    print("PASS", flush=True)


if __name__ == "__main__":
    main()
