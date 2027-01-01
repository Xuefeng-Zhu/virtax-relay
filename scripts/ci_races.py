"""Control delivery order between the real local controller and synthetic CI."""

import argparse
import json
import os
import socketserver
import tempfile
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

from scripts.ci_trial import setup
from scripts.evidence import now
from scripts.interruption import controller, wait_for
from server import receiver
from server.local import postgres


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Barrier:
    """Only the first POST is held. GETs always read the actual receiver."""

    def __init__(self, folder, case):
        self.folder, self.case = folder, case
        self.arrived, self.release, self.delivered = Event(), Event(), Event()
        self.events = []
        self.lock = Lock()
        self.start = time.monotonic_ns()

    def log(self, name, **data):
        with self.lock:
            elapsed = time.monotonic_ns() - self.start
            self.events.append(dict(event=name, ns=elapsed, **data))

    def forward(self, method, path, body=None):
        if method == "GET":
            code, result = receiver.request(self.folder, method, path)
            if path.startswith("/effects/"):
                self.log("lookup", path=path, status=code)
                if not self.release.is_set() and self.case in ("late", "revoked"):
                    # The receiver already answered. Deliver the original POST
                    # before letting this stale lookup reach the controller.
                    self.release.set()
                    require(self.delivered.wait(8), "Original POST did not arrive")
                self.log("reply", status=code)
            return code, result

        require(path == "/publish", "Unexpected POST")
        self.log("post", payload=body)
        first = not self.arrived.is_set()
        self.arrived.set()
        if first:
            require(self.release.wait(15), "No release at the delivery barrier")
        code, result = receiver.request(self.folder, method, path, body)
        self.log("delivered", operation_id=body["operation_id"], status=code)
        self.delivered.set()
        # The original client timed out on its own socket. There is no
        # other client to which this response could safely be delivered.
        if self.case == "head":
            return code, result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def route(self):
        self.close_connection = True
        body = None
        if self.command == "POST":
            size = int(self.headers["Content-Length"])
            require(0 < size <= 4096, "Unexpected publication size")
            body = json.loads(self.rfile.read(size))
        response = self.server.barrier.forward(self.command, self.path, body)
        if response is not None:
            status, result = response
            data = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    do_GET = do_POST = route


@contextmanager
def gateway(path, barrier):
    path.mkdir(mode=0o700)
    address = str(path / "ci.sock")
    with socketserver.ThreadingUnixStreamServer(address, Handler) as service:
        os.chmod(address, 0o600)
        service.barrier = barrier
        thread = Thread(target=service.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield
        finally:
            service.shutdown()
            thread.join()


def observe(api, folder):
    run = api.run
    return dict(
        generation=api.branch("main")["generation"],
        head=run["ci"]["base_revision"],
        policy=run["policy"],
        budget=run["budget"],
        receipts=run["receipts"],
        reservations=run["reservations"],
        accepted=[e for e in receiver.audit(folder) if e["payload"]["run_id"] == run["id"]],
    )


def trial(api, link):
    case, folder = link.case, link.folder
    cp, binding = setup(api)
    rid = api.run["id"]
    path = "/api/runs/" + rid
    approval = api.operate("approve", "main", **binding)["approval_id"]
    intent = dict(
        kind="publish",
        branch_id=api.branch("main")["id"],
        generation=1,
        approval_id=approval,
        simulate="normal",
        **binding,
    )
    key = uuid4().hex
    link.log("approved", approval_id=approval, **binding)
    oid = api.request(path + "/operations", intent, key)["id"]
    require(link.arrived.wait(6), "Original publication missing")
    report = dict(run_id=rid, publication_id=oid, events=link.events)
    if case == "head":
        change = dict(base_revision=binding["base_revision"], artifact_sha256="f" * 64)
        code, reply = receiver.request(folder, "POST", "/head/" + rid, change)
        link.log("writer", status=code, revision=reply["revision"], **change)
        require(code == 201, "Independent change refused")
        link.release.set()
        wait_for(api, path, oid, "denied")
        first = report["refused"] = observe(api, folder)
        require(
            first["head"] == reply["revision"]
            and not first["accepted"]
            and not first["receipts"]
            and first["budget"] == dict(limit=2, spent=0, held=0),
            "Stale publication changed accounting",
        )
        binding.update(base_revision=first["head"])
        fresh = api.operate("approve", "main", **binding)["approval_id"]
        link.log("approved", approval_id=fresh, **binding)
        api.operate("publish", "main", approval_id=fresh, **binding)
    else:
        if case == "revoked":
            api.operate("policy", allowed=False)
            link.log("revoked", policy=api.run["policy"])
        pending = wait_for(api, path, oid, "pending")
        require(pending["error"].startswith("CI response lost"), "No real timeout")
        link.log("timeout", budget=api.run["budget"])
        report["timeout"] = observe(api, folder)
        reviewed = wait_for(api, path, oid, "review")
        link.log("review", attempts=reviewed["attempts"], budget=api.run["budget"])
        report["review"] = observe(api, folder)
        if case == "fenced":
            link.release.set()
        require(link.delivered.wait(6), "Missing delivery")
        original = api.request(path + "/operations", intent, key)
        require(original["id"] == oid, "Original intent changed")
        report["replayed_id"] = original["id"]
        if case == "late":
            # A different key cannot bypass a still-unresolved original.
            api.operate("publish", "main", approval_id=approval, expected="review", **binding)
            api.operate("policy", allowed=False)
            api.operate("restore", "main", checkpoint_id=cp)
            link.log("rewound", policy=api.run["policy"], generation=api.branch("main")["generation"])
        report["before_lookup"] = observe(api, folder)
        for stage in ("timeout", "review", "before_lookup"):
            state = report[stage]
            require(
                not state["receipts"] and state["budget"] == dict(limit=2, spent=0, held=1),
                "Premature refund or spend",
            )
        api.operate(
            "reconcile_ci",
            branch_id=intent["branch_id"],
            generation=1,
            publication_id=oid,
            expected="succeeded" if case == "late" else "review",
        )
    final = report["final"] = observe(api, folder)
    report["operations"] = [
        {k: op[k] for k in ("id", "kind", "status", "attempts", "params", "result", "error")}
        for op in api.run["operations"]
        if op["kind"] in ("approve", "publish", "reconcile_ci")
    ]
    posts = [e for e in link.events if e["event"] == "post"]
    require(len(posts) == (2 if case == "head" else 1), "Unexpected redispatch")
    require(
        [e["status"] for e in link.events if e["event"] == "delivered"]
        == {"head": [409, 201], "late": [201], "revoked": [403], "fenced": [403]}[case],
        "Unexpected receiver decision",
    )
    success = case in ("head", "late")
    require(
        len(final["receipts"]) == len(final["accepted"]) == int(success)
        and final["budget"] == dict(limit=2, spent=int(success), held=int(not success)),
        "Unexpected final ledger",
    )
    if success:
        receipt = final["accepted"][0]
        require(
            receipt["receipt_id"] == final["receipts"][0]["id"]
            and receipt["payload"] == posts[-1]["payload"],
            "Wrong receipt",
        )
    return report


def run():
    result = dict(
        started=now(),
        compute="emulator",
        receiver="synthetic local HTTP",
        stores=["PostgreSQL", "SQLite"],
        cases={},
    )
    with tempfile.TemporaryDirectory(prefix="relay-races-", dir="/tmp") as temp:
        root = Path(temp)
        folder = root / "receiver"
        with postgres(root / "pg") as url, receiver.running(folder, url) as ci:
            result["receiver_pid"] = ci.pid
            for case in ("head", "late", "revoked", "fenced"):
                barrier = Barrier(folder, case)
                path = root / case
                with gateway(path, barrier), controller(url, path) as (child, api):
                    report = trial(api, barrier)
                    result["cases"][case] = dict(controller_pid=child.pid, **report)
                    print("PASS", case, report["final"]["budget"], flush=True)
    result.update(finished=now(), temporary_stores_removed=not root.exists())
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.exists():
        parser.error("Use a new output path")
    result = run()
    if output:
        with output.open("x") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
