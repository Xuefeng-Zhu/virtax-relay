"""Only the synthetic refund EFI copy installs this fixed, local-only workload."""

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

VARIANTS = ("original", "candidate1", "candidate2")
APP = Path("/opt/northwind")
STORE = Path("/var/lib/relay-lab")
LAN = "refund-only"
FILES = ("app.py", "worker.py", "test_refund.py", "migration.sql")
READ = """SELECT json_build_object(
'orders',(SELECT json_agg(json_build_array(id,state) ORDER BY id) FROM refund_orders),
'ledger',(SELECT coalesce(json_agg(json_build_array(order_id,amount,request_id)
 ORDER BY request_id),'[]') FROM refunds),
'processed_ids',(SELECT coalesce(json_agg(json_build_array(order_id,request_id)
 ORDER BY request_id),'[]') FROM effects))"""
GET = """from urllib.request import urlopen
print(urlopen('http://127.0.0.1:8080/',timeout=3).read().decode())"""


def inputs():
    """Called on the controller only. No repository, model or network input in the guest."""
    from scripts.hub_refund_lab import SCHEMA, fixture

    return json.dumps(
        dict(
            schema=SCHEMA.decode(),
            variants={name: {k: v.decode() for k, v in fixture(name).items()} for name in VARIANTS},
        ),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def require(ok):
    if not ok:
        raise ValueError("Unexpected refund fixture state")


def snapshot(sql, redis):
    def counters():
        queued, done = redis("LLEN", "refunds"), redis("GET", "done") or "0"
        require(all(re.fullmatch("[0-9]+", v) for v in (queued, done)))
        return int(queued), int(done)

    before = counters()
    sample = json.loads(sql(READ))
    require(
        counters() == before
        and all(isinstance(sample.get(k), list) for k in ("orders", "ledger", "processed_ids"))
    )
    return dict(
        orders=sample["orders"],
        ledger=sample["ledger"],
        processed_ids=sample["processed_ids"],
        effects=len(sample["processed_ids"]),
        refunds=len(sample["ledger"]),
        queue=before[0],
        done=before[1],
    )


def tree(files):
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    return hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _launch(name, image):
    env = {"PATH": "/usr/bin:/bin"}
    flags = []
    if name in ("api", "worker"):
        env.update(
            PGPASSWORD=(STORE / "db").read_text().strip(),
            QUEUE_PASSWORD=(STORE / "cache").read_text().strip(),
            API_VERSION="41",
        )
        flags = ["-e", "PGPASSWORD", "-e", "QUEUE_PASSWORD", "-e", "API_VERSION"]
    script = {"api": "app.py", "worker": "worker.py", "web": "web.py"}[name]
    cmd = [
        "/usr/bin/docker",
        "--host",
        "unix:///var/run/docker.sock",
        "run",
        "--pull=never",
        "--detach",
        "--network",
        LAN,
        "--network-alias",
        name,
        "--name",
        "refund-" + name,
        "--user",
        "65534",
        "--workdir",
        "/refund",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-v",
        "/opt/northwind/lib:/lib-app:ro",
        "-e",
        "PYTHONPATH=/lib-app",
        *flags,
        image,
        "python",
        "-B",
        "-u",
        script,
    ]
    subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=9)


def install(files, image, docker, sql):
    require(re.fullmatch("sha256:[0-9a-f]{64}", image))
    require(docker("image", "inspect", "-f", "{{.Id}}", image) == image)
    for _ in range(2):
        sql(files["migration.sql"].decode())
    docker("network", "create", "--internal", LAN)
    require(docker("network", "inspect", "-f", "{{.Internal}}", LAN) == "true")
    for service in ("pg", "redis"):
        docker("network", "connect", "--alias", service, LAN, "northwind-" + service)
    for name in ("api", "worker", "web"):
        _launch(name, image)
        info = json.loads(
            docker(
                "inspect",
                "-f",
                "[{{json .Image}},{{json .NetworkSettings.Networks}},{{json .State.Running}}]",
                "refund-" + name,
            )
        )
        require(info[0] == image and set(info[1]) == {LAN} and info[2] is True)
    # Do not trust a tag or the proposed files alone.
    sums = docker("exec", "refund-api", "sha256sum", *FILES)
    require(sums.splitlines() == [hashlib.sha256(files[k]).hexdigest() + "  " + k for k in FILES])
    until = time.monotonic() + 6
    while True:
        try:
            page = docker("exec", "refund-web", "python", "-c", GET)
            require("1105</td><td>paid" in page and "1106</td><td>paid" in page)
            return dict(image=image, tree=tree(files), migration=True)
        except subprocess.CalledProcessError:
            require(time.monotonic() < until)
            time.sleep(0.15)


def exercise(docker, sql, redis):
    answer = json.loads(docker("exec", "refund-api", "python", "-B", "test_refund.py", "--report"))
    observed = snapshot(sql, redis)
    page = docker("exec", "refund-web", "python", "-c", GET)
    logs = docker("logs", "refund-worker").splitlines()
    return dict(
        observed,
        accepted=answer["accepted"],
        test_passed=answer["passed"],
        worker_log=logs,
        processed=len(logs),
        page="1105</td><td>refunded" in page and "1106</td><td>paid" in page,
    )


def handle(action, arg, docker, sql, redis):
    require(
        os.geteuid() == 0
        and Path.cwd() == APP
        and Path("/etc/hostname").read_text().strip() == "northwind-efi"
    )
    if action == "refund-state" and arg == "":
        return snapshot(sql, redis)
    if action == "refund-exercise" and arg == "":
        return exercise(docker, sql, redis)
    data = json.loads((APP / "refund-inputs.json").read_bytes())
    if action == "refund-seed" and arg == "":
        sql(data["schema"])
        return snapshot(sql, redis)
    require(action in ("refund-build", "refund-install") and arg in VARIANTS)
    files = {k: v.encode() for k, v in data["variants"][arg].items()}
    require(set(files) == set(FILES))
    marker = STORE / ("refund-" + arg)
    if action == "refund-build":
        from hub_virtax_refund_build import build

        image = build(files)
        require(re.fullmatch("sha256:[0-9a-f]{64}", image))
        if marker.exists():
            require(marker.read_text() == image)
        else:
            with marker.open("x") as f:
                f.write(image)
        return dict(image=image, tree=tree(files))
    return install(files, marker.read_text(), docker, sql)
