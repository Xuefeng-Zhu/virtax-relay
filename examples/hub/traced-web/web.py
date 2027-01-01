"""Northwind Web with trace context passthrough on its one internal API hop."""

import html
import json
import re
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Web(BaseHTTPRequestHandler):
    def handle_order(self, data=None):
        if self.path not in ("/", "/orders") or (data is not None and self.path != "/orders"):
            return self.send_error(404)
        parents = self.headers.get_all("traceparent", [])
        headers = {}
        if len(parents) == 1 and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-01", parents[0]):
            headers["traceparent"] = parents[0]
        api = HTTPConnection("api", 8000, timeout=3)
        try:
            api.request(self.command, "/orders", data, headers)
            response = api.getresponse()
            content = response.read(1 << 20)
        finally:
            api.close()
        kind = "application/json"
        if self.path == "/" and response.status == 200:
            orders = json.loads(content)
            rows = "".join(
                f"<tr><td>{n}</td><td>{html.escape(state)}</td></tr>" for n, state in orders["orders"]
            )
            kind = "text/html; charset=utf-8"
            content = (
                "<!doctype html><title>Northwind Orders</title><h1>Northwind Orders</h1>"
                f"<p>API v{orders['version']}</p><table><tr><th>Order</th><th>Shipping</th></tr>"
                f"{rows}</table>"
            ).encode()
        self.send_response(response.status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.handle_order()

    def do_POST(self):
        self.handle_order(self.rfile.read(int(self.headers["Content-Length"])))


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Web).serve_forever()
