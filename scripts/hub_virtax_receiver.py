"""Observe a single EFI source via a private witness. No public or host TCP listener."""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path

import virtax

from scripts.hub_virtax import console
from scripts.hub_virtax_boot import begin, read
from scripts.hub_virtax_trial import Trial
from scripts.resident_native import deadline
from server.hub_virtax import require


def tunnel(t, port):
    require(t.docker and port in (5432, 8080), "Unexpected service")
    network = json.loads(Path("lan.json").read_text())
    return t.client.inside.tunnel(read("peer"), address=network["source"], port=port)


def web(t):
    with tunnel(t, 8080) as stream:
        stream.send(
            virtax.Chunk(bytes=b"GET /orders HTTP/1.0\r\nHost: web\r\nConnection: close\r\n\r\n")
        )
        stream.end()
        reply = bytearray()
        for chunk in stream:
            reply.extend(chunk.bytes)
            require(len(reply) <= 16384, "Large response")
    headers, _, body = reply.partition(b"\r\n\r\n")
    require(b" 200 " in headers.splitlines()[0], "HTTP failed")
    result = json.loads(body)
    require(result["version"] == 42 and result["ticks"] > 0, "Wrong revision")
    return result


def canaries(t):
    body = bytearray()
    with t.client.inside.exec(
        read("peer"),
        [
            "/usr/local/bin/python",
            "-c",
            "from pathlib import Path; print(Path('/receipts.jsonl').read_text())",
        ],
        timeout=timedelta(seconds=10),
    ) as cmd:
        cmd.end()
        code = None
        for msg in cmd:
            if isinstance(msg, virtax.Output):
                body.extend(msg.bytes)
            if isinstance(msg, virtax.Exited):
                code = msg.code
    require(code == 0 and len(body) < 65536, "Unverified witness")
    entries = [json.loads(s) for s in body.splitlines() if s]
    require(entries and all(e["sample"].startswith("source-") for e in entries), "Foreign delivery")
    return entries


def receive(t):
    directory = Path("wal").resolve()
    directory.mkdir(exist_ok=True, mode=0o700)
    # pg_receivewal runs as the unprivileged lab operator, with no control credential.
    with (
        tempfile.TemporaryDirectory(dir=Path.cwd()) as runtime,
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server,
    ):
        server.bind(runtime + "/.s.PGSQL.55434")
        server.settimeout(20)
        server.listen(1)
        command = [
            "/usr/bin/pg_receivewal",
            "--synchronous",
            "--no-loop",
            "--directory",
            str(directory),
            "--dbname",
            f"host={runtime} port=55434 application_name=relaywal user=relaywal sslmode=disable gssencmode=disable",
        ]
        proc = subprocess.Popen(
            command, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL
        )
        try:
            conn, _ = server.accept()
            with conn, tunnel(t, 5432) as channel:

                def outbound():
                    try:
                        while data := conn.recv(65536):
                            channel.send(virtax.Chunk(bytes=data))
                        channel.end()
                    except (OSError, virtax.VirtaxError):
                        return

                task = threading.Thread(target=outbound, daemon=True)
                task.start()
                for item in channel:
                    conn.sendall(item.bytes)
                    if time.time() >= t.layout["deadline"] or Path("stop-receiver").exists():
                        break
            print("Stream finished", flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=20)
            print("Receiver exit", proc.returncode, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["receive", "check", "source", "protect", "replication", "review"]
    )
    args = parser.parse_args()
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        t(t.intent("source"), "witness")
        if args.action == "receive":
            with deadline(int(layout["deadline"] - time.time())):
                receive(t)
            return
        with deadline(45):
            if args.action in ("check", "source"):
                print(console(t.client, t.source_id, "status", ""))
                if args.action == "source":
                    print(console(t.client, t.source_id, "health", ""))
                    print(web(t))
                    print(console(t.client, t.source_id, "probe", "source"))
            elif args.action == "review":
                result = canaries(t)
                Path("witness.json").write_text(json.dumps(result))
                print("Witness recorded only source canaries", len(result))
            else:
                print(console(t.client, t.source_id, args.action, ""))
    finally:
        provider.close()


if __name__ == "__main__":
    os.umask(0o077)
    main()
