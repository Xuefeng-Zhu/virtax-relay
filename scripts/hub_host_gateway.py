"""Private Northwind gateway. Route writes run only from the management process inside this container."""

import fcntl
import json
import os
import queue
import re
import secrets
import ssl
import sys
import threading
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROUTE = Path("/tmp/active")
PAUSE = Path("/tmp/maintenance")
HOLD = Path("/tmp/recovery-hold")
DOMAIN = os.getenv("LAB_DOMAIN")
TARGET = re.compile(r"api-[0-9a-f]{16}")
SAMPLES = queue.Queue(maxsize=512)
PARENTS = {}
TRACE_LOCK = threading.Lock()


@contextmanager
def lock(name, *, write=False):
    with Path("/tmp", name + ".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield


def binding():
    # Existing gateways used a plain alias. Do not invent an epoch for old requests.
    raw = ROUTE.read_text() if ROUTE.exists() else ""
    if not raw or TARGET.fullmatch(raw):
        return raw, None
    current = json.loads(raw)
    return current["target"], current["epoch"]


def read():
    return binding()[0]


def check(alias, version):
    if not TARGET.fullmatch(alias):
        raise ValueError
    http = HTTPConnection(alias, 8000, timeout=3)
    try:
        http.request("GET", "/orders")
        res = http.getresponse()
        body = json.loads(res.read(1 << 20))
        if res.status != 200 or body["version"] != version:
            raise ValueError
    finally:
        http.close()


def publish(target):
    temp = ROUTE.with_suffix(".tmp")
    temp.write_text(json.dumps(dict(target=target, epoch=secrets.token_hex(16))))
    os.replace(temp, ROUTE)


def hold(expected):
    """Drain admitted API calls and keep the route stopped across restarts."""
    with lock("route", write=True):
        if read() != expected or not TARGET.fullmatch(expected):
            raise ValueError("changed target")
        HOLD.touch()
        with lock(expected, write=True):
            return HOLD.exists()


def pause(expected):
    with lock("route", write=True):
        if expected != read() or not TARGET.fullmatch(expected) or HOLD.exists():
            raise ValueError
        with lock(expected, write=True):
            deadline = str(time.monotonic() + 3)
            PAUSE.write_text(deadline)
            return deadline


def switch(expected, target, version, deadline=None):
    check(target, version)
    with lock("route", write=True):
        if read() != expected or HOLD.exists():
            raise ValueError("changed target")
        if deadline is not None:
            if (
                not PAUSE.exists()
                or PAUSE.read_text() != deadline
                or time.monotonic() >= float(deadline)
            ):
                raise ValueError("expired recovery check")
        elif PAUSE.exists() and time.monotonic() < float(PAUSE.read_text()):
            raise ValueError("recovery pending")
        publish(target)
        PAUSE.unlink(missing_ok=True)


@contextmanager
def selected():
    while True:
        with lock("route"):
            current, epoch = binding()
            if not TARGET.fullmatch(current) or HOLD.exists():
                raise ValueError
            if not PAUSE.exists() or float(PAUSE.read_text()) <= time.monotonic():
                lease = lock(current)
                lease.__enter__()
                break
        time.sleep(0.03)
    try:
        yield current, epoch
    finally:
        lease.__exit__(None, None, None)


def flush_samples():
    while True:
        print(json.dumps(SAMPLES.get(), separators=(",", ":")), flush=True)


@contextmanager
def trace(target, epoch, method, incoming=()):
    """Only join a Web request still being handled on this exact route."""
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    pending = parent = None
    if target == "web" and epoch:
        # The external caller cannot supply the gateway's trace identity.
        key = (epoch, method, f"00-{trace_id}-{span_id}-01")
        with TRACE_LOCK:
            if len(PARENTS) < SAMPLES.maxsize:
                PARENTS[key] = (trace_id, span_id, time.monotonic() + 4)
                pending = key
    elif epoch and len(incoming) == 1 and len(incoming[0]) == 55:
        with TRACE_LOCK:
            entry = PARENTS.pop((epoch, method, incoming[0]), None)
        if entry and time.monotonic() < entry[2]:
            trace_id, parent, _ = entry
    try:
        context = dict(trace_id=trace_id, span_id=span_id)
        if parent:
            context["parent_span_id"] = parent
        yield context, {"traceparent": f"00-{trace_id}-{span_id}-01"}
    finally:
        if pending:
            with TRACE_LOCK:
                PARENTS.pop(pending, None)


def sample(target, epoch, method, status, start, timeout, context):
    # Never queue request paths, headers, bodies or exception strings. A slow
    # Docker log driver may drop samples but must not stall routed traffic.
    row = dict(
        target=target,
        epoch=epoch,
        method=method,
        status=status,
        timeout=timeout,
        observed_at=int(time.time()),
        duration_ms=(time.monotonic_ns() - start) // 1_000_000,
        **context,
    )
    try:
        SAMPLES.put_nowait(row)
    except queue.Full:
        pass


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def proxy(self):
        public = self.server.server_port == 8443
        if public and self.headers.get("Host", "") != DOMAIN + ":8443":
            return self.send_error(421)
        valid = ("/", "/orders") if public else ("/orders", "/take", "/finish")
        if self.path not in valid:
            return self.send_error(404)
        if HOLD.exists():
            return self.send_error(503)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 8192:
            return self.send_error(413)
        data = self.rfile.read(length) if length else None
        try:
            if public:
                return self.forward("web", 8080, data, binding()[1])
            with selected() as (target, epoch):
                incoming = self.headers.get_all("traceparent", []) if self.path == "/orders" else []
                self.forward(target, 8000, data, epoch, incoming)
        except (OSError, ValueError, HTTPException):
            self.send_error(503)

    def forward(self, target, port, data, epoch, incoming=()):
        if self.path not in ("/", "/orders"):
            return self._forward(target, port, data, epoch, None, {})
        with trace(target, epoch, self.command, incoming) as (context, headers):
            self._forward(target, port, data, epoch, context, headers)

    def _forward(self, target, port, data, epoch, context, headers):
        start = time.monotonic_ns()
        status, timeout = 503, False
        request = HTTPConnection(target, port, timeout=4)
        try:
            # Retry only connection establishment. Never send a request body twice.
            until = time.monotonic() + 1.5
            while True:
                try:
                    request.connect()
                    break
                except OSError:
                    if time.monotonic() >= until:
                        raise
                    time.sleep(0.05)
            request.request(self.command, self.path, data, headers)
            res = request.getresponse()
            body = res.read((1 << 20) + 1)
            if len(body) > 1 << 20:
                raise ValueError
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            status = res.status
        except TimeoutError:
            timeout = True
            raise
        finally:
            request.close()
            if context is not None:
                sample(target, epoch, self.command, status, start, timeout, context)

    do_GET = do_POST = proxy


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "switch":
        switch(args[0], args[1], int(args[2]), *args[3:])
    elif action == "read":
        print(read())
    elif action == "hold":
        if hold(args[0]):
            print("held")
    elif action == "writable":
        print("held" if HOLD.exists() else "open")
    elif action == "pause":
        print(pause(args[0]))
    elif action == "resume":
        with lock("route", write=True):
            if args[0] != read() or HOLD.exists() or PAUSE.read_text() != args[1]:
                raise ValueError
            publish(args[0])
            PAUSE.unlink(missing_ok=True)
    elif action == "drain":
        if not TARGET.fullmatch(args[0]) or args[0] == read():
            raise ValueError
        with lock(args[0], write=True):
            print("drained")
    elif action == "run":
        threading.Thread(target=flush_samples, daemon=True).start()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain("/tmp/server.crt", "/tmp/server.key")
        public = ThreadingHTTPServer(("0.0.0.0", 8443), Proxy)
        public.socket = context.wrap_socket(public.socket, server_side=True)
        private = ThreadingHTTPServer(("0.0.0.0", 8000), Proxy)
        threading.Thread(target=private.serve_forever, daemon=True).start()
        public.serve_forever()
    else:
        raise SystemExit(2)
