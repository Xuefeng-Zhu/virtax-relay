"""Only for an offline, freshly mounted official EFI image on the private lab builder."""

import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path

# W1 remains reproducible. Only the Docker guest runs the corrected producer.
W1_CRON = "35d53e3561b988078351256e982f746d62f147f3179faa40cc583da2078daa6c"
COMMITTED_CRON = "034767c1614dd08f5834640fbaff67e4ba66fed09e5c001022bfb5ac88dfc619"

PREPARE = """#!/bin/bash
set -eu
udevadm settle
test "$(cat /sys/class/block/vda/serial)" = boot
install -d -m 700 /var/lib/relay-lab
for name in postgres redis; do
    disk=
    for dev in vdb vdc; do
        if [[ $(cat "/sys/class/block/$dev/serial") == "$name" ]]; then
            [[ -z $disk ]]
            disk=/dev/$dev
        fi
    done
    [[ -b $disk && $(blkid -s TYPE -o value "$disk") == ext4 ]]
    dest=/srv/northwind/$name
    mkdir -p "$dest"
    mount -t ext4 -o nodev,nosuid,noexec "$disk" "$dest"
    install -d -m 700 -o "$name" -g "$name" "$dest/data"
done
install -d -m 755 -o postgres -g postgres /run/postgresql
dir=/srv/northwind/postgres/data
if [[ ! -f $dir/PG_VERSION ]]; then
    runuser -u postgres -- /usr/lib/postgresql/18/bin/initdb -D "$dir" -U orders --auth-local=trust --auth-host=trust --no-locale --encoding=UTF8
fi
"""
DATABASE = """#!/bin/bash
set -eu
for n in {1..90}; do
    if pg_isready -q -U orders -d postgres; then
        if ! psql -U orders -d postgres -XAtqc "select 1 from pg_database where datname='orders'" | grep -q 1; then
            createdb -U orders orders
        fi
        exit 0
    fi
    sleep 1
done
exit 1
"""
API = """#!/usr/bin/python3
import urllib.request, json, time
for i in range(90):
    try:
        with urllib.request.urlopen('http://api:8000/orders', timeout=2) as r:
            if json.load(r)['version']==42:
                break
    except Exception:
        time.sleep(0.5)
else:
    raise RuntimeError('API unavailable')
"""


def committed_producer(source: str) -> str:
    """Dedent the pipeline block so it runs after the transaction commits."""
    lines = source.splitlines(True)
    text = [s.rstrip("\r\n") for s in lines]
    anchors = (
        "while True:",
        "    with db.transaction():",
        "        with cache.pipeline() as queue:",
        "    time.sleep(0.25)",
    )
    found = []
    for anchor in anchors:
        hits = [i for i, s in enumerate(text) if s.strip() == anchor.strip()]
        if len(hits) != 1 or text[hits[0]] != anchor:
            raise ValueError("bad or duplicate anchor")
        found += hits
    w, t, p, s = found
    body = text[p + 1 : s]
    if not (
        t == w + 1 < p - 1
        and p < s
        and text[t + 1].startswith(("        rows=", "        rows ="))
        and all(not x.strip() or x.startswith(" " * 8) for x in text[t + 1 : p])
        and any(x.strip() for x in body)
        and all(not x.strip() or x.startswith(" " * 12) for x in body)
        and not any(q in x for x in body for q in ('"""', "'''"))
    ):
        raise ValueError("unexpected layout")
    compile(source, "<fixture>", "exec")
    lines[p:s] = [x[4:] if x.strip() else x for x in lines[p:s]]
    result = "".join(lines)
    compile(result, "<fixture>", "exec")
    return result


def stage_container_app(app):
    """Install the same producer bytes as the synchronous WAL trial."""
    original = (app / "cron.py").read_bytes()
    if sha256(original).hexdigest() != W1_CRON:
        raise ValueError("Expected the frozen W1 producer")
    producer = committed_producer(original.decode()).encode()
    if sha256(producer).hexdigest() != COMMITTED_CRON:
        raise ValueError("Unexpected guest producer")
    mounted = app / "app"
    mounted.mkdir(exist_ok=True)
    for name in ("api.py", "worker.py", "web.py", "sink.py"):
        shutil.copyfile(app / name, mounted / name)
    (mounted / "cron.py").write_bytes(producer)
    (app / "producer.sha256").write_text(f"{COMMITTED_CRON}  app/cron.py\n")


def install(root):
    if (
        not root.is_mount()
        or root.resolve() != Path.cwd() / "guest-root"
        or root.stat().st_dev == Path("/").stat().st_dev
    ):
        raise ValueError("Only the mounted, offline lab image is eligible")
    os.umask(0o022)
    units = root / "etc/systemd/system"
    wanted = units / "multi-user.target.wants"
    wanted.mkdir(exist_ok=True)
    for service in (
        "serial-getty@ttyS0.service",
        "postgresql.service",
        "redis-server.service",
        "ssh.socket",
        "ssh.service",
        "systemd-networkd-wait-online.service",
        "apt-daily.timer",
        "apt-daily-upgrade.timer",
        "snapd.service",
        "snapd.socket",
    ):
        path = units / service
        if path.is_symlink():
            path.unlink()
        path.symlink_to("/dev/null")
    (root / "etc/cloud/cloud-init.disabled").touch()
    (root / "etc/hostname").write_text("northwind-efi\n")
    (root / "etc/hosts").write_text(
        "127.0.0.1 localhost northwind-efi pg redis api observer web\n::1 localhost\n"
    )
    (root / "etc/machine-id").write_text("")
    (root / "etc/systemd/coredump.conf.d").mkdir(exist_ok=True)
    (root / "etc/systemd/coredump.conf.d/lab.conf").write_text(
        "[Coredump]\nStorage=none\nProcessSizeMax=0\n"
    )
    app = root / "opt/northwind"
    app.mkdir(parents=True, exist_ok=True)
    for name in ("api.py", "cron.py", "worker.py", "web.py", "sink.py", "hub_virtax_guest.py"):
        path = Path("scripts" if name == "hub_virtax_guest.py" else "fixture") / name
        (app / name).write_bytes(path.read_bytes())
        (app / name).chmod(0o644)
    for name, body in (("prepare", PREPARE), ("database", DATABASE), ("ready", API)):
        (app / name).write_text(body)
        (app / name).chmod(0o755)

    def unit(name, command, *, needs=(), user="nobody", extra=""):
        deps = " ".join("northwind-" + n + ".service" for n in needs)
        member = "northwind-" + name + ".service"
        (units / member).write_text(f"""[Unit]
Description=Northwind synthetic fixture {name}
After=local-fs.target {deps}
Requires={deps}
StartLimitIntervalSec=0

[Service]
User={user}
WorkingDirectory=/opt/northwind
LimitCORE=0
Environment=API_VERSION=42 QUEUE_PASSWORD= PGPASSWORD=
ExecStart={command}
TimeoutStartSec=180
{extra}
""")
        if not (wanted / member).is_symlink():
            (wanted / member).symlink_to("../" + member)

    if Path.cwd().name == "docker":
        stage_container_app(app)
        shutil.copytree(
            Path("cache").resolve(),
            app / "cache",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("*.log"),
        )
        shutil.copyfile("lan.json", app / "lan.json")
        shutil.copyfile("scripts/hub_virtax_containers.sh", app / "containers")
        (app / "containers").chmod(0o700)
        (root / "etc/docker").mkdir(exist_ok=True)
        (root / "etc/docker/daemon.json").write_text('{"features":{"containerd-snapshotter":false}}')
        unit(
            "containers",
            "/opt/northwind/containers",
            user="root",
            extra="Type=oneshot\nRemainAfterExit=yes\n[Unit]\nRequires=docker.service\nAfter=docker.service",
        )
        unit(
            "console",
            "/usr/bin/python3 -B -u hub_virtax_guest.py --northwind-efi-lab",
            user="root",
            extra="Restart=always\nRestartSec=2",
        )
        return
    unit("disks", "/opt/northwind/prepare", user="root", extra="Type=oneshot\nRemainAfterExit=yes")
    unit(
        "pg",
        "/usr/lib/postgresql/18/bin/postgres -D /srv/northwind/postgres/data -k /run/postgresql -h 127.0.0.1",
        user="postgres",
        needs=("disks",),
        extra="ExecStartPost=/opt/northwind/database",
    )
    unit(
        "redis",
        "/usr/bin/redis-server --bind 127.0.0.1 --dir /srv/northwind/redis/data --appendonly yes --appendfsync always --daemonize no",
        user="redis",
        needs=("disks",),
    )
    for name in ("api", "worker", "web", "cron", "observer"):
        script = "sink" if name == "observer" else name
        needs = ("pg", "redis") if name in ("api", "observer") else ("api",)
        extra = "ExecStartPost=/opt/northwind/ready\n" if name == "api" else ""
        unit(
            name,
            f"/usr/bin/python3 -B -u {script}.py",
            needs=needs,
            extra=extra + "Restart=always\nRestartSec=1",
        )
    unit(
        "console",
        "/usr/bin/python3 -B -u hub_virtax_guest.py --northwind-efi-lab --systemd",
        user="root",
        extra="Restart=always\nRestartSec=2",
    )


if __name__ == "__main__":
    install(Path(sys.argv[1]))
