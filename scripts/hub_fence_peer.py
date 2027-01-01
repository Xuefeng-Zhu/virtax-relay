"""Isolated R01 trial peer. Docker supplies fixed roles on private networks only."""

import hmac
import json
import os
import sys
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from server.hub.data_fence import PostgresFence, RedisFence
from server.hub.destinations import DeliverySink, Destinations, Ingress
from server.hub_host import HostIntent
from server.hub_recovery import CHANNELS, RecoveryCoordinator, require

PORT = 8114
ROOT = Path("/tmp/lab")
APP = {"a": (1, "a"), "b": (2, "b")}


def request(host, path="/", *, order=None, token=None):
    conn = HTTPConnection(host, PORT, timeout=5)
    try:
        if order is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, str(order), {"Authorization": "Bearer " + token})
        response = conn.getresponse()
        return response.status, json.loads(response.read(4096))
    finally:
        conn.close()


def reachable(name):
    try:
        code, response = request(name)
        return code == 200 and response == {"role": name, "revision": "v42"}
    except OSError:
        return False


def channels():
    import psycopg
    import redis

    protected = os.environ.get("PROTECTION") == "live"
    promoted = (ROOT / "promoted").exists()
    pg_host = ("standby" if promoted else "source") if protected else "pg"
    queue_host = ("replica" if promoted else "master") if protected else "redis"
    user = "postgres" if protected else "relay"

    def connect():
        return psycopg.connect(
            host=pg_host,
            dbname=user,
            user=user,
            password=os.environ["PG_PASS"],
            connect_timeout=3,
            options="-c statement_timeout=4000 -c lock_timeout=3000",
        )

    queue = redis.Redis(
        host=queue_host, password=os.environ["REDIS_PASS"], socket_connect_timeout=3, socket_timeout=3
    )

    def command(*args):
        try:
            return queue.execute_command(*args)
        except redis.RedisError:
            raise OSError("Queue unavailable") from None

    scope = (os.environ["SCOPE"], "production")
    return dict(
        storage=PostgresFence(connect, scope),
        route=Ingress(connect, scope),
        queue=RedisFence(command, scope),
        external=DeliverySink(connect, scope),
    )


def serve(role):
    destinations = channels() if role == "gates" else {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(200, dict(role=role, revision="v42"))

        def do_POST(self):
            channel = self.path.removeprefix("/")
            if role == "gates" and channel == "alert":
                if not hmac.compare_digest(
                    self.headers.get("Authorization", ""), "Bearer " + os.environ["CAP_NOTIFY"]
                ):
                    return self.send_error(403)
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 128:
                    return self.send_error(400)
                message = self.rfile.read(size).decode("ascii")
                with (ROOT / "alerts.jsonl").open("a") as stream:
                    stream.write(json.dumps({"reason": message, "generation": 1}) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                return self.reply(200, {"received": True})
            if channel not in destinations:
                return self.send_error(404)
            # Generation and host come from the assigned capability, never the payload.
            identity = next(
                (
                    value
                    for name, value in APP.items()
                    if hmac.compare_digest(
                        self.headers.get("Authorization", ""),
                        "Bearer " + os.environ["CAP_" + name.upper()],
                    )
                ),
                None,
            )
            if not identity:
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 9:
                return self.send_error(400)
            number = int(self.rfile.read(size))
            accepted = False
            with destinations["route"].admitted(*identity) as admitted:
                if admitted:
                    if channel == "route":
                        accepted = reachable(identity[1])
                    else:
                        accepted = destinations[channel].write(*identity, number)
            self.reply(200 if accepted else 409, {"accepted": accepted, "id": number})

    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


def probe(role, number):
    require(role in APP, "Expected a dedicated writer")
    token = os.environ["CAP_" + role.upper()]
    result = {}
    for channel in CHANNELS:
        code, row = request("gates", "/" + channel, order=number, token=token)
        require(code in (200, 409) and row == {"accepted": code == 200, "id": number}, "Unknown receipt")
        result[channel] = code == 200
    require(reachable("gates"), "Writer lost the data path")
    return dict(control=reachable("control"), accepted=result)


def verify_current(dest, evidence):
    """Bind the proof to this writable successor before opening any channel."""
    after = evidence["after"]
    with dest["storage"].client() as db:
        active = db.execute(
            """SELECT (pg_control_system()).system_identifier::text,
            (pg_control_checkpoint()).timeline_id, pg_is_in_recovery(),
            current_setting('synchronous_standby_names'), current_setting('synchronous_commit'),
            EXISTS (SELECT 1 FROM pg_stat_replication WHERE application_name=%s
              AND state='streaming' AND sync_state='sync' AND flush_lsn >= %s::pg_lsn)""",
            (after["receiver"], after["through"]),
        ).fetchone()
        rows = db.execute(
            """SELECT id,xid,format,state FROM relay_trial_order WHERE scope=%s ORDER BY seq""",
            (dest["storage"].key,),
        ).fetchall()
    require(
        active == (evidence["system_id"], after["timeline"], False, after["standby_names"], "on", True)
        and rows == [(o["id"], o["xid"], o["format"], o["state"]) for o in evidence["replica"]]
        and [r["timeline"] for r in evidence["receipts"]] == [1, 1, 2]
        and evidence["uncertain"]["timeline"] == 1
        and evidence["before_resync"]["timeline"] == 2
        and evidence["uncertain"]["id"] == 104
        and evidence["before_resync"]["id"] == 105
        and evidence["before_resync"]["xid"] == evidence["receipts"][-1]["xid"],
        "Storage evidence changed before takeover",
    )
    queue = dest["queue"]
    expected = evidence["redis"]["observation"]["after"]
    require(
        queue.writer() is None
        and queue.witness() == expected["keys"]["fence"]
        and queue.orders() == [(int(order), 1, "a") for order in expected["queue"]],
        "Recovered queue changed before takeover",
    )


def hub_command(backend, body):
    """Only the local operator can call this via docker exec on the controller."""
    require(
        os.environ.get("PROTECTION") == "live"
        and (ROOT / "promoted").exists()
        and body["trial"] == backend.scope[0],
        "Unbound recovery trial",
    )
    command = body["action"]
    op = HostIntent("hub", *backend.scope, 1, "local-lab", "local-only")
    if command == "writer":
        return backend.writer()
    if command == "witness":
        return backend.witness(body["channel"])
    if command == "capacity":
        return backend.capacity("b")
    if command == "healthy":
        return backend.healthy("v42")
    if command == "halt":
        return backend.halt(op)
    if command == "block":
        return backend.block(op, body["channel"], "b")
    if command == "notify":
        return backend.notify(body["reason"])
    require(command == "activate", "Unsupported Hub action")
    verify_current(backend.channels, body["proof"])
    backend.activate(op, "b", "v42")
    require(backend.writer() == (2, "b"), "Unconfirmed successor")
    for name in ("storage", "queue", "external"):
        require(not backend.channels[name].write(1, "a", 120), "Stale direct effect")
    return True


def control(action, body):
    dest = channels()
    scope = dest["storage"].scope
    if action == "ready":
        try:
            with dest["storage"].client() as conn:
                conn.execute("SELECT 1")
            return dict(
                ready=dest["queue"].client("PING") is True
                and all(reachable(name) for name in ("control", "b"))
            )
        except Exception:
            return dict(ready=False)
    if action == "seed":
        for channel in dest.values():
            channel.seed(1, "a")
            require(channel.writer() == (1, "a"), "Failed to bind source")
        return dict(ok=True)
    if action == "audit":
        rows = {}
        for name, channel in dest.items():
            require(channel.writer() == (2, "b"), "Wrong active writer")
            if name != "route":
                rows[name] = channel.orders()
                expected = [(101, 1, "a"), (103, 1, "a"), (106, 2, "b"), (109, 2, "b")]
                if name == "storage" and os.environ.get("PROTECTION") == "live":
                    expected.insert(2, (105, 2, "b"))
                require(rows[name] == expected, "Unexpected destination effects")
        return dict(ok=True, orders=rows)
    require(action in ("outage", "fence", "promote", "hub"), "Unsupported command")
    alerts = []

    def alert(reason):
        code, ack = request("gates", "/alert", order=reason, token=os.environ["CAP_NOTIFY"])
        require(code == 200 and ack.get("received") is True, "Alert not confirmed")
        alerts.append(reason)

    backend = Destinations(
        scope,
        "a",
        "b",
        dest,
        reservation=lambda target: target == "b" and reachable("b"),
        health=lambda revision: revision == "v42" and reachable("b"),
        notify=alert,
    )
    if action == "hub":
        return dict(trial=scope[0], value=hub_command(backend, body))
    ledger = ROOT / "journal.json"
    state = (
        json.loads(ledger.read_text())
        if ledger.exists()
        else dict(phase="active", generation=1, host_id="a", revision_id="v42")
    )
    require(
        state["phase"] == {"outage": "active", "fence": "held", "promote": "fenced"}[action],
        "Wrong controller phase",
    )

    def record(_op, _event, updated):
        path = ledger.with_suffix(".tmp")
        with path.open("w") as out:
            json.dump(updated, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path, ledger)

    def authorized(op, kind, target, approval):
        return op.operation_id == action and (kind, target) in {("fence", "b"), ("takeover", "v42")}

    engine = RecoveryCoordinator(backend, state=state, guard=authorized, journal=record)
    op = HostIntent(action, *scope, 1, "local-lab", "local-only")
    if action == "outage":
        result = engine.fence(op, "b")
        require(
            result["status"] == "manual-review"
            and state["phase"] == "held"
            and state["operations"][action].get("halt_unconfirmed")
            and alerts == [result["reason"]]
            and dest["route"].writer() is None,
            "Missing hold or notification during queue outage",
        )
        return dict(ok=True, alert=alerts[0], status=result["status"])
    if action == "fence":
        result = engine.fence(op, "b")
        require(result["status"] == "fenced" and backend.writer() is None, "Missing fence")
    else:
        if os.environ.get("PROTECTION") == "live":
            verify_current(dest, body)
        result = engine.takeover(op, "b", "v42", body)
        require(result["status"] == "active" and backend.writer() == (2, "b"), "No takeover")
    require(not alerts, "Unexpected hold")
    # Test the individual storage checks even when ingress rejects the client first.
    for name in ("storage", "queue", "external"):
        require(not dest[name].write(1, "a", 120), "Stale direct effect")
    return dict(
        ok=True,
        status=result["status"],
        generation=result["generation"],
        witnesses=[backend.witness(c) for c in CHANNELS],
        stale_direct_effects=0,
    )


def main():
    role, action = os.environ["ROLE"], sys.argv[1]
    if action == "serve":
        return serve(role)
    body = json.load(sys.stdin)
    if action == "probe":
        result = probe(role, body["id"])
    elif action == "alerts" and role == "gates":
        result = [json.loads(line) for line in (ROOT / "alerts.jsonl").read_text().splitlines()]
    else:
        require(role == "control", "Not the controller")
        result = control(action, body)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
