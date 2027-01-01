"""Bootstrap and verify the PostgreSQL tier on three fresh, private Ubuntu lab hosts.

Run only in a dedicated peer-only network. See README.md for the deployment contract.
No resource creation, leader promotion, DCS edits or database repair in the observer.
"""

import argparse
import base64
import hmac
import ipaddress
import json
import os
import pwd
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CONF = Path("/etc/relay-ha")
UNITS = Path("/etc/systemd/system")
WORKER = Path("/home/ubuntu/.relay-ha")
DCS = "http://127.0.0.1:12379"
PROXY = "host=127.0.0.1 port=5433 connect_timeout=3 sslmode=require target_session_attrs=read-write"
VENDORS = ["etcd.service", "patroni.service", "postgresql.service", "haproxy.service"]


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def run(*argv, data=None, timeout=180):
    return (
        subprocess.run(
            argv, input=data, timeout=timeout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True
        )
        .stdout.decode()
        .strip()
    )


def write(path, content, user="root", mode=0o600):
    with path.open("x") as f:
        f.write(content)
        account = pwd.getpwnam(user)
        os.fchown(f.fileno(), account.pw_uid, account.pw_gid)
        os.fchmod(f.fileno(), mode)


def mkdir(path, user):
    path.mkdir(mode=0o700)
    account = pwd.getpwnam(user)
    os.chown(path, account.pw_uid, account.pw_gid)


def validate(nodes):
    require(len(set(nodes)) == len(nodes) == 3, "Three distinct addresses required")
    networks = [ipaddress.ip_network(x) for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    for addr in nodes:
        ip = ipaddress.IPv4Address(addr)
        require(any(ip in net for net in networks), "Use only private cluster addresses")


def install():
    require(not CONF.exists() and not WORKER.exists(), "Expected a fresh lab host")
    pgdir = Path("/var/lib/postgresql")
    require(
        not pgdir.exists() or (not pgdir.is_symlink() and not any(pgdir.iterdir())),
        "Existing PostgreSQL data",
    )
    for path in (
        "/var/lib/etcd",
        "/etc/haproxy",
        "/etc/patroni",
        "/var/lib/relay-pg",
        "/var/lib/relay-etcd",
    ):
        require(not Path(path).exists(), "Existing database or services detected")
    for name in ("relay-etcd", "relay-patroni", "relay-pg-router"):
        require(not (UNITS / (name + ".service")).exists(), "Service already configured")
    apt = ["apt-get", "-qq", "-y", "-o", "DPkg::Lock::Timeout=90", "--no-install-recommends", "install"]
    os.environ.update(DEBIAN_FRONTEND="noninteractive", NEEDRESTART_MODE="a")
    run("systemctl", "mask", "--runtime", *VENDORS)
    try:
        run(*apt, "postgresql-common")
        cfg = Path("/etc/postgresql-common/createcluster.conf")
        require(cfg.is_file() and not cfg.is_symlink(), "Unknown packaging configuration")
        with cfg.open("a") as file:
            file.write("\ncreate_main_cluster = false\n")
        run(
            *apt,
            "postgresql-18",
            "python3-etcd",
            "python3-psycopg2",
            "patroni",
            "etcd-server",
            "haproxy",
            "openssl",
        )
    finally:
        run("systemctl", "unmask", "--runtime", *VENDORS)
    run("systemctl", "disable", "--now", *VENDORS)
    require(not run("pg_lsclusters", "-h"), "Unexpected pre-existing PostgreSQL cluster")
    run("/usr/bin/python3", "-c", "import patroni.dcs.etcd3,psycopg2")


def service(name, user, command, after="network-online.target", extra=""):
    write(
        UNITS / ("relay-" + name + ".service"),
        f"""[Unit]
Description=Relay HA {name}
After={after}
Wants=network-online.target

[Service]
User={user}
ExecStart={command}
Restart=always
RestartSec=2
{extra}
[Install]
WantedBy=multi-user.target
""",
        mode=0o644,
    )


def etcd_command(index, nodes, token):
    peers = ",".join(f"pg{i}=https://{host}:12380" for i, host in enumerate(nodes))
    peer = f"https://{nodes[index]}:12380"
    return (
        "/usr/bin/etcd --data-dir=/var/lib/relay-etcd "
        f"--name=pg{index} --initial-cluster={peers} --initial-cluster-token={token} "
        f"--listen-peer-urls={peer} --initial-advertise-peer-urls={peer} --peer-auto-tls "
        f"--listen-client-urls={DCS} --advertise-client-urls={DCS}"
    )


def router(nodes):
    servers = "".join(
        f"    server pg{i} {host}:5432 check port 18008 inter 500ms rise 1 fall 2 on-marked-down shutdown-sessions\n"
        for i, host in enumerate(nodes)
    )
    return (
        """global
    maxconn 256
defaults
    mode tcp
    timeout connect 2s
    timeout check 1s
    timeout client 120s
    timeout server 120s
listen relay_pg
    bind 127.0.0.1:5433
    option httpchk OPTIONS /primary
    http-check expect status 200
"""
        + servers
    )


def patroni(index, nodes, secret):
    host = nodes[index]
    dcs = dict(
        ttl=20,
        loop_wait=2,
        retry_timeout=5,
        maximum_lag_on_failover=1048576,
        check_timeline=True,
        synchronous_mode=True,
        synchronous_mode_strict=True,
        synchronous_node_count=1,
        postgresql=dict(
            use_pg_rewind=True,
            use_slots=True,
            parameters=dict(
                synchronous_commit="on",
                wal_level="replica",
                wal_log_hints="on",
                max_wal_senders=10,
                max_replication_slots=10,
                shared_buffers="128MB",
                unix_socket_directories="/run/relay-pg",
                password_encryption="scram-sha-256",
                ssl="on",
                ssl_cert_file=str(CONF / "server.crt"),
                ssl_key_file=str(CONF / "server.key"),
            ),
        ),
    )
    hba = ["local all postgres peer"]
    for ip in nodes:
        hba.extend(
            [
                f"hostssl all postgres {ip}/32 scram-sha-256",
                f"hostssl replication replicator {ip}/32 scram-sha-256",
                f"hostssl postgres replicator {ip}/32 scram-sha-256",
                f"hostssl relay relay {ip}/32 scram-sha-256",
            ]
        )
    rest = f"{host}:18008"
    return dict(
        name=f"pg{index}",
        scope="ledger",
        namespace="/relay-ha/",
        etcd3={"proxy": DCS},
        restapi=dict(
            listen=rest,
            connect_address=rest,
            authentication=dict(username="admin", password=secret("rest")),
        ),
        bootstrap=dict(dcs=dcs, initdb=[{"encoding": "UTF8"}, {"locale": "C"}]),
        postgresql=dict(
            listen=f"{host}:5432",
            connect_address=f"{host}:5432",
            data_dir="/var/lib/relay-pg/data",
            bin_dir="/usr/lib/postgresql/18/bin",
            pgpass="/var/lib/relay-pg/pgpass",
            authentication=dict(
                replication=dict(
                    username="replicator", password=secret("replicator"), sslmode="require"
                ),
                superuser=dict(username="postgres", password=secret("postgres"), sslmode="require"),
            ),
            pg_hba=hba,
            basebackup={"checkpoint": "fast"},
        ),
        watchdog={"mode": "off"},
    )


def setup(index, nodes):
    validate(nodes)
    seed = sys.stdin.readline().strip()
    require(re.fullmatch("[0-9a-f]{64}", seed), "Supply a random 32-byte hex seed via stdin")
    addresses = json.loads(run("ip", "-j", "-4", "address", "show"))
    local = {entry["local"] for device in addresses for entry in device["addr_info"]}
    require(set(nodes) & local == {nodes[index]}, "Wrong static placement")

    def secret(role):
        return hmac.digest(bytes.fromhex(seed), role.encode(), "sha256").hex()

    install()
    os.umask(0o077)
    CONF.mkdir(mode=0o755)
    os.chmod(CONF, 0o755)
    mkdir(Path("/var/lib/relay-pg"), "postgres")
    mkdir(Path("/var/lib/relay-etcd"), "etcd")
    mkdir(WORKER, "ubuntu")
    run(
        "openssl",
        "req",
        "-x509",
        "-nodes",
        "-newkey",
        "rsa:2048",
        "-days",
        "2",
        "-subj",
        f"/CN=pg{index}",
        "-keyout",
        str(CONF / "server.key"),
        "-out",
        str(CONF / "server.crt"),
    )
    for name in ("server.crt", "server.key"):
        user = pwd.getpwnam("postgres")
        os.chown(CONF / name, user.pw_uid, user.pw_gid)
    write(CONF / "patroni.yml", json.dumps(patroni(index, nodes, secret)), "postgres")
    write(CONF / "layout.json", json.dumps(dict(local=index, nodes=nodes)))
    write(CONF / "router.cfg", router(nodes), "haproxy")
    write(WORKER / "pgpass", "127.0.0.1:5433:relay:relay:" + secret("relay") + "\n", "ubuntu")
    write(WORKER / "dsn", PROXY + f" dbname=relay user=relay passfile={WORKER}/pgpass\n", "ubuntu")
    run("haproxy", "-c", "-f", str(CONF / "router.cfg"))
    service("etcd", "etcd", etcd_command(index, nodes, secret("cluster-id")[:16]))
    service(
        "patroni",
        "postgres",
        f"/usr/bin/patroni {CONF}/patroni.yml",
        "relay-etcd.service network-online.target",
        "KillMode=process\nRuntimeDirectory=relay-pg\nRuntimeDirectoryMode=0700",
    )
    service("pg-router", "haproxy", f"/usr/sbin/haproxy -db -f {CONF}/router.cfg")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", "relay-etcd", "relay-pg-router")
    return {
        "configured": index,
        "packages": run(
            "dpkg-query", "-W", "patroni", "etcd-server", "postgresql-18", "haproxy"
        ).splitlines(),
    }


def request(url, body=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=3) as response:
        return json.load(response)


def start(index, nodes, primary):
    run("systemctl", "enable", "--now", "relay-patroni")
    if primary:
        deadline = time.monotonic() + 70
        while True:
            try:
                request(f"http://{nodes[index]}:18008/primary")
                break
            except OSError:
                require(time.monotonic() < deadline, "Primary did not bootstrap")
                time.sleep(1)
        # Only the initial account and empty database are created before standbys join.
        # No application traffic is admitted until all synchronous checks pass.
        password = (WORKER / "pgpass").read_text().strip().split(":")[-1]
        require(re.fullmatch("[0-9a-f]{64}", password), "Invalid bootstrap credential")
        ddl = f"""SET synchronous_commit=local;
CREATE ROLE relay LOGIN PASSWORD '{password}';
CREATE DATABASE relay OWNER relay;
"""
        run(
            "runuser",
            "-u",
            "postgres",
            "--",
            "/usr/lib/postgresql/18/bin/psql",
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "/run/relay-pg",
            "postgres",
            data=ddl.encode(),
            timeout=15,
        )
    return dict(started=index, bootstrap=primary)


def check(index, nodes, count):
    import psycopg2

    key = base64.b64encode(b"/relay-ha/ledger/leader").decode()
    elected = request(DCS + "/v3/kv/range", {"key": key})
    leader = base64.b64decode(elected["kvs"][0]["value"]).decode()
    require(leader in ("pg0", "pg1", "pg2"), "Unknown elected leader")
    password = json.loads((CONF / "patroni.yml").read_text())["postgresql"]["authentication"][
        "superuser"
    ]["password"]
    with (
        psycopg2.connect(PROXY, dbname="postgres", user="postgres", password=password) as db,
        db.cursor() as cur,
    ):
        cur.execute("""SELECT inet_server_addr(), pg_is_in_recovery(), pg_walfile_name(pg_current_wal_lsn()),
            current_setting('synchronous_commit'), (pg_control_system()).system_identifier""")
        address, replica, wal, commit, system = cur.fetchone()
        require(address == nodes[int(leader[-1])] and not replica and commit == "on", "Leader mismatch")
        cur.execute("SELECT application_name,state,sync_state FROM pg_stat_replication")
        rows = cur.fetchall()
    members = {f"pg{i}" for i in range(3)}
    streaming = {name for name, state, _ in rows if state == "streaming"}
    sync = {name for name, state, mode in rows if state == "streaming" and mode == "sync"}
    require(
        streaming <= members - {leader} and len(streaming) == count - 1 and len(sync) == 1,
        "Waiting for synchronous replication",
    )
    # During bootstrap Postgres briefly reports a synchronous standby while
    # Patroni is still assigning it. Only its DCS record makes it promotable.
    key = base64.b64encode(b"/relay-ha/ledger/sync").decode()
    recorded = request(DCS + "/v3/kv/range", {"key": key})
    state = json.loads(base64.b64decode(recorded["kvs"][0]["value"]))
    require(
        state.get("leader") == leader and state.get("sync_standby") in sync,
        "Waiting for committed standby",
    )
    with psycopg2.connect((WORKER / "dsn").read_text().strip()) as db, db.cursor() as cur:
        cur.execute(
            "SELECT inet_server_addr(), has_schema_privilege('public','CREATE'),current_setting('synchronous_commit')"
        )
        require(cur.fetchone() == (address, True, "on"), "Worker cannot use elected database")
    return dict(
        local=index,
        leader=int(leader[-1]),
        nodes=sorted(int(x[-1]) for x in streaming | {leader}),
        sync=sorted(int(x[-1]) for x in sync),
        timeline=int(wal[:8], 16),
        system_id=str(system),
        commit=commit,
        term=elected["header"]["raft_term"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    init = commands.add_parser("setup")
    init.add_argument("index", type=int, choices=range(3))
    init.add_argument("nodes", nargs=3)
    start_cmd = commands.add_parser("start")
    start_cmd.add_argument("--primary", action="store_true")
    status = commands.add_parser("check")
    status.add_argument("--members", type=int, choices=(2, 3), required=True)
    args = parser.parse_args()
    require(os.geteuid() == 0, "Run on a dedicated host as root")
    if args.mode == "setup":
        return setup(args.index, args.nodes)
    config = json.loads((CONF / "layout.json").read_text())
    if args.mode == "start":
        return start(config["local"], config["nodes"], args.primary)
    return check(config["local"], config["nodes"], args.members)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except Exception as exc:
        # Exclude server diagnostics, secret-bearing config and SQL from supervisor logs.
        code = type(exc).__name__
        if isinstance(exc, subprocess.CalledProcessError):
            code += f" ({Path(exc.cmd[0]).name}, {exc.returncode})"
        elif isinstance(exc, RuntimeError):
            code += " (" + str(exc) + ")"
        print(json.dumps(dict(error=code)), file=sys.stderr)
        sys.exit(1)
