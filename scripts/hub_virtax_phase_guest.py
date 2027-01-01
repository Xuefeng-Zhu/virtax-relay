"""Self-contained OCI request-stage fixture for a disposable private Virtax pair."""

import hashlib
import ipaddress
import json
import re
import secrets
import select
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

ROOT = Path("/tmp/phase")
TICK = 0.05
PORT = 8811


def endpoint(address, batch):
    ip = ipaddress.IPv4Address(address)
    if not any(
        ip in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("Private lab IPv4 only")
    if not re.fullmatch("[0-9a-f]{16,64}", batch):
        raise ValueError("Invalid batch")
    return str(ip), PORT


def publish(name, value):
    tmp = ROOT / (name + ".tmp")
    tmp.write_text(value)
    tmp.replace(ROOT / name)


def frame(batch, sample):
    return f"{batch} {sample}\n".encode("ascii")


class Witness(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        batch = self.server.batch
        samples = {
            frame(batch, name): name for name in ("hello", "request", "connection", "retry", "cron")
        }
        pending = None
        while True:
            if pending:
                if (ROOT / "permit").exists():
                    self.wfile.write(pending)
                    pending = None
                # Still record a second delivery over an inherited connection.
                elif not select.select([self.connection], [], [], TICK)[0]:
                    continue
            line = self.rfile.readline(96)
            sample = samples.get(line)
            if not sample:
                return
            if sample != "hello":
                with (ROOT / "receipts").open("a") as out:
                    out.write(json.dumps({"sample": sample}) + "\n")
            if sample == "request":
                pending = line
            else:
                self.wfile.write(line)


def read_echo(sock, expected):
    reply = bytearray()
    while len(reply) < len(expected):
        chunk = sock.recv(len(expected) - len(reply))
        if not chunk:
            return False
        reply.extend(chunk)
    return reply == expected


def probe(addr, batch, sample, inherited=None):
    payload = frame(batch, sample)
    try:
        if inherited is not None:
            inherited.sendall(payload)
            return read_echo(inherited, payload)
        with socket.create_connection(addr, timeout=1) as fresh:
            fresh.sendall(payload)
            return read_echo(fresh, payload)
    except OSError:
        return False


def source(addr, batch):
    memory = secrets.token_bytes(32)
    done = threading.Event()
    retry_done = threading.Event()
    results = {}

    def scheduled():
        # Start the periodic job before any capture. Permit one delivery after retry.
        while not done.wait(0.25):
            if retry_done.is_set():
                results["cron"] = probe(addr, batch, "cron")
                return

    with socket.create_connection(addr, timeout=5) as sock:
        hello = frame(batch, "hello")
        sock.sendall(hello)
        if not read_echo(sock, hello):
            raise RuntimeError("No witness handshake")
        sock.settimeout(1)
        threading.Thread(target=scheduled, daemon=True).start()
        try:
            payload = frame(batch, "request")
            publish("nonce", hashlib.sha256(memory).hexdigest())
            stage = "before"
            disconnected = False
            publish("stage", stage)
            while not (ROOT / "probe").exists():
                if stage == "before" and (ROOT / "send").exists():
                    sock.sendall(payload)
                    stage = "waiting"
                    publish("stage", stage)
                elif stage == "waiting" and not disconnected:
                    if select.select([sock], [], [], TICK)[0]:
                        # An isolated restore may lose the socket before the
                        # controller can ask for probes. No response was read.
                        try:
                            disconnected = not sock.recv(1, socket.MSG_PEEK)
                        except ConnectionError:
                            disconnected = True
                        if disconnected:
                            continue
                        if not read_echo(sock, payload):
                            raise RuntimeError("Unexpected reply")
                        stage = "after"
                        publish("stage", stage)
                else:
                    time.sleep(TICK)
            results["connection"] = probe(addr, batch, "connection", sock)
            results["retry"] = probe(addr, batch, "retry")
            retry_done.set()
            end = time.monotonic() + 4
            while "cron" not in results:
                if time.monotonic() >= end:
                    raise TimeoutError("Cron did not run")
                time.sleep(TICK)
            results.update(stage=stage, nonce=hashlib.sha256(memory).hexdigest())
            publish("result", json.dumps(results))
        finally:
            done.set()


def main(role, address, batch):
    addr = endpoint(address, batch)
    if role not in ("source", "witness"):
        raise ValueError("Unknown role")
    ROOT.mkdir(mode=0o700)
    if role == "witness":
        (ROOT / "receipts").touch(exist_ok=False)
        with socketserver.ThreadingTCPServer(addr, Witness) as server:
            server.batch = batch
            publish("ready", "ready")
            server.serve_forever()
    else:
        source(addr, batch)
        # Keep inside.exec available for the controller to inspect the result.
        threading.Event().wait()


if __name__ == "__main__":
    main(*sys.argv[1:])
