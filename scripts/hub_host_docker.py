"""Bounded Northwind Docker runtime. Only local images, private DNS, disposable credentials."""

import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from server.hub_build import SERVICES, digest, northwind_services, revision
from server.hub_host import Unhealthy, require

GATEWAY = Path(__file__).with_name("hub_host_gateway.py")
BOOT = """import os,time
while not os.path.exists('/tmp/tls-ready'):
    time.sleep(0.05)
"""
INSTALL = """import os,json,sys,pathlib
os.umask(0o077)
cert,key = json.load(sys.stdin)
pathlib.Path('/tmp/server.crt').write_text(cert)
pathlib.Path('/tmp/server.key').write_text(key)
pathlib.Path('/tmp/tls-ready').touch()
"""
CLIENT = """import json,sys,ssl,urllib.request
domain,ca,body = json.load(sys.stdin)
with urllib.request.urlopen('https://' + domain + ':8443/orders',
        data=json.dumps(body).encode() if body else None, timeout=6,
        context=ssl.create_default_context(cadata=ca)) as response:
    print(response.read().decode())
"""


def command(*args, data=None, env=None, cwd=None, timeout=45):
    return (
        subprocess.run(
            args, cwd=cwd, capture_output=True, input=data, env=env, check=True, timeout=timeout
        )
        .stdout.decode()
        .strip()
    )


def local_endpoint():
    require(not os.getenv("DOCKER_HOST"), "Local Docker required")
    endpoint = command("docker", "context", "inspect", "-f", "{{.Endpoints.docker.Host}}")
    require(endpoint.startswith("unix:///"), "Local Docker required")
    return endpoint


def wait(probe, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if result := probe():
                return result
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise Unhealthy("Northwind readiness timed out")


def certificate(directory, domain, *, days=1):
    """Ephemeral test CA. Never add it to any trust store."""

    def openssl(*args):
        command("openssl", *args, cwd=directory)

    (directory / "ca.cnf").write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=ca_cert\n[dn]\n[ca_cert]\n"
        "basicConstraints=critical,CA:TRUE,pathlen:0\n"
        "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
    )
    openssl(
        "req",
        "-x509",
        "-config",
        "ca.cnf",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        str(days),
        "-subj",
        "/CN=Relay disposable CA",
        "-keyout",
        "ca.key",
        "-out",
        "ca.crt",
    )
    openssl(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=" + domain,
        "-keyout",
        "server.key",
        "-out",
        "server.csr",
    )
    (directory / "extensions").write_text(
        "subjectAltName=DNS:" + domain + "\nextendedKeyUsage=serverAuth\n"
        "authorityKeyIdentifier=keyid:always\nbasicConstraints=critical,CA:FALSE\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        "server.csr",
        "-CA",
        "ca.crt",
        "-CAkey",
        "ca.key",
        "-CAcreateserial",
        "-days",
        str(days),
        "-extfile",
        "extensions",
        "-out",
        "server.crt",
    )


class GatewayReader:
    """Read a bounded request sample without loading a runtime's private files."""

    def __init__(self, scope, name):
        require(re.fullmatch(r"relay-h-[0-9a-f]{16}", name), "Expected a private runtime name")
        self.scope, self.name = scope, name
        self.endpoint = local_endpoint()
        self._pin_gateway()

    def _pin_gateway(self):
        self._gateway_source = GATEWAY.read_text()
        self._gateway_version = digest(BOOT + self._gateway_source)

    def docker(self, *args, **kwargs):
        return command("docker", "--host", self.endpoint, *args, **kwargs)

    def _route(self, gateway):
        raw = self.docker("exec", gateway, "cat", "/tmp/active", timeout=3)
        if re.fullmatch(r"api-[0-9a-f]{16}", raw):
            return raw, None
        row = json.loads(raw)
        require(re.fullmatch("[0-9a-f]{32}", row["epoch"]), "Missing gateway epoch")
        return row["target"], row["epoch"]

    def gateway_binding(self, target, services):
        """Bind the sampled route to the original container IDs, images and boot times."""
        require(target == "api-" + services["api"]["version"][:16], "Unexpected API route")
        names = [self.name + "-" + alias for alias in ("gateway", target, "web")]
        rows = self.docker(
            "inspect",
            "--type",
            "container",
            "-f",
            "{{.Id}} {{.State.Running}} {{.State.StartedAt}} {{.Image}} "
            '{{index .Config.Labels "hub.version"}} {{index .Config.Labels "hub.scope"}}',
            *names,
            timeout=3,
        ).splitlines()
        ids = {}
        for name, line in zip(("gateway", "api", "web"), rows, strict=True):
            cid, running, started, _, version, scope = line.split()
            require(
                running == "true" and scope == digest(self.scope) and re.fullmatch("[0-9a-f]{64}", cid),
                "Gateway environment changed",
            )
            if name == "gateway":
                require(version == self._gateway_version, "Unverified gateway")
            else:
                service = services[name]
                require(
                    (cid, started, version)
                    == (service["container_id"], service["started"], service["version"]),
                    "Gateway target changed",
                )
            ids[name] = cid
        current, epoch = self._route(ids["gateway"])
        require(current == target and epoch, "Gateway route changed")
        return dict(container_id=ids["gateway"], epoch=epoch, inventory=digest(rows))

    def request_samples(self, actual):
        def verify():
            binding = self.gateway_binding(actual["target"], actual["services"])
            require(binding == actual["gateway"], "Deployment changed during gateway sampling")
            return binding["container_id"]

        cid = verify()
        lines = self.docker("logs", "--tail", "200", cid, timeout=3).splitlines()
        verify()
        return lines


class DockerHost(GatewayReader):
    """The runtime directory is private and local to one generation. Serialize calls via the manager."""

    def __init__(self, scope, directory, images, *, certificate_days=1):
        self.endpoint = local_endpoint()
        self._pin_gateway()
        self.scope = scope
        self.images, self.directory = dict(images), directory
        secrets_file = directory / "credentials.json"
        if not secrets_file.exists():
            data = {
                "project": list(scope),
                "key": secrets.token_hex(8),
                "pg": secrets.token_hex(32),
                "redis": secrets.token_hex(32),
            }
            with secrets_file.open("x") as out:
                os.fchmod(out.fileno(), 0o600)
                json.dump(data, out)
        data = json.loads(secrets_file.read_text())
        require(data["project"] == list(scope), "Wrong runtime directory")
        self.name = "relay-h-" + data["key"]
        self.label = "relay.hub.host=" + self.name
        self.domain = self.name + ".northwind.test"
        self.creds = {"secret://orders-pg/1": data["pg"], "secret://orders-redis/1": data["redis"]}
        if not (directory / "server.crt").exists():
            certificate(directory, self.domain, days=certificate_days)

    def inventory(self):
        output = self.docker(
            "ps", "-a", "--no-trunc", "--filter", "label=" + self.label, "--format", "{{.Names}} {{.ID}}"
        )
        prefix = self.name + "-"
        result = {}
        for line in output.splitlines():
            name, ident = line.split()
            require(name.startswith(prefix), "Unexpected owned container")
            result[name[len(prefix) :]] = ident
        return result

    def volumes(self):
        return self.docker("volume", "ls", "-q", "--filter", "label=" + self.label).splitlines()

    def networks(self):
        return self.docker(
            "network", "ls", "--no-trunc", "-q", "--filter", "label=" + self.label
        ).splitlines()

    def _private(self):
        self._network()
        for service in ("pg", "redis"):
            name = self.name + "-" + service
            if name not in self.volumes():
                self.docker("volume", "create", "--label", self.label, name)
            require(name in self.volumes(), "Foreign data volume")

    def _network(self):
        if not self.networks():
            self.docker("network", "create", "--internal", "--label", self.label, self.name)
        require(
            len(self.networks()) == 1
            and self.docker(
                "network", "inspect", "--format", "{{.Internal}} {{.Name}}", self.networks()[0]
            )
            == "true " + self.name,
            "Wrong network",
        )

    def _exec(self, alias, *args, data=None):
        return self.docker("exec", "-i", self.inventory()[alias], *args, data=data)

    def _image_ref(self, image):
        return image

    def _start(self, alias, image, args, env, *, flags=(), version):
        image = self._image_ref(image)
        current = self.inventory().get(alias)
        if current:
            observed = self.docker(
                "inspect", "-f", '{{.Config.Image}} {{index .Config.Labels "hub.version"}}', current
            )
            require(observed == image + " " + version, "Existing container has another revision")
            if self.docker("inspect", "-f", "{{.State.Running}}", current) != "true":
                self.docker("start", current)
            return
        exports = [entry for key in env for entry in ("-e", key)]
        self.docker(
            "run",
            "-d",
            "--pull=never",
            "--name",
            self.name + "-" + alias,
            "--label",
            self.label,
            "--label",
            "hub.version=" + version,
            "--label",
            "hub.scope=" + digest(self.scope),
            "--network",
            self.name,
            "--network-alias",
            alias,
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--pids-limit",
            "256",
            *flags,
            *exports,
            image,
            *args,
            env={**os.environ, **env},
        )

    @staticmethod
    def target(rev):
        return "api-" + digest(rev["services"]["api"])[:16]

    @staticmethod
    def version(rev):
        return int(rev["services"]["api"]["config_refs"]["API_VERSION"].split("/")[-1])

    def validate(self, rev):
        expected = revision(northwind_services(self.images, self.version(rev)))
        require(rev == expected, "Only the approved synthetic Northwind revision may run")

    def start(self, rev, service):
        self.validate(rev)
        spec = rev["services"][service]
        alias = self.target(rev) if service == "api" else service
        env = {k: self.creds.get(v, v.split("/")[-1]) for k, v in spec["config_refs"].items()}
        paths = {"pg": "/var/lib/postgresql/data", "redis": "/data"}
        flags = self._data_mount(service, paths[service]) if service in paths else ()
        self._start(alias, spec["image"], spec["command"], env, flags=flags, version=digest(spec))

    def _data_mount(self, service, destination):
        return "--volume", self.name + "-" + service + ":" + destination

    def _gateway(self, action, *args):
        cid = self.inventory()["gateway"]
        tags = self.docker(
            "inspect",
            "-f",
            '{{index .Config.Labels "hub.version"}} {{index .Config.Labels "hub.scope"}}',
            cid,
        )
        require(tags == self._gateway_version + " " + digest(self.scope), "Unverified gateway")
        return self.docker("exec", "-i", cid, "python", "-B", "-c", self._gateway_source, action, *args)

    def _sql(self, sql):
        return self._exec("pg", "psql", "-XAtq", "-U", "orders", "-v", "ON_ERROR_STOP=1", "-c", sql)

    def _migration(self):
        # One fixed migration in one transaction, safe on lost responses and concurrent workers.
        self._sql("""BEGIN;
            SELECT pg_advisory_xact_lock(819420);
            CREATE TABLE IF NOT EXISTS relay_migrations (id text PRIMARY KEY);
            DO $$ BEGIN
                INSERT INTO relay_migrations VALUES ('orders-v1') ON CONFLICT DO NOTHING;
                IF FOUND THEN
                    CREATE TABLE IF NOT EXISTS orders (
                        id integer PRIMARY KEY, format integer NOT NULL, state text NOT NULL DEFAULT 'ready'
                    );
                END IF;
            END $$;
            COMMIT;""")

    def read_route(self):
        return self._gateway("read")

    def recovery_host(self):
        # Local controller profile only. This name is not physical placement evidence.
        return self.name

    def recovery_formats(self, old, new):
        """Read live compatibility without changing migrations, rows or queued work."""
        self.validate(old)
        self.validate(new)
        require(self.read_route() == self.target(old), "Unexpected source")
        if self._gateway("writable") != "open":
            return {}
        if self._sql("SELECT id FROM relay_migrations ORDER BY id") != "orders-v1":
            return {}
        schema = self._sql(
            """SELECT column_name,data_type FROM information_schema.columns
            WHERE table_schema='public' AND table_name='orders' ORDER BY ordinal_position"""
        )
        if schema.splitlines() != ["id|integer", "format|integer", "state|text"]:
            return {}
        if (
            self._sql(
                """SELECT EXISTS(SELECT 1 FROM orders
            WHERE state IN ('ready','queued') AND format IS DISTINCT FROM 1)"""
            )
            != "f"
        ):
            return {}
        # A bounded read of the pending queue. Quarantined dead letters stay untouched.
        check = """local length = redis.call('LLEN', 'dispatch')
if length > 256 then return 0 end
for _,raw in ipairs(redis.call('LRANGE', 'dispatch', 0, -1)) do
    if string.len(raw) > 128 then return 0 end
    local ok, msg = pcall(cjson.decode, raw)
    if not ok or type(msg) ~= 'table' or msg.format ~= 1 or type(msg.order_id) ~= 'number'
        or msg.order_id < 1 or msg.order_id >= 1000000 or msg.order_id % 1 ~= 0 then return 0 end
end
return 1"""
        if self._exec("redis", "redis-cli", "--raw", "EVAL_RO", check, "0") != "1":
            return {}
        return {"migration": ["orders-v1"] * 2, "queue": ["dispatch-v1"] * 2, "data": ["rows-v1"] * 2}

    def hold(self, route):
        require(self._gateway("hold", route) == "held", "Unconfirmed route hold")
        owned = self.inventory()
        writers = [owned[name] for name in ("cron", "worker")]
        self.docker("stop", "-t", "3", *writers)
        states = self.docker("inspect", "-f", "{{.State.Running}}", *writers)
        require(states.splitlines() == ["false", "false"], "Unconfirmed application hold")

    def pause_recovery(self, source):
        return self._gateway("pause", source)

    def switch(self, old, new, *, deadline=None):
        version = self.docker(
            "inspect", "-f", '{{index .Config.Labels "hub.version"}}', self.inventory()[new]
        )
        require(new == "api-" + version[:16], "Mismatched API target")
        target = self._exec(new, "python", "-c", "import os; print(os.environ['API_VERSION'])")
        self._gateway("switch", old, new, target, *([deadline] if deadline is not None else []))

    def discard(self, alias):
        require(
            re.fullmatch("api-[0-9a-f]{16}", alias) and self.read_route() != alias,
            "Refusing to remove a routed API",
        )
        if cid := self.inventory().get(alias):
            require(self._gateway("drain", alias) == "drained", "Drain not confirmed")
            self.docker("rm", "-fv", cid)

    def prepare(self, rev):
        self.validate(rev)
        self._migration()
        self.start(rev, "api")
        self.health(rev)

    def health(self, rev):
        target = self.target(rev)
        check = """import json,sys,urllib.request
with urllib.request.urlopen("http://" + sys.argv[1] + ":8000/orders", timeout=3) as r:
    print(json.load(r)["version"])
"""
        wait(lambda: self._exec("observer", "python", "-c", check, target) == str(self.version(rev)), 8)

    def ensure(self, rev):
        self.validate(rev)
        self._private()
        self.start(rev, "pg")
        self.start(rev, "redis")
        wait(lambda: self._exec("pg", "pg_isready", "-h", "127.0.0.1", "-U", "orders"))
        wait(lambda: self._exec("redis", "redis-cli", "ping") == "PONG")
        self._start("observer", self.images["observer"], [], {}, version=self.images["observer"])
        code = BOOT + self._gateway_source
        self._start(
            "gateway",
            self.images["web"],
            ["python", "-B", "-u", "-c", code, "run"],
            {"LAB_DOMAIN": self.domain},
            flags=("--network-alias", "api", "--network-alias", self.domain),
            version=self._gateway_version,
        )
        pair = [(self.directory / name).read_text() for name in ("server.crt", "server.key")]
        self._exec("gateway", "python", "-c", INSTALL, data=json.dumps(pair).encode())
        self.prepare(rev)
        if not self.read_route():
            self.switch("", self.target(rev))
        for name in ("web", "cron", "worker"):
            self.start(rev, name)

    def tls(self, data=None, *, domain=None):
        request = [domain or self.domain, (self.directory / "ca.crt").read_text(), data]
        result = self._exec("observer", "python", "-c", CLIENT, data=json.dumps(request).encode())
        return json.loads(result)

    def inspect(self, rev):
        self.validate(rev)
        target = self.read_route()
        require(target == self.target(rev), "Unexpected route")
        ids = self.inventory()
        services = {}
        for service in sorted(SERVICES):
            alias = target if service == "api" else service
            cid = ids[alias]
            actual = self.docker(
                "inspect",
                "-f",
                '{{.State.Running}} {{index .Config.Labels "hub.version"}} {{.State.StartedAt}} {{.Image}}',
                cid,
            )
            running, version, started, identity = actual.split()
            spec = rev["services"][service]
            ref = self._image_ref(spec["image"])
            expected = self.docker("image", "inspect", "-f", "{{.Id}}", ref)
            if running != "true" or version != digest(spec) or identity != expected:
                raise Unhealthy(f"{service} failed")
            services[service] = {
                "ready": True,
                "container_id": cid,
                "image": spec["image"],
                "version": version,
                "started": started,
            }
        first = wait(self.tls)

        def fresh():
            after = self.tls()
            return after["version"] == self.version(rev) and after["ticks"] > first["ticks"]

        wait(fresh)
        migrations = self._sql("SELECT id FROM relay_migrations ORDER BY id").splitlines()
        require(migrations == ["orders-v1"], "Unexpected schema history")
        return {
            "ready": True,
            "target": target,
            "gateway": self.gateway_binding(target, services),
            "services": services,
            "migrations": migrations,
            "domain": self.domain,
            "tls": True,
            "runtime": "local-docker",
            "vm": "unverified",
        }

    def alias(self, service):
        return self.read_route() if service == "api" else service

    def started(self, service):
        return self.docker(
            "inspect", "-f", "{{.State.StartedAt}}", self.inventory()[self.alias(service)]
        )

    def restart(self, service):
        alias = self.alias(service)
        cid = self.inventory()[alias]
        if service != "api":
            self.docker("restart", "-t", "3", cid)
            return
        deadline = self._gateway("pause", alias)
        try:
            self.docker("restart", "-t", "1", cid)
            wait(
                lambda: (
                    self._exec(
                        alias,
                        "python",
                        "-c",
                        "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8000/orders').status)",
                    )
                    == "200"
                ),
                5,
            )
        finally:
            self._gateway("resume", alias, deadline)

    def logs(self, service):
        alias = self.alias(service)
        cid = self.inventory()[alias]
        version = self.docker("inspect", "-f", '{{index .Config.Labels "hub.version"}}', cid)
        records = [{"event": "started", "at": self.started(service), "version": version}]
        if service in ("web", "api"):
            gateway = self.inventory()["gateway"]
            route, epoch = self._route(gateway)
            require(service == "web" or route == alias, "Gateway route changed")
            for line in self.docker("logs", "--tail", "200", gateway).splitlines():
                row = json.loads(line)
                if row["target"] == alias and row.get("epoch") == epoch:
                    records.append(
                        dict(target=alias, method=row["method"], status=row["status"], version=version)
                    )
            require(self._route(gateway) == (route, epoch), "Gateway route changed")
        return records

    def development_point(self, rev):
        require(
            self._sql("SELECT id,state FROM orders ORDER BY id") == "1121|shipped", "Unexpected seed"
        )
        require(
            self._exec("redis", "redis-cli", "--raw", "hgetall", "status") == "1121\nshipped",
            "Unexpected development cache",
        )
        return {
            "kind": "local-rebuild",
            "seed": "northwind-standard-1121",
            "revision_id": rev["id"],
            "point_id": "seed_" + digest([self.scope, rev["digest"], "1121"]),
        }

    def verify_point(self, point, rev):
        self.validate(rev)
        return point == self.development_point(rev)

    def close(self):
        for cid in self.inventory().values():
            self.docker("rm", "-fv", cid)
        for network in self.networks():
            self.docker("network", "rm", network)
        for volume in self.volumes():
            self.docker("volume", "rm", volume)
        require(
            not self.inventory() and not self.networks() and not self.volumes(), "Incomplete cleanup"
        )
