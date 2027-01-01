"""Run only the two pinned shipping cases on an empty, private Northwind fork."""

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path("/opt/northwind")
STORE = Path("/var/lib/relay-lab")
HOSTNAME = Path("/etc/hostname")
CONDITIONAL = b'2 if version == 42 and request["shipping"] == "express" else 1'
ORDERS = "SELECT id,format,state FROM orders ORDER BY id"
GET = """from urllib.request import urlopen
print(urlopen('http://web:8080/',timeout=3).read().decode())"""
POST = """import json,sys
from urllib.request import urlopen
request = json.dumps({"id":int(sys.argv[1]), "shipping":sys.argv[2]}).encode()
print(urlopen('http://web:8080/orders',data=request,timeout=3).read().decode())"""
RECEIPTS = """from pathlib import Path
path = Path('/tmp/receipts.jsonl')
if path.exists():
    if path.stat().st_size > 4096: raise ValueError
    print(path.read_text())"""


def require(ok):
    if not ok:
        raise ValueError("Unexpected shipping fixture state")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def sources(variant, trees):
    files = {}
    for name in ("api.py", "cron.py"):
        path = ROOT / "app" / name
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4096)
        files[name] = path.read_bytes()
    # Verify the mounted bytes before replacing the known conditional. Even a
    # different expression yielding the same repaired bytes must be refused.
    hashes = {k: sha(v) for k, v in files.items()}
    require(sha(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()) == trees["original"])
    if variant == "fixed":
        require(files["api.py"].count(CONDITIONAL) == 1)
        files["api.py"] = files["api.py"].replace(CONDITIONAL, b"1")
    return files


def launch(image):
    # Keep the per-guest synthetic database credentials out of argv and logs.
    env = dict(
        PATH="/usr/bin:/bin",
        PGPASSWORD=(STORE / "db").read_text().strip(),
        QUEUE_PASSWORD=(STORE / "cache").read_text().strip(),
    )
    subprocess.run(
        [
            "/usr/bin/docker",
            "--host",
            "unix:///var/run/docker.sock",
            "run",
            "--pull=never",
            "--detach",
            "--network",
            "northwind",
            "--name",
            "northwind-api",
            "--network-alias",
            "api",
            "--user",
            "65534",
            "--workdir",
            "/case",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "-v",
            "/opt/northwind/lib:/lib-app:ro",
            "-e",
            "PYTHONPATH=/lib-app",
            "-e",
            "API_VERSION=42",
            "-e",
            "PGPASSWORD",
            "-e",
            "QUEUE_PASSWORD",
            image,
            "python",
            "-B",
            "-u",
            "api.py",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=env,
        timeout=9,
        check=True,
    )


def observer(docker, script, *args):
    return docker("exec", "northwind-observer", "python", "-c", script, *args)


def clean(docker, sql, redis):
    require(
        (STORE / "value").read_text() == "base"
        and sql("SELECT value FROM relay_probe WHERE id=1") == "base"
        and redis("GET", "relay-probe") == "base"
        and not sql("SHOW synchronous_standby_names")
        and not sql(ORDERS)
        and redis("EXISTS", "dispatch", "status", "dead") == "0"
        and not observer(docker, RECEIPTS)
    )


def install(image, files, docker):
    from hub_virtax_refund_build import BASE, _pack

    require(re.fullmatch("sha256:[0-9a-f]{64}", image))
    tag = "northwind-case:" + image.split(":")[1]
    require(docker("image", "inspect", "-f", "{{.Id}}", tag) == image)
    layers = [
        json.loads(docker("image", "inspect", "-f", "{{json .RootFS.Layers}}", name))
        for name in (BASE, image)
    ]
    require(layers[0] and layers[1] == [*layers[0], "sha256:" + sha(_pack(files, "case"))])
    # Only the API changes. Keep the existing Worker v17 stopped until its
    # original DNS alias routes to the replacement API via the original Web.
    docker("stop", "-t", "2", "northwind-worker", "northwind-api")
    docker("rename", "northwind-api", "northwind-prior-api")
    launch(image)
    info = json.loads(
        docker(
            "inspect",
            "-f",
            "[{{json .Image}},{{json .NetworkSettings.Networks}},{{json .State.Running}}]",
            "northwind-api",
        )
    )
    require(info[0] == image and set(info[1]) == {"northwind"} and info[2] is True)
    sums = docker("exec", "northwind-api", "sha256sum", *files)
    require(sums.splitlines() == [sha(data) + "  " + name for name, data in files.items()])
    end = time.monotonic() + 8
    while True:
        try:
            page = observer(docker, GET)
            require("API v42" in page and "<td>" not in page)
            break
        except subprocess.CalledProcessError:
            require(time.monotonic() < end)
            time.sleep(0.2)
    docker("start", "northwind-worker")


def carrier(raw, shipped):
    calls = {}
    last = 0
    for line in raw.splitlines():
        record = json.loads(line)
        order = record["id"]
        body = dict(id=order, key=f"ship-{order}")
        require(
            order in shipped
            and record["key"] == body["key"]
            and record["sha256"] == sha(json.dumps(body, sort_keys=True).encode())
            and record["at_ns"] > last
        )
        last = record["at_ns"]
        calls.setdefault(str(order), []).append(record["code"])
    require(calls == {str(order): [503, 200] for order in shipped})
    return calls


def exercise(variant, docker, sql, redis):
    created = []
    for order, shipping in ((7101, "express"), (7102, "standard"), (7101, "express")):
        reply = json.loads(observer(docker, POST, str(order), shipping))
        require(reply["id"] == order and reply["created"] is (len(created) < 2))
        created.append(reply["created"])
    fixed = variant == "fixed"
    expected = [[7101, 1, "shipped"] if fixed else [7101, 2, "incompatible"], [7102, 1, "shipped"]]
    end = time.monotonic() + 12
    while True:
        rows = sql(ORDERS).splitlines()
        if rows == ["|".join(map(str, r)) for r in expected]:
            break
        require(time.monotonic() < end)
        time.sleep(0.2)
    status = redis("HGETALL", "status").splitlines()
    require(len(status) == 4)
    cache = dict(zip(status[::2], status[1::2]))
    require(cache == {"7101": "shipped" if fixed else "pending", "7102": "shipped"})
    queue = redis("LLEN", "dispatch")
    dead = [json.loads(line) for line in redis("LRANGE", "dead", "0", "-1").splitlines()]
    require(queue == "0" and dead == ([] if fixed else [{"format": 2, "shipment_id": 7101}]))
    page = observer(docker, GET)
    require(
        "API v42" in page
        and page.count("<td>") == 4
        and all(f"<td>{i}</td><td>{state}</td>" in page for i, _, state in expected)
    )
    shipped = {i for i, _, state in expected if state == "shipped"}
    calls = carrier(observer(docker, RECEIPTS), shipped)
    require(docker("inspect", "-f", "{{.State.Running}}", "northwind-worker") == "true")
    return dict(
        created=created,
        postgres=expected,
        redis=cache,
        dead=dead,
        queue=int(queue),
        carrier=calls,
        page=True,
    )


def handle(action, arg, docker, sql, redis):
    require(
        os.geteuid() == 0
        and Path.cwd() == ROOT
        and HOSTNAME.read_text().strip() == "northwind-efi"
        and action in ("case-build", "case-exercise")
        and arg in ("original", "fixed")
    )
    from hub_virtax_refund_build import CASE_TREES, build

    files = sources(arg, CASE_TREES)
    clean(docker, sql, redis)
    marker = STORE / ("case-" + arg)
    if action == "case-build":
        image = build(files, case=arg)
        require(re.fullmatch("sha256:[a-f0-9]{64}", image))
        if marker.exists():
            require(marker.read_text() == image)
        else:
            with marker.open("x") as stream:
                stream.write(image)
        return dict(tree=CASE_TREES[arg], image=image)
    image = marker.read_text()
    install(image, files, docker)
    return dict(tree=CASE_TREES[arg], image=image, **exercise(arg, docker, sql, redis))
