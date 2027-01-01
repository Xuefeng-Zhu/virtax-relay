"""Real HTTPS transport, disposable trust root and a loopback-only receiver."""

import json
import socket
import ssl
from functools import partial
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer
from tempfile import TemporaryDirectory
from threading import Thread

import pytest
from test_hub_notification import IID, PID, operation

from scripts.hub_host_docker import certificate
from server.hub.notification import DeliveryError, Webhook


def test_loopback_delivery_and_lost_reply(monkeypatch):
    receipts, calls = {}, []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def deliver(self):
            calls.append((self.command, self.path))
            if self.headers.get("Authorization") != "Bearer local-only":
                return self.send_error(401)
            if self.command == "POST":
                key = self.headers["Idempotency-Key"]
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert data == dict(
                    delivery_id=key, incident_id=IID, action=data["action"], severity="P1"
                )
                if key not in receipts:
                    receipts[key] = dict(data, delivered=True)
                    if data["action"] == "page":
                        return  # Drop the socket after delivery, before writing a response.
            else:
                key = self.path.removeprefix("/deliveries/")
            body = json.dumps(receipts[key]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = deliver

    with TemporaryDirectory() as directory:
        root = Path(directory)
        certificate(root, "localhost")
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(root / "server.crt", root / "server.key")
        client = ssl.create_default_context(cafile=root / "ca.crt")

    with TCPServer(("127.0.0.1", 0), Receiver) as listener:
        listener.socket = server.wrap_socket(listener.socket, server_side=True)
        port = listener.server_address[1]

        def loopback(host, service, *args, **kwargs):
            assert (host, service) == ("localhost", port)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", listener.server_address)]

        monkeypatch.setattr(socket, "getaddrinfo", loopback)
        endpoint = f"https://localhost:{port}/deliveries"
        connect = partial(HTTPSConnection, context=client)
        worker = Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            page, notify = operation(), operation("notify")
            with pytest.raises(DeliveryError):
                Webhook(PID, endpoint, "wrong", connection=connect).apply(page, lambda: page)
            assert not receipts
            driver = Webhook(PID, endpoint, "local-only", connection=connect)
            with pytest.raises(DeliveryError):
                driver.apply(page, lambda: page)
            assert len(receipts) == 1
            restarted = Webhook(PID, endpoint, "local-only", connection=connect)
            receipt = restarted.lookup(page)
            assert receipt["delivered"] and receipt["external_id"] in receipts
            post = ("POST", "/deliveries")
            assert calls == [post, post, ("GET", "/deliveries/" + receipt["external_id"])]
            first = restarted.apply(notify, lambda: notify)
            assert restarted.apply(notify, lambda: notify) == first
            assert calls[3:] == [post, post] and len(receipts) == 2
        finally:
            listener.shutdown()
            worker.join()
