"""Read-only HTML view plus the public order creation and lookup endpoints."""

import html
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import urlopen


class Web(BaseHTTPRequestHandler):
    def handle_order(self, data=None):
        if self.path not in ("/", "/orders") or (data is not None and self.path != "/orders"):
            return self.send_error(404)
        with urlopen("http://api:8000/orders", data=data, timeout=3) as response:
            content = response.read()
        kind = "application/json"
        if self.path == "/":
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
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.handle_order()

    def do_POST(self):
        self.handle_order(self.rfile.read(int(self.headers["Content-Length"])))


HTTPServer(("0.0.0.0", 8080), Web).serve_forever()
