"""Exercise Northwind hosting on the local Docker socket with an ephemeral test CA."""

import argparse
import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from scripts.hub_host_docker import DockerHost, command, wait
from scripts.hub_orders import CONTROL, PG, PROJECT, REDIS, ROOT, build, write
from scripts.hub_virtax import locked
from server.hub_build import northwind_services, revision
from server.hub_host import HostingError, HostIntent, HostManager, require


def op(scope):
    return HostIntent("op_" + uuid4().hex, *scope, "local-operator", secrets.token_hex(12))


def seed(runtime):
    result = runtime.tls(CONTROL)
    require(result == {"id": 1121, "created": True}, "Unexpected initial order")
    try:
        wait(lambda: runtime.tls()["orders"] == [[1121, "shipped"]])
    except HostingError:
        services = runtime.inventory()
        print("Observed orders", runtime.tls().get("orders"))
        print("Queue", runtime._exec("redis", "redis-cli", "LLEN", "dispatch"))
        print(
            "Container status",
            {
                name: runtime.docker("inspect", "-f", "{{.State.Status}}", cid)
                for name, cid in services.items()
            },
        )
        result = subprocess.run(
            ["docker", "--host", runtime.endpoint, "logs", "--tail", "40", services["worker"]],
            capture_output=True,
            text=True,
            timeout=5,
        )
        print(
            "Worker errors",
            [
                s.split(":", 1)[0]
                for s in result.stderr.splitlines()
                if "Error:" in s and not s.startswith(" ")
            ],
        )
        raise


def images(cleanup, *, traced_web=False):
    endpoint = command("docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
    require(endpoint.startswith("unix:///") and not os.getenv("DOCKER_HOST"), "Local Docker required")
    for reference in (PG, REDIS):
        command("docker", "image", "inspect", "--format", "{{.Id}}", reference)
    arch = command("docker", "version", "-f", "{{.Server.Arch}}")
    lock = json.loads((PROJECT / "worker/v17.json").read_text())[arch]
    result = {}
    for name in ("web", "api", "observer", "worker"):
        tag = "relay-host-" + secrets.token_hex(8) + ":" + name
        source = PROJECT.parent / "traced-web" if name == "web" and traced_web else PROJECT / name
        result[name] = build(tag, name, None if name == "worker" else source)
        cleanup.callback(command, "docker", "image", "rm", tag)
    require(result["worker"] in lock.values(), "Worker digest changed")
    return result


def exercise(output, temporary, cleanup, built):
    scope = ("northwind", "dev", 1)
    env = temporary / "dev"
    env.mkdir(mode=0o700)

    def guard(intent, action):
        return intent.actor_id == "local-operator" and bool(intent.lease)

    live = DockerHost(scope, env, built)
    cleanup.callback(live.close)
    r41, r42, r43 = [revision(northwind_services(built, version)) for version in (41, 42, 43)]
    for rev in (r41, r42, r43):
        write(output / (rev["id"] + ".json"), rev)
    ensure_op, restart_op, deploy_op = [op(scope) for _ in range(3)]
    with locked(output / "dev") as (state, journal):
        ctl = HostManager(live, state=state, journal=journal, guard=guard)
        first = ctl.ensure(ensure_op, r41)
        require(first == ctl.ensure(ensure_op, r41), "Repeated launch changed inventory")
        seed(live)
        write(output / "h01.json", first)

    def interrupted(old, new):
        switch(old, new)
        raise InterruptedError("Injected loss of the route reply")

    live = DockerHost(scope, env, built)
    with locked(output / "dev") as (state, journal):
        ctl = HostManager(live, state=state, journal=journal, guard=guard)
        require(ctl.ensure(op(scope), r41) == first and len(live.inventory()) == 8, "Duplicate restart")
        stale = op(("northwind", "dev", 0))
        try:
            ctl.restart(stale, "api")
        except HostingError:
            pass
        else:
            raise AssertionError("Stale mutation accepted")
        require(not ctl.logs(op(("northwind", "other", 1)), "api"), "Cross-environment logs")
        try:
            live.tls(domain="api")
        except subprocess.CalledProcessError as exc:
            require(b"CERTIFICATE_VERIFY_FAILED" in exc.stderr, "Wrong TLS rejection reason")
        else:
            raise AssertionError("Wrong-domain TLS accepted")
        logs = ctl.logs(op(scope), "api")
        require(any(row.get("status") == 200 for row in logs), "Missing versioned API logs")
        write(output / "h02.json", {"wrong_domain_rejected": True, "logs": logs})
        switch = live.switch
        live.switch = interrupted
        try:
            ctl.deploy(deploy_op, r42)
        except InterruptedError:
            require(live.read_route() == live.target(r42), "No observed switch")
        else:
            raise AssertionError("Reply loss not exercised")

    live = DockerHost(scope, env, built)
    with locked(output / "dev") as (state, journal):
        ctl = HostManager(live, state=state, journal=journal, guard=guard)
        second = ctl.deploy(deploy_op, r42)
        require(ctl.deploy(deploy_op, r42) == second, "Duplicate deployment")
        changed = [s for s in second["services"] if first["services"][s] != second["services"][s]]
        require(changed == ["api"] and len(live.inventory()) == 8, "Rollout affected unrelated services")
        restarted = ctl.restart(restart_op, "api")
        require(
            ctl.restart(restart_op, "api") == restarted and ctl.inspect(op(scope)) == restarted,
            "A restart ran twice",
        )
        require(live.tls()["orders"] == [[1121, "shipped"]], "Data changed")
        base42 = ctl.publish_base(op(scope), 42, live.development_point(r42))
        old_health = live.health

        def crashed(rev):
            live.docker("stop", "-t", "1", live.inventory()[live.target(rev)])
            old_health(rev)

        live.health = crashed
        failed = ctl.deploy(op(scope), r43)
        live.health = old_health
        require(
            failed.get("rejected") == r43["id"] and live.tls()["version"] == 42,
            "Failed health check received traffic",
        )
        require(ctl.recommended("northwind") == base42, "Failed deployment promoted")
        write(output / "h03.json", dict(reconciled=second, restarted=restarted, failed=failed))
        third = ctl.deploy(op(scope), r43)
        base43 = ctl.publish_base(op(scope), 43, live.development_point(r43))
        require(ctl.recommended("northwind") == base43, "Missing recommendation")

    rebuilt_dir = temporary / "rebuild"
    rebuilt_dir.mkdir(mode=0o700)
    rebuilt = DockerHost(("northwind", "rebuilt", 1), rebuilt_dir, built)
    cleanup.callback(rebuilt.close)
    with locked(output / "rebuilt") as (state, journal):
        ctl = HostManager(rebuilt, state=state, journal=journal, guard=guard)
        fresh = ctl.ensure(op(rebuilt.scope), base43["revision"])
        require(
            rebuilt.tls()["orders"] == []
            and all(rebuilt.creds[key] != live.creds[key] for key in rebuilt.creds),
            "Data or credential reuse",
        )
        seed(rebuilt)
        require(
            rebuilt.development_point(base43["revision"])["seed"] == base43["seed"],
            "Seed did not reproduce",
        )
        write(
            output / "h04.json",
            dict(
                bases=[base42, base43],
                active=third,
                rebuilt=fresh,
                fresh_credentials=True,
                synthetic_seed_rebuilt=True,
            ),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-docker", action="store_true", required=True)
    parser.parse_args()
    (ROOT / "output").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=ROOT / "output", prefix="hub-host-"))
    print(output, flush=True)
    files = [
        *ROOT.glob("server/hub_host*.py"),
        *ROOT.glob("scripts/hub_host*.py"),
        ROOT / "server/hub_build.py",
        ROOT / "scripts/hub_orders.py",
    ]
    report = dict(
        head=command("git", "rev-parse", "HEAD"),
        changes=command("git", "status", "--short", "-uall").splitlines(),
        sha256={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        local_passed=False,
        physical_host="unverified",
        virtax_point="unverified",
        public_domain="unverified",
        production="out_of_scope",
    )
    try:
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as cleanup:
            built = images(cleanup)
            exercise(output, Path(temp), cleanup, built)
        report.update(local_passed=True, cleaned=True)
    finally:
        write(output / "summary.json", report)


if __name__ == "__main__":
    main()
