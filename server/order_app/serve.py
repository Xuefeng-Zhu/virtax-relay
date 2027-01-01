"""Offline loopback-only launcher for the synthetic Northwind demo."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from exporter import export_csv
from store import handle

INDEX = Path(__file__).with_name("index.html")
API_KEYS = {"role", "status", "page", "action"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # no logs
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(
            code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"
        )

    def do_GET(self) -> None:
        host, port = self.server.server_address[:2]
        expected_host = f"{host}:{port}"
        if self.headers.get("Host", "") != expected_host:
            self._json(403, {"code": 403, "error": "Forbidden"})
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{expected_host}":
            self._json(403, {"code": 403, "error": "Forbidden"})
            return
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            return
        if url.path != "/api":
            self._json(404, {"code": 404, "error": "Not found"})
            return
        try:
            q = parse_qs(url.query, keep_blank_values=True)
            if set(q) != API_KEYS or any(len(values) != 1 for values in q.values()):
                raise ValueError("query must carry each of role, status, page, action once")
            role = q["role"][0]
            status = q["status"][0]
            action = q["action"][0]
            page_raw = q["page"][0]
            if not role or not status or not action or not page_raw:
                raise ValueError("empty parameter")
            page = int(page_raw)
            if str(page) != page_raw:
                raise ValueError("bad page")
            result = handle(export_csv, role, status, page, action)
        except (ValueError, KeyError):
            self._json(400, {"code": 400, "error": "Bad request"})
            return
        self._json(result["code"], result)


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    host, port = server.server_address[:2]
    print(f"http://{host}:{port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
