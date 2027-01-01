"""Fixed private witness for the synthetic EFI trial. Runs in a NIC-restricted OCI machine."""

import json
import re
import socketserver
import time
from pathlib import Path


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while payload := self.rfile.readline(64):
            if not re.fullmatch(rb"(source|cold|a|b|c)-(connection|schedule|retry)\n", payload):
                return
            record = {"at_ns": time.time_ns(), "sample": payload.decode().strip()}
            with Path("/receipts.jsonl").open("a") as f:
                f.write(json.dumps(record) + "\n")
            self.wfile.write(payload)


if __name__ == "__main__":
    with socketserver.ThreadingTCPServer(("", 8811), Handler) as listener:
        listener.serve_forever()
