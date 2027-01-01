"""Private Northwind gateway. Route writes run only from the management process inside this container."""

import fcntl
import json
import os
import re
import ssl
import sys
import threading
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROUTE = Path("/tmp/active")
PAUSE = Path("/tmp/maintenance")
DOMAIN = os.getenv("LAB_DOMAIN")
TARGET = re.compile(r"api-[0-9a-f]{16}")


@contextmanager
def lock(name, *, write=False):
    with Path("/tmp", name + ".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield


def read():
    return ROUTE.read_text() if ROUTE.exists() else ""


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


def switch(expected, target, version):
    check(target, version)
    with lock("route", write=True):
        if read() != expected:
            raise ValueError("changed target")
        temp = ROUTE.with_suffix(".tmp")
        temp.write_text(target)
        os.replace(temp, ROUTE)


@contextmanager
def selected():
    while True:
        with lock("route"):
            current = read()
            if not TARGET.fullmatch(current):
                raise ValueError
            if not PAUSE.exists() or float(PAUSE.read_text()) < time.monotonic():
                lease = lock(current)
                lease.__enter__()
                break
        time.sleep(0.03)
    try:
        yield current
    finally:
        lease.__exit__(None, None, None)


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
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 8192:
            return self.send_error(413)
        data = self.rfile.read(length) if length else None
        try:
            if public:
                return self.forward("web", 8080, data)
            with selected() as target:
                self.forward(target, 8000, data)
        except (OSError, ValueError):
            self.send_error(503)

    def forward(self, target, port, data):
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
            request.request(self.command, self.path, data)
            res = request.getresponse()
            body = res.read((1 << 20) + 1)
            if len(body) > 1 << 20:
                raise ValueError
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if self.path in ("/", "/orders"):
                print(
                    json.dumps(dict(target=target, method=self.command, status=res.status)), flush=True
                )
        finally:
            request.close()

    do_GET = do_POST = proxy


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "switch":
        switch(args[0], args[1], int(args[2]))
    elif action == "read":
        print(read())
    elif action == "pause":
        with lock("route", write=True):
            if args[0] != read() or not TARGET.fullmatch(args[0]):
                raise ValueError
            with lock(args[0], write=True):
                PAUSE.write_text(str(time.monotonic() + 3))
    elif action == "resume":
        with lock("route", write=True):
            PAUSE.unlink(missing_ok=True)
    elif action == "drain":
        if not TARGET.fullmatch(args[0]) or args[0] == read():
            raise ValueError
        with lock(args[0], write=True):
            print("drained")
    elif action == "run":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain("/tmp/server.crt", "/tmp/server.key")
        public = ThreadingHTTPServer(("0.0.0.0", 8443), Proxy)
        public.socket = context.wrap_socket(public.socket, server_side=True)
        private = ThreadingHTTPServer(("0.0.0.0", 8000), Proxy)
        threading.Thread(target=private.serve_forever, daemon=True).start()
        public.serve_forever()
    else:
        raise SystemExit(2)
