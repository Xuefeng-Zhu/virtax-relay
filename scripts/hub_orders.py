"""C02. Run local synthetic orders in disposable, isolated Docker networks."""

import argparse
import contextlib
import hashlib
import io
import json
import os
import secrets
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "examples/hub"
PROJECT = HUB / "northwind"
PG = "postgres@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
ORDERS = [{"id": i, "shipping": "express"} for i in range(1105, 1121)]
CONTROL = {"id": 1121, "shipping": "standard"}


def run(*args, cwd=ROOT, stdin=None, env=None, timeout=60, quiet=False):
    return (
        subprocess.run(
            args,
            input=stdin,
            check=True,
            stdout=subprocess.PIPE,
            cwd=cwd,
            env=env,
            timeout=timeout,
            stderr=subprocess.PIPE if quiet else None,
        )
        .stdout.decode()
        .strip()
    )


def checkout_info(root=ROOT):
    """Downloaded sources have no revision. Never report an enclosing repository's HEAD."""
    if not (root / ".git").exists():
        return {"head": None, "changes": None}
    return {
        "head": run("git", "rev-parse", "HEAD", cwd=root),
        "changes": run("git", "status", "--porcelain=v1", "-uall", cwd=root).splitlines(),
    }


def source_repo(name, output):
    """Materialize reproducible, independent main branches without a remote or user hooks."""
    dest = output / name
    dest.mkdir()
    for path in sorted((PROJECT / name).iterdir()):
        if path.is_file() and path.name in (
            ".dockerignore",
            "Dockerfile",
            "api.py",
            "cron.py",
            "web.py",
        ):
            (dest / path.name).write_bytes(path.read_bytes())
    return commit_fixture(dest, name)


def commit_fixture(dest, name):
    """Commit newly created fixture files without inheriting user Git settings."""
    env = dict(PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    for who in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{who}_NAME"] = "Relay Fixture"
        env[f"GIT_{who}_EMAIL"] = "fixture@example.invalid"
        env[f"GIT_{who}_DATE"] = "2024-01-01T00:00:00+0000"
    run("git", "init", "-q", "-b", "main", cwd=dest, env=env)
    run("git", "add", ".", cwd=dest, env=env)
    run("git", "commit", "-qm", f"Northwind {name}", cwd=dest, env=env)
    return run("git", "rev-parse", "HEAD", cwd=dest, env=env)


def worker_context():
    # Normalize metadata so an identical checkout produces the same worker layer.
    buf = io.BytesIO()
    with tarfile.open(mode="w", fileobj=buf) as tar:
        for name in ("Dockerfile", "worker.py"):
            raw = (PROJECT / "worker" / name).read_bytes()
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
    return buf.getvalue()


def build(tag, name, directory=None, platform=None):
    opts = ["--platform", platform] if platform else []
    run(
        "docker",
        "buildx",
        "build",
        "--quiet",
        "--provenance=false",
        "--load",
        "-t",
        tag,
        "--build-arg",
        "SOURCE_DATE_EPOCH=1704067200",
        *opts,
        str(directory or "-"),
        stdin=worker_context() if name == "worker" else None,
        timeout=300,
    )
    return run("docker", "image", "inspect", "--format", "{{.Id}}", tag)


def require(condition, why):
    if not condition:
        raise ValueError(why)


def verify(seeded, replay, control, version):
    """Compare exact sets and sequences, never infer an external effect from the API."""
    require(version in (41, 42), "unknown fixture")
    before = seeded["initial"]
    expected = [o["id"] for o in ORDERS]
    good = expected if version == 41 else []
    orders = expected + [CONTROL["id"]]
    require(not before["observed"]["orders"] and not before["receipts"], "dirty start")
    requests = {}
    previous = before
    for case, ids, created in (
        (seeded, expected, True),
        (replay, expected, False),
        (control, [CONTROL["id"]], True),
    ):
        require(
            previous["observed"]["orders"] == case["initial"]["observed"]["orders"]
            and previous["receipts"] == case["initial"]["receipts"],
            "state changed between probes",
        )
        submissions = case["submissions"]
        require([row["id"] for row in submissions] == ids, "submitted IDs")
        for row in submissions:
            require(row["created"] is created and row["code"] == 200, "idempotent seed")
            require(0 < row["start_ns"] <= row["end_ns"], "invalid latency")
            if created:
                requests[row["id"]] = row
        final = case["final"]
        previous = final
        observed = final["observed"]
        require(
            observed["version"] == version and observed["ticks"] > case["initial"]["observed"]["ticks"],
            "version or cron",
        )
        wanted = "shipped" if version == 41 else "incompatible"
        rows = [[i, wanted] for i in expected]
        if case is control:
            rows.append([CONTROL["id"], "shipped"])
        require(observed["orders"] == rows, "unexpected order state")
        require(all(f"<td>{i}</td><td>{s}</td>" in final["html"] for i, s in rows), "stale web")
        accepted = good + ([CONTROL["id"]] if case is control else [])
        receipts = final["receipts"]
        require(sorted(r["id"] for r in receipts) == sorted(accepted * 2), "dispatch IDs/count")
        for n in accepted:
            pair = [r for r in receipts if r["id"] == n]
            require([r["code"] for r in pair] == [503, 200], "retry sequence")
            payload = json.dumps({"id": n, "key": f"ship-{n}"}, sort_keys=True).encode()
            require(
                all(
                    r["key"] == f"ship-{n}" and r["sha256"] == hashlib.sha256(payload).hexdigest()
                    for r in pair
                ),
                "changed retry payload",
            )
            require(
                requests[n]["start_ns"] <= pair[0]["at_ns"] < pair[1]["at_ns"] <= observed["end_ns"],
                "event chronology",
            )
    require(seeded["final"]["receipts"] == replay["final"]["receipts"], "duplicate dispatch")
    receipt_times = {r["id"]: r["at_ns"] for r in control["final"]["receipts"] if r["code"] == 200}
    return [
        {
            "order": n,
            "http_ms": (requests[n]["end_ns"] - requests[n]["start_ns"]) / 1e6,
            "delivery_ms": (receipt_times[n] - requests[n]["start_ns"]) / 1e6
            if n in receipt_times
            else None,
            "retries": int(n in receipt_times),
            "accepted": int(n in receipt_times),
        }
        for n in orders
    ]


def write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


class Stack:
    def __init__(self, name, images, output):
        self.name = name
        self.images = images
        self.ids = {}
        self.output = output
        self.network = run("docker", "network", "create", "--internal", name)

    def start(self, service, image, *cmd, env=None, flags=()):
        env = env or {}
        exports = [part for key in env for part in ("-e", key)]
        self.ids[service] = run(
            "docker",
            "run",
            "-d",
            "--pull=never",
            "--network",
            self.network,
            "--name",
            self.name + "-" + service,
            "--network-alias",
            service,
            "--label",
            "relay.c02=" + self.name,
            *flags,
            *exports,
            image,
            *cmd,
            env={**os.environ, **env},
        )

    def execute(self, service, *cmd, stdin=None, quiet=False):
        return run("docker", "exec", "-i", self.ids[service], *cmd, stdin=stdin, quiet=quiet)

    def wait(self, service, *cmd):
        for _ in range(80):
            if run("docker", "inspect", "-f", "{{.State.Running}}", self.ids[service]) != "true":
                raise RuntimeError(f"{service} stopped before readiness")
            try:
                self.execute(service, *cmd, quiet=True)
                return
            except subprocess.CalledProcessError:
                time.sleep(0.2)
        raise RuntimeError(f"{service} not ready")

    def boot(self, version):
        db = secrets.token_hex(24)
        queue = secrets.token_hex(24)
        self.start(
            "pg",
            PG,
            env={"POSTGRES_PASSWORD": db, "POSTGRES_USER": "orders"},
            flags=("--tmpfs", "/var/lib/postgresql/data"),
        )
        self.start(
            "redis",
            REDIS,
            "sh",
            "-c",
            'exec redis-server --requirepass "$REDISCLI_AUTH"',
            env={"REDISCLI_AUTH": queue},
            flags=("--tmpfs", "/data"),
        )
        self.start("observer", self.images["observer"])
        self.wait("pg", "pg_isready", "-h", "127.0.0.1", "-U", "orders")
        self.wait("redis", "redis-cli", "ping")
        api = {"API_VERSION": str(version), "PGPASSWORD": db, "QUEUE_PASSWORD": queue}
        self.start("api", self.images["api"], env=api)
        self.wait(
            "api",
            "python",
            "-c",
            "from urllib.request import urlopen; urlopen('http://api:8000/orders')",
        )
        self.start("web", self.images["web"])
        self.start("cron", self.images["api"], "python", "-B", "-u", "cron.py", env=api)
        self.start("worker", self.images["worker"])
        self.wait(
            "observer",
            "python",
            "-c",
            "from urllib.request import urlopen; urlopen('http://web:8080/orders')",
        )

    def probe(self, orders):
        return json.loads(
            self.execute("observer", "python", "-B", "probe.py", stdin=json.dumps(orders).encode())
        )

    def inspect_data(self, version):
        rows = self.execute(
            "pg", "psql", "-U", "orders", "-Atc", "SELECT id, state FROM orders ORDER BY id"
        ).splitlines()
        expected = "shipped" if version == 41 else "incompatible"
        ids = [o["id"] for o in ORDERS]
        require(rows == [f"{i}|{expected}" for i in ids] + ["1121|shipped"], "PG state")
        cache = json.loads(self.execute("redis", "redis-cli", "--json", "hgetall", "status"))
        wanted = {str(i): "shipped" if version == 41 else "pending" for i in ids}
        require(cache == {**wanted, "1121": "shipped"}, "cache isolation")
        dead = json.loads(self.execute("redis", "redis-cli", "--json", "lrange", "dead", "0", "-1"))
        rejected = sorted(json.loads(x)["shipment_id"] for x in dead)
        require(rejected == ([] if version == 41 else ids), "dead-letter IDs")
        require(self.execute("redis", "redis-cli", "llen", "dispatch") == "0", "undrained queue")
        return {"postgres": rows, "redis": cache, "rejected": rejected}

    def exercise(self, version):
        self.boot(version)
        first = self.probe(ORDERS)
        # Quiesce the consumer only after the queue has drained. Keep both stores alive.
        run("docker", "stop", "-t", "1", self.ids["worker"])
        run("docker", "restart", "-t", "1", self.ids["api"])
        self.wait(
            "api",
            "python",
            "-c",
            "from urllib.request import urlopen; urlopen('http://api:8000/orders')",
        )
        run("docker", "start", self.ids["worker"])
        replay = self.probe(ORDERS)
        control = self.probe([CONTROL])
        metrics = verify(first, replay, control, version)
        stores = self.inspect_data(version)
        report = {
            "network": self.network,
            "containers": self.ids,
            "version": version,
            "seed": first,
            "replay": replay,
            "control": control,
            "stores": stores,
            "orders": metrics,
        }
        write(self.output / (self.name + ".json"), report)
        return report

    def close(self):
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(run, "docker", "network", "rm", self.network)
            for container in self.ids.values():
                cleanup.callback(run, "docker", "container", "rm", "-fv", container)
            if "observer" in self.ids:
                for journal in ("client", "receipts"):
                    raw = self.execute(
                        "observer",
                        "sh",
                        "-c",
                        f"if test -f /tmp/{journal}.jsonl; then cat /tmp/{journal}.jsonl; fi",
                    )
                    (self.output / f"{self.name}-{journal}.jsonl").write_text(raw + "\n")


def trial(directory):
    context = run("docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
    require(
        context.startswith("unix://") and not os.getenv("DOCKER_HOST"), "local Docker context required"
    )
    arch = run("docker", "version", "-f", "{{.Server.Arch}}")
    pins = json.loads((PROJECT / "worker/v17.json").read_text())[arch]
    name = "hub-w1-c02-" + secrets.token_hex(5)
    sources = {source: source_repo(source, directory) for source in ("web", "api")}
    images = {}
    with contextlib.ExitStack() as cleanup:
        for ref in (PG, REDIS):
            if not run("docker", "image", "ls", "-q", ref):
                run("docker", "pull", ref, timeout=300)
        for service in ("worker", "web", "api", "observer", "atlas"):
            tag = name + ":" + service
            source = {
                "web": directory / "web",
                "api": directory / "api",
                "observer": PROJECT / "observer",
                "atlas": HUB / "atlas",
            }.get(service)
            images[service] = build(tag, service, source)
            cleanup.callback(run, "docker", "image", "rm", tag)
            if service == "worker":
                require(images[service] in pins.values(), f"unrecognized Worker v17: {images[service]}")
        write(
            directory / "inputs.json",
            {
                "sources": sources,
                "images": images,
                "arch": arch,
                "worker_lock": pins,
                "postgres": PG,
                "redis": REDIS,
                "orders": ORDERS,
                "control": CONTROL,
            },
        )

        def stack(suffix):
            lab = Stack(name + "-" + suffix, images, directory)
            cleanup.callback(lab.close)
            return lab

        atlas = stack("atlas")
        atlas.start("docs", images["atlas"])
        check = [
            "python",
            "-c",
            "from urllib.request import urlopen; print(urlopen('http://docs:8080/').read().decode())",
        ]
        atlas.wait("docs", *check)
        page = atlas.execute("docs", *check)
        require("Atlas Docs" in page and "Version 7" in page, "Atlas baseline")
        dev = stack("dev")
        normal = dev.exercise(41)
        fault = stack("fault")
        incident = fault.exercise(42)
        clean = stack("clean")
        fresh = clean.exercise(41)
        require(fresh["stores"] == normal["stores"], "clean seed differs")
        for lab, report in ((dev, normal), (fault, incident), (clean, fresh)):
            stores = lab.inspect_data(report["version"])
            final = lab.probe([])["final"]
            write(directory / (lab.name + "-audit.json"), {"stores": stores, "final": final})
            require(stores == report["stores"], "cross-environment writes")
            require(
                final["receipts"] == report["control"]["final"]["receipts"],
                "unexpected external side effect",
            )
        require(atlas.execute("docs", *check) == page, "Atlas changed")
        networks = [lab.network for lab in (dev, fault, clean, atlas)]
        require(len(set(networks)) == 4, "shared network")
        write(
            directory / "atlas.json", {"page": page, "network": atlas.network, "containers": atlas.ids}
        )
    for lab, report in ((dev, normal), (fault, incident), (clean, fresh)):
        log = (directory / f"{lab.name}-receipts.jsonl").read_text()
        require(
            [json.loads(row) for row in log.splitlines()] == report["control"]["final"]["receipts"],
            "late dispatch",
        )
    require(not run("docker", "ps", "-aq", "--filter", "name=" + name), "container leak")
    require(not run("docker", "network", "ls", "-q", "--filter", "name=" + name), "network leak")
    return {
        "pass": True,
        "sources": sources,
        "worker": images["worker"],
        "isolated_networks": len(networks),
        "cleaned": True,
        "accepted": {
            k: sum(m["accepted"] for m in report["orders"])
            for k, report in (("dev", normal), ("fault", incident), ("clean", fresh))
        },
        "incompatible": incident["stores"]["rejected"],
    }


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=output, prefix="hub-w1-c02-"))
    print(directory, flush=True)
    files = [p for p in PROJECT.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    files.extend([HUB / "atlas/Dockerfile", HUB / "atlas/index.html", Path(__file__).resolve()])
    write(
        directory / "revision.json",
        {
            **checkout_info(),
            "sha256": {
                str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files
            },
        },
    )
    report = trial(directory)
    write(directory / "summary.json", report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
