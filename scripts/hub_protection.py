"""P01–P03. Disposable local data-plane drills on the C02 image pins."""

import argparse
import contextlib
import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path

from scripts.hub_orders import PG, REDIS, ROOT, run, write
from server.hub_protection import ProtectionError, require


def wait(probe, reason, timeout=30):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if answer := probe():
            return answer
        time.sleep(0.12)
    raise ProtectionError(f"Timeout: {reason}")


class Transport:
    """Layout and observer log shared by disposable Docker and private-host trials."""

    data = "/tmp"
    pg_port = 5432
    pg_clients = ("all",)
    host_loss = False

    def host(self, alias):
        return alias

    def bind(self, alias):
        return "*"

    def redis_port(self, alias):
        return 6379

    def append(self, filename, records):
        path = self.output / filename
        with path.open("a") as handle:
            for row in records:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def journal(self, filename, records):
        self.append(filename, records)
        path = self.output / filename
        return [json.loads(line) for line in path.read_text().splitlines()]


class Lab(Transport):
    """No host ports, external network, database addresses, existing volumes, or user workloads."""

    def __init__(self, output, cleanup):
        require(not os.environ.get("DOCKER_HOST"), "Use a local Docker context")
        endpoint = run("docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
        require(endpoint.startswith("unix:///"), "Local Docker socket required")
        self.output = output
        self.cleanup = cleanup
        self.ids = {}
        self.name = "relay-protect-" + secrets.token_hex(6)
        self.password = secrets.token_hex(24)
        self.network = run("docker", "network", "create", "--internal", self.name)
        cleanup.callback(run, "docker", "network", "rm", self.network)

    def start(self, alias, image):
        require(alias not in self.ids and image in (PG, REDIS), "Invalid lab instance")
        key = "PGPASSWORD" if image == PG else "REDISCLI_AUTH"
        cid = run(
            "docker",
            "run",
            "-d",
            "--pull=never",
            "--network",
            self.network,
            "--name",
            self.name + "-" + alias,
            "--network-alias",
            alias,
            "--env",
            key,
            "--entrypoint",
            "sleep",
            image,
            "1800",
            env={**os.environ, key: self.password},
        )
        self.ids[alias] = cid
        self.cleanup.callback(run, "docker", "container", "rm", "-fv", cid)

    def execute(self, alias, *cmd, user=None, stdin=None, background=False, quiet=False):
        return run(
            "docker",
            "exec",
            "-d" if background else "-i",
            *(["-u", user] if user else []),
            self.ids[alias],
            *cmd,
            stdin=stdin,
            quiet=quiet,
            timeout=90,
        )

    def crash(self, alias):
        cid = self.ids[alias]
        run("docker", "kill", "--signal", "KILL", cid)
        state = run("docker", "inspect", "-f", "{{.State.Status}}:{{.State.ExitCode}}", cid)
        require(state == "exited:137", f"{alias} did not hard stop")
        return {"name": alias, "id": cid, "state": state}

    def restart(self, name):
        run("docker", "start", self.ids[name])

    def disconnect(self, redis):
        run("docker", "network", "disconnect", self.network, self.ids["replica"])

    def reconnect(self):
        run("docker", "network", "connect", "--alias", "replica", self.network, self.ids["replica"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drill", choices=["postgres", "redis", "all"], default="all", nargs="?")
    args = parser.parse_args()
    root = ROOT / "output"
    root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=root, prefix="hub-protection-"))
    print(output, flush=True)
    result = {
        "head": run("git", "rev-parse", "HEAD"),
        "changes": run("git", "status", "--short", "--untracked-files=all").splitlines(),
        "scope": "single Docker host, isolated local processes",
        "physical_acceptance": "unverified",
        "virtax_point": "unverified",
        "images": {"postgres": PG, "redis": REDIS},
        "passed_local": False,
    }
    try:
        from scripts.hub_protection_pg import postgres
        from scripts.hub_protection_redis import redis

        for drill in (postgres, redis):
            if args.drill not in (drill.__name__, "all"):
                continue
            with contextlib.ExitStack() as cleanup:
                lab = Lab(output, cleanup)
                result.setdefault("containers", {})[drill.__name__] = lab.ids
                drill(lab, result)
            require(not run("docker", "ps", "-aq", "--filter", "name=" + lab.name), "Containers remain")
            require(
                not run("docker", "network", "ls", "-q", "--filter", "name=" + lab.name),
                "Network remains",
            )
        result["passed_local"] = True
    except (ProtectionError, subprocess.CalledProcessError) as exc:
        result["error"] = str(exc)
        raise
    finally:
        write(output / "summary.json", result)
    print("PASS local", args.drill, "· physical failover unverified")


if __name__ == "__main__":
    main()
