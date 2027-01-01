"""D06 private drill. The HTTPS origin runs in TestClient. A short-lived loopback
fixture translates two authenticated requests into guest marker operations.
It does not expose a guest port, serve arbitrary routes or issue certificates.
"""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer

from fastapi.testclient import TestClient

from scripts.hub_virtax_archive import complete, recovered
from scripts.hub_virtax_workspace import _check_vm
from server.hub_preview import Settings, gateway
from server.hub_virtax import require

SETTINGS = Settings("https://control.test", "reviews.test")


def wakes(h, previous):
    with h.database.connect() as db:
        return db.execute(
            """SELECT id,intent,status FROM hub_operation WHERE project_id=%s
             AND environment_id=%s AND kind='preview_resume'""",
            (h.pid, previous.environment_id),
        ).fetchall()


def _request(http, request, *args, **kwargs):
    # The Virtax console bounds guest access with SIGALRM. Run its handler
    # on the main thread and let the client wait for the gateway in a worker.
    http.timeout = 5
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request, *args, **kwargs)
        http.handle_request()
        return future.result()


def verify_delivery(h, issued, previous, mid, write, read):
    """Check ticket redemption, a shared marker write/read and immediate revocation."""
    operations = []
    lookups = []
    route = "/marker/" + secrets.token_hex(24)

    class Marker(BaseHTTPRequestHandler):
        timeout = 4

        def log_message(self, *args):
            pass

        def reply(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"confirmed")

        def do_POST(self):
            require(
                self.path == route
                and not operations
                and self.headers.get("Content-Length") == "1"
                and self.rfile.read(1) == b"a",
                "Unexpected write",
            )
            write()
            operations.append("write")
            self.reply()

        def do_GET(self):
            require(self.path == route and operations == ["write"], "Unexpected read")
            read()
            operations.append("read")
            self.reply()

    with HTTPServer(("127.0.0.1", 0), Marker) as http, ExitStack() as stack:

        def port_for(scope):
            lookups.append(scope.vm_id)
            require(
                scope.environment_id == previous.environment_id
                and scope.target_id == previous.target_id
                and scope.project_id == previous.project_id
                and scope.mode == "fixed"
                and scope.revision == previous.revision
                and scope.vm_id == mid
                and scope.generation > previous.generation,
                "Wrong Preview binding",
            )
            return http.server_port

        # Only a matching, authenticated gateway request may exercise the fixture.
        app = gateway(h.database, SETTINGS, port_for)
        origin = issued[0]["origin"]
        clients = []
        for proof in issued:
            client = stack.enter_context(TestClient(app, base_url=origin))
            response = client.post(
                "/__relay/redeem",
                headers={"Origin": SETTINGS.control_origin},
                data={"ticket": proof["ticket"]},
            )
            require(response.status_code == 200, "Ticket was not redeemed")
            clients.append(client)
        owner, viewer = clients
        require(
            _request(
                http,
                owner.post,
                route,
                headers={"Origin": origin, "Content-Type": "text/plain"},
                content=b"a",
            ).text
            == "confirmed",
            "Owner write failed",
        )
        require(_request(http, viewer.get, route).text == "confirmed", "Shared marker was not visible")
        h.member("revoked")
        require(
            viewer.get(route).status_code == 404
            and lookups == [mid, mid]
            and operations == ["write", "read"],
            "Unexpected Preview route lookup or guest access after revocation",
        )


def exercise_wake(h, lab, record, drivers, worker, cid, signature, previous, check, reviewed, target):
    path = h.path + "/preview/fixed/" + cid
    body = {"digest": signature}
    key_base = cid

    def ticket(token, key, status=200):
        return h.post(path + "/ticket", body, token, key=key, status=status)

    oid = h.post(path + "/suspend", body, h.token, key=f"{key_base}-suspend")["id"]
    record("preview-sleep", oid)
    slept = complete(worker, oid)
    require(bool(slept.get("released")), "Preview resources were not released")
    point_id = slept.get("point_id")
    require(bool(point_id), "Preview sleep did not return a point")

    inventory = lab.inventory()
    require(
        previous.vm_id not in inventory["machine"],
        "Previous machine still exists",
    )
    require(
        point_id in inventory["point"],
        "Sleep point is missing",
    )

    h.member("revoked")
    ticket(h.dev, f"{key_base}-revoked", status=404)
    require(not wakes(h, previous), "Revoked actor launched a VM")
    h.member("viewer")

    callers = (
        (h.token, f"{key_base}-owner"),
        (h.dev, f"{key_base}-viewer"),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ticket, token, key, 202) for token, key in callers]
        responses = [future.result() for future in futures]
    require(
        all(response == {"status": "waking", "retry_after_ms": 1000} for response in responses),
        "Unexpected waking response",
    )

    operations = wakes(h, previous)
    require(len(operations) == 1, "Expected exactly one preview resume operation")
    operation = operations[0]
    require(operation["intent"].get("point_id") == point_id, "Wrong resume point")
    require(operation["intent"].get("candidate_id") == cid, "Wrong resume candidate")
    require(operation["status"] == "queued", "Resume operation is not queued")

    oid = operation["id"]
    before = record("wake-dispatch", oid, source_id=previous.vm_id, worker=target)
    receipt = recovered(h, drivers, operation["id"], kind="preview_resume")
    after = record("wake-bound", oid, machine_id=receipt["external_id"], worker=target)

    new_machine = receipt["external_id"]
    require(
        set(after["machine"]) == set(before["machine"]) | {new_machine}
        and len(after["machine"]) == len(before["machine"]) + 1
        and before["point"] == after["point"]
        and new_machine != previous.vm_id
        and receipt["point_id"] == point_id,
        "Unexpected wake allocation",
    )
    vm = _check_vm(lab, new_machine, oid, "machine", lab.trial)
    require(vm.on == target, "Wrong worker")
    check(new_machine, reviewed)
    replayed = [ticket(token, key) for token, key in callers]
    require(
        bool(replayed[0].get("origin")) and replayed[0]["origin"] == replayed[1].get("origin"),
        "Callers did not receive the same origin",
    )
    require(
        all(bool(response.get("ticket")) for response in replayed)
        and replayed[0]["ticket"] != replayed[1]["ticket"],
        "Callers did not receive distinct tickets",
    )

    def write():
        record("wake-write", oid, machine_id=new_machine)
        require(lab.guest(new_machine, "write", "a") == {"ok": True}, "Missing shared write receipt")

    verify_delivery(
        h, replayed, previous, new_machine, write, lambda: check(new_machine, dict(reviewed, value="a"))
    )
    require(lab.inventory() == after and len(wakes(h, previous)) == 1, "Unexpected wake or retry")
    return dict(
        job=oid,
        machine_id=new_machine,
        point_id=point_id,
        environment_id=previous.environment_id,
        restored=True,
        shared_write=True,
        revoked=True,
        sample_only=True,
    )
