"""Simulated external carrier. Credentials and application storage stay outside this container."""

import hashlib
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import monotonic_ns

seen = set()


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/dispatch":
            return self.send_error(404)
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(raw)
        code = 200 if request["key"] in seen else 503
        seen.add(request["key"])
        record = {
            "id": request["id"],
            "key": request["key"],
            "sha256": hashlib.sha256(raw).hexdigest(),
            "at_ns": monotonic_ns(),
            "code": code,
        }
        with open("/tmp/receipts.jsonl", "a") as log:
            print(json.dumps(record), file=log)
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps({"id": request["id"]}).encode())


HTTPServer(("0.0.0.0", 8081), Sink).serve_forever()
