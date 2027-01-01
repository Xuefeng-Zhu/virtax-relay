"""P01–P03 on three pre-authorized lab hosts, using the owner's pinned machine.py transport."""

import argparse
import json
import re
import secrets
import subprocess
import sys
import tempfile
import time
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from scripts.hub_orders import PG, REDIS, ROOT, run, write
from scripts.hub_protection import Transport
from scripts.hub_protection_host import ROOT as TRIAL
from scripts.hub_protection_pg import postgres
from scripts.hub_protection_redis import redis
from server.hub_protection import ProtectionError, require

HOSTS = {
    "client": 0,
    "archive": 0,
    "resync": 0,
    "source": 1,
    "standby": 2,
    "redclient": 0,
    "carrier": 0,
    "cache": 1,
    "master": 1,
    "replica": 2,
}
PRIVATE = [IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def private_hosts(directory, nodes=(0, 1, 2)):
    hosts = {}
    for n in nodes:
        addr = IPv4Address((directory / f"relay{n}.ip").read_text().splitlines()[1])
        require(any(addr in net for net in PRIVATE), "Expected RFC1918 private placement")
        hosts[n] = str(addr)
    require(len(set(hosts.values())) == 3, "Repeated private address")
    return hosts


def loss_receipt(receipt, trial, requested, now):
    expected = {"host": "relay3", "trial": trial, "state": "PowerState/deallocated"}
    require(
        isinstance(receipt, dict)
        and all(receipt.get(k) == v for k, v in expected.items())
        and receipt.get("skip_shutdown") is True,
        "Missing independent hard-stop confirmation",
    )
    stamp = receipt.get("confirmed_at")
    require(type(stamp) in (int, float) and requested <= stamp <= now + 2, "Stale host confirmation")
    return expected | {"confirmed_at": stamp, "skip_shutdown": True}


class Azure(Transport):
    data = str(TRIAL)
    pg_port = 45431

    def __init__(self, directory, output, *, host_loss=False):
        self.directory = directory
        self.output = output
        self.trial = output.name
        self.host_loss = host_loss
        self.nodes = (0, 2, 3) if host_loss else (0, 1, 2)
        self.roles = (
            HOSTS
            if not host_loss
            else {"client": 0, "archive": 0, "resync": 0, "source": 3, "standby": 2}
        )
        self.addresses = private_hosts(directory, self.nodes)
        self.pg_clients = tuple(addr + "/32" for addr in self.addresses.values())
        self.deallocated = False
        self.passwords = {"pg": secrets.token_hex(32), "redis": secrets.token_hex(32)}
        self.helper = Path(__file__).with_name("hub_protection_host.py").read_text()
        self.types = {}

    def safe(self, value):
        for sensitive in self.passwords.values():
            value = value.replace(sensitive, "[private]")
        return re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[address]", value)

    def remote(self, n, op, **options):
        require(n in self.nodes and not (n == 3 and self.deallocated), "Host outside the active trial")
        request = {
            "trial": self.trial,
            "machine": n,
            "op": op,
            "pg_port": self.pg_port,
            "host_loss": self.host_loss,
            **options,
        }
        started = time.time_ns()
        # Send parameters, addresses and ephemeral credentials only over the SSH stdin stream.
        process = subprocess.run(
            [sys.executable, "machine.py", str(n), "python3 -"],
            input=(self.helper + "\nrespond(" + repr(request) + ")\n").encode(),
            cwd=self.directory,
            capture_output=True,
            timeout=110,
        )
        if process.returncode:
            raise ProtectionError(f"relay{n} transport failed during {op} (status {process.returncode})")
        reply = json.loads(process.stdout)
        event = {
            "machine": f"relay{n}",
            "op": op,
            "alias": options.get("alias"),
            "start_ns": started,
            "end_ns": time.time_ns(),
            "ok": "value" in reply,
        }
        if op == "exec":
            event["tool"] = options["argv"][0]
        self.append("events.jsonl", [event])
        if "error" in reply:
            raise ProtectionError(f"relay{n} {op}: " + self.safe(reply["error"]))
        return reply["value"]

    def start(self, alias, image):
        require(
            alias in self.roles and alias not in self.types and image in (PG, REDIS), "Unknown instance"
        )
        self.types[alias] = "pg" if image == PG else "redis"

    def host(self, alias):
        return self.addresses[self.roles[alias]]

    def bind(self, alias):
        return self.host(alias)

    def redis_port(self, alias):
        return 45433 if alias == "cache" else 46379

    def execute(self, alias, *cmd, user=None, stdin=None, background=False):
        db = self.types[alias]
        return self.remote(
            self.roles[alias],
            "exec",
            alias=alias,
            db=db,
            argv=cmd,
            password=self.passwords[db],
            input=stdin.decode() if stdin else None,
            background=background,
        )

    def crash(self, alias):
        if self.host_loss:
            require(
                alias == "source" and self.roles[alias] == 3, "Only relay3 is assigned for host loss"
            )
            return self.observe_host_loss()
        require(alias in ("source", "master", "replica", "cache"), "Not an assigned trial process")
        return self.remote(
            self.roles[alias],
            "crash",
            alias=alias,
            address=self.host(alias),
            port=self.pg_port if alias == "source" else self.redis_port(alias),
        )

    def observe_host_loss(self):
        """The operator independently controls the test VM. This process cannot power off any host."""
        requested = int(time.time())
        write(
            self.output / "request-host-loss.json",
            {
                "trial": self.trial,
                "host": "relay3",
                "requested_at": requested,
                "phase": "P01_verified",
            },
        )
        print("Awaiting independent relay3 loss receipt", flush=True)
        until = time.monotonic() + 900
        while time.monotonic() < until:
            try:
                receipt = json.loads((self.output / "host-loss.json").read_text())
                break
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(1)
        else:
            raise ProtectionError("Timed out waiting for the host-loss receipt")
        verified = loss_receipt(receipt, self.trial, requested, time.time())
        self.deallocated = True
        probes = {}
        for alias in ("client", "standby"):
            code = self.execute(
                alias,
                "sh",
                "-ec",
                f"rc=0; pg_isready -h {self.host('source')} -p {self.pg_port} -t 3 >/dev/null || rc=$?; echo $rc",
            )
            require(code == "2", "Writer still reachable or check failed")
            probes[alias] = "no_response"
        return verified | {"private_probes": probes, "requested_at": requested}

    def restart(self, name):
        # Unlike the Docker lab, the host remains up. Redis.boot starts the new process.
        require(name in ("cache", "replica"), "Invalid Redis restart")

    def disconnect(self, redis):
        # Reject reconnection for this one disposable replica. Do not change host networks.
        require(
            redis.call("replica", "CONFIG", "SET", "masterauth", "disconnected") == "OK", "Link guard"
        )
        require(redis.call("master", "CLIENT", "KILL", "TYPE", "replica") == 1, "Expected one replica")

    def reconnect(self):
        # REPLICAOF NO ONE detaches the survivor. It never rejoins the old primary.
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lab", type=Path, required=True, help="Owner-supplied pinned lab helper directory"
    )
    parser.add_argument("drill", choices=["postgres", "redis", "all"], default="all", nargs="?")
    parser.add_argument(
        "--host-loss",
        action="store_true",
        help="PostgreSQL only. Observe a separately authorized relay3 deallocation.",
    )
    args = parser.parse_args()
    if args.host_loss and args.drill != "postgres":
        parser.error("--host-loss requires postgres")
    root = ROOT / "output"
    root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=root, prefix="hub-protection-azure-"))
    print(output, flush=True)
    lab = Azure(args.lab.resolve(strict=True), output, host_loss=args.host_loss)
    result = {
        "head": run("git", "rev-parse", "HEAD"),
        "changes": run("git", "status", "--short", "--untracked-files=all").splitlines(),
        "scope": "Three assigned Azure guests, private network, process SIGKILL only",
        "roles": {alias: f"relay{n}" for alias, n in lab.roles.items()},
        "independent_host_loss": "unverified",
        "virtax_point": "unverified",
        "observation": "relay0 clients, fsynced host-side receipts outside the guests",
        "redis_link_fault": "replica session closed and reauthentication withheld on the trial instance",
        "passed": False,
        "hosts": {},
        "cleanup": {},
    }
    if args.host_loss:
        result["scope"] = (
            "Dedicated Azure VM hard stop and deallocation by external operator, standby online"
        )
        result.pop("redis_link_fault")
    attempted = []
    try:
        for n in lab.nodes:
            attempted.append(n)
            receipt = lab.remote(n, "prepare")
            result["hosts"][str(n)] = receipt
            require(receipt["packages"] == result["hosts"]["0"]["packages"], "Different binaries")
            print(f"relay{n} private lab ready", flush=True)
        for operation, key in ((postgres, "P02"), (redis, "P03")):
            if args.drill in (operation.__name__, "all"):
                operation(lab, result)
                if lab.deallocated:
                    result["independent_host_loss"] = (
                        "operator-observed VM deallocation and two private probes"
                    )
                write(output / (operation.__name__ + ".json"), result[key])
                print(operation.__name__, "verified", flush=True)
        result["passed"] = True
    except ProtectionError as exc:
        result["error"] = lab.safe(str(exc))
        raise
    finally:
        for n in reversed(attempted):
            if n == 3 and lab.deallocated:
                result["cleanup"][str(n)] = {
                    "removed": False,
                    "status": "deallocated, disk retirement by operator",
                }
                continue
            try:
                result["cleanup"][str(n)] = lab.remote(n, "cleanup")
            except Exception:
                result["cleanup"][str(n)] = {"removed": False}
        clean = all(
            receipt["removed"]
            for n, receipt in result["cleanup"].items()
            if not (n == "3" and lab.deallocated)
        )
        result["passed"] &= clean
        write(output / "summary.json", result)
        require(clean, "Trial directory cleanup needs verification")
    print("PASS private-host rehearsal", args.drill)


if __name__ == "__main__":
    main()
