"""D06 acceptance for the disposable refund project. Never publish a PR or a deployment."""

import secrets
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi.testclient import TestClient

from scripts.hub_orders import require
from server.hub import catalog, development, identity, models, workflow
from server.hub.api import create_app
from server.hub.jobs import Runner
from server.hub.workspace import tree_digest
from server.hub_preview import Settings, gateway

SETTINGS = Settings("https://hub.test", "review.test")
ORDERS = """import sys
from urllib.request import urlopen
with urlopen('http://127.0.0.1:8080/orders', data=sys.stdin.buffer.read() or None, timeout=3) as r:
    sys.stdout.buffer.write(r.read())
"""


def _tunnel(cleanup, stack):
    """Only the fixture's order endpoint, via docker exec. No container port is published."""

    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def forward(self):
            if self.path != "/orders" or "Authorization" in self.headers or "Cookie" in self.headers:
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= 256 or (self.command == "POST") != bool(size):
                return self.send_error(400)
            raw = stack.execute("web", "python", "-B", "-c", ORDERS, stdin=self.rfile.read(size))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw.encode())

        do_GET = do_POST = forward

    server = cleanup.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Bridge))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cleanup.callback(thread.join)
    cleanup.callback(server.shutdown)
    return server.server_port


def review(lab, database, access, owner_token, tid, files, image):
    """Share and accept B2 only in the lab. The caller compares development snapshots."""
    pid = access.project_id
    with database.connect() as db, db.transaction():
        owner = identity.authenticate(db, "Bearer " + owner_token)
        require(owner["id"] == access.actor_id and access.role == "owner", "wrong lab owner")
        task = catalog.record(db, pid, "tasks", tid, lock=True)
        candidate = development.candidate(db, task)
        manifest = candidate["manifest"]
        require(
            candidate["version"] == 2
            and candidate["status"] == "passed"
            and manifest["image"] == image
            and manifest["tree_sha256"] == tree_digest(files),
            "expected the tested B2 image and files",
        )
        cid, digest = candidate["id"], candidate["digest"]
        member, _, token = identity.issue(db, "Reviewer", "viewer", owner["workspace_id"])
        identity.set_role(db, access, member, "viewer")
        share = models.Action(action="share_preview", version=task["version"], candidate_id=cid)
        workflow.act(db, access, "tasks", tid, share, secrets.token_hex(16))
        run_id = catalog.record(db, pid, "tasks", tid)["run_id"]

    class Driver:
        project = staticmethod(development.project)

        def apply(self, op, guard):
            intent = op["intent"]
            require(
                intent["candidate_id"] == cid
                and intent["digest"] == digest
                and intent["point_id"] == candidate["source_point"]
                and op["environment_id"] not in (candidate["qa_id"], task["environment_id"]),
                "wrong preview binding",
            )
            guard()
            self.stack = lab.deploy(image, files)
            self.eid = op["environment_id"]
            return dict(
                operation_id=op["id"],
                generation=op["generation"],
                digest=op["digest"],
                external_id=self.stack.network,
                ready=True,
                isolated=True,
                production_access=False,
                point_id=intent["point_id"],
                digest_candidate=digest,
                members_only=True,
                url="https://preview.invalid/refund",
            )

    runner, driver = Runner(database), Driver()
    lease = runner.claim("refund-review", ["preview"], run_id)
    require(lease, "preview was not queued")
    runner.execute(lease, driver)
    stack = driver.stack
    with ExitStack() as cleanup:
        port = _tunnel(cleanup, stack)
        forwarded = 0

        def route(scope):
            nonlocal forwarded
            require(
                scope.mode == "fixed"
                and (scope.project_id, scope.target_id, scope.revision) == (pid, cid, digest)
                and (scope.environment_id, scope.vm_id) == (driver.eid, stack.network),
                "gateway selected the wrong preview",
            )
            forwarded += 1
            return port

        app = gateway(database, SETTINGS, route)
        control = cleanup.enter_context(
            TestClient(create_app(database, preview=SETTINGS), base_url=SETTINGS.control_origin)
        )

        def issue(auth=None):
            headers = {"Idempotency-Key": secrets.token_hex(16)}
            if auth:
                headers["Authorization"] = "Bearer " + auth
            return control.post(
                f"/api/hub/projects/{pid}/preview/fixed/{cid}/ticket",
                headers=headers,
                json={"digest": digest},
            )

        def visit(auth):
            res = issue(auth)
            require(res.status_code == 200, "member ticket denied")
            ticket = res.json()
            client = cleanup.enter_context(TestClient(app, base_url=ticket["origin"]))
            redeem = client.post(
                "/__relay/redeem",
                data={"ticket": ticket["ticket"]},
                headers={"Origin": SETTINGS.control_origin},
            )
            require(redeem.status_code == 200, "member redemption denied")
            return client

        first, second = visit(owner_token), visit(token)
        require(first.base_url == second.base_url, "different preview origins")
        guest = cleanup.enter_context(TestClient(app, base_url=first.base_url))
        require(
            issue().status_code == 401 and guest.get("/orders").status_code == 404 and not forwarded,
            "anonymous access permitted",
        )

        def observe(client, states):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                reply = client.get("/orders")
                require(reply.status_code == 200, "preview read denied")
                if reply.json()["orders"] == [[1105, states[0]], [1106, states[1]]]:
                    return
                time.sleep(0.1)
            raise ValueError("shared order state did not converge")

        def refund(client, order, key, expected):
            response = client.post(
                "/orders",
                headers={"Origin": str(client.base_url).rstrip("/")},
                json={"order_id": order, "amount": 500, "request_id": key},
            )
            require(
                response.status_code == 200 and response.json()["accepted"] is expected,
                "unexpected preview refund result",
            )

        observe(first, ("paid", "paid"))
        refund(first, 1105, "owner", True)
        observe(second, ("refunded", "paid"))
        refund(second, 1105, "duplicate", False)
        refund(second, 1106, "reviewer", True)
        for client in (first, second):
            observe(client, ("refunded", "refunded"))
        with database.connect() as db, db.transaction():
            identity.set_role(db, access, member, "revoked")
        before = forwarded
        require(
            issue(token).status_code == 404
            and second.get("/orders").status_code == 404
            and forwarded == before,
            "revocation did not stop access",
        )
        observe(first, ("refunded", "refunded"))

    seen = lab.snapshot(stack)
    require(
        seen["refunds"] == seen["effects"] == seen["done"] == 2
        and seen["queue"] == 0
        and seen["processed_ids"] == [[1105, "owner"], [1106, "reviewer"]],
        "wrong preview effects",
    )
    with database.connect() as db, db.transaction():
        task = catalog.record(db, pid, "tasks", tid, lock=True)
        (pending,) = [
            row
            for row in catalog.reviews(db, access.actor_id, pid)
            if row["kind"] == "task" and row["target_id"] == tid
        ]
        accept = models.Action(
            action="accept", version=task["version"], candidate_id=cid, review_id=pending["id"]
        )
        workflow.act(db, access, "tasks", tid, accept, secrets.token_hex(16))
        accepted = development.candidate(db, task)["accepted"]
        require(accepted["digest"] == digest, "wrong accepted candidate")
    return dict(
        candidate_id=cid,
        digest=digest,
        environment_id=driver.eid,
        network=stack.network,
        members=2,
        shared_order=1105,
        duplicate_rejected=True,
        refunds=seen["refunds"],
        effects=seen["effects"],
        anonymous_denied=True,
        revoked_denied=True,
        simulated_acceptance=True,
    )
