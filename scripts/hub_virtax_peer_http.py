"""Self-contained observer sent only to the existing private EFI lab peer."""

import ipaddress
import json
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

GET = b"GET /orders HTTP/1.0\r\nHost: web\r\nConnection: close\r\n\r\n"
LIMIT = 16384


def check_pair(source, peer):
    # Exact pair allocated by Builder.network. No DNS, other ports or redirects.
    a, b, c, d = ipaddress.IPv4Address(source).packed
    if not (a == 10 and 110 <= b < 124 and c < 250 and d == 2 and peer == f"10.{b}.{c}.3"):
        raise ValueError("Not a synthetic EFI pair")


def request(source, peer, expected, start, index, scheduled):
    check_pair(source, peer)
    now = time.monotonic_ns()
    sent = (now - start) // 1000
    row = dict(
        id=f"r{index}",
        attempt=1,
        route="GET /orders",
        scheduled_ms=scheduled,
        sent_us=sent,
        lag_us=sent - scheduled * 1000,
        dataset_ok=False,
        reply_us=None,
    )
    stage = "connect"

    def remaining():
        left = 3 - (time.monotonic_ns() - now) / 1e9
        if left <= 0:
            raise TimeoutError
        return left

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((peer, 0))
            sock.settimeout(remaining())
            sock.connect((source, 8080))
            connected = time.monotonic_ns()
            row["connect_us"] = (connected - now) // 1000
            stage = "send"
            sock.settimeout(remaining())
            sock.sendall(GET)
            written = time.monotonic_ns()
            row["send_us"] = (written - connected) // 1000
            stage = "first_byte"
            data = bytearray()
            while True:
                sock.settimeout(remaining())
                block = sock.recv(LIMIT + 1 - len(data))
                if not block:
                    break
                if not data:
                    first = time.monotonic_ns()
                    row["ttfb_us"] = (first - now) // 1000
                    row["first_byte_us"] = (first - written) // 1000
                    stage = "receive"
                data.extend(block)
                if len(data) > LIMIT:
                    raise ValueError
            if not data:
                raise EOFError
            end = time.monotonic_ns()
            row.update(receive_us=(end - first) // 1000, reply_us=sent + (end - now) // 1000)
        stage = "response"
        headers, raw = data.split(b"\r\n\r\n", 1)
        row["status"] = int(headers.splitlines()[0].split()[1])
        if row["status"] != 200:
            raise ValueError
        obj = json.loads(raw)
        if obj["version"] != 42 or type(obj["ticks"]) is not int or obj["ticks"] <= 0:
            raise ValueError
        row.update(ticks=obj["ticks"], dataset_ok=obj.get("orders") == expected)
    except Exception as exc:
        row.update(error=type(exc).__name__, stage=stage)
    row["elapsed_us"] = (time.monotonic_ns() - now) // 1000
    row["timeout"] = row["reply_us"] is None or row["elapsed_us"] >= 3_000_000
    return row


def main(source, peer, seconds, rate, dataset):
    check_pair(source, peer)
    seconds, rate = int(seconds), int(rate)
    if not (10 <= seconds <= 600 and seconds % 10 == 0 and 1 <= rate <= 20):
        raise ValueError("Invalid sample plan")
    expected = [
        [1105, "incompatible"],
        [1106, {"normal": "incompatible", "degraded": "queued"}[dataset]],
    ]
    while (command := input()) == "clock":
        print(time.monotonic_ns(), flush=True)
    start = int(command)
    if not 0 < start - time.monotonic_ns() <= 2_000_000_000:
        raise ValueError("Missed start")
    with ThreadPoolExecutor(max_workers=12) as pool:
        pending = []
        for i in range(seconds * rate):
            scheduled = 1000 * i // rate
            delay = (start + scheduled * 1_000_000 - time.monotonic_ns()) / 1e9
            if delay > 0:
                time.sleep(delay)
            pending.append(pool.submit(request, source, peer, expected, start, i, scheduled))
            while pending and pending[0].done():
                print(json.dumps(pending.pop(0).result()), flush=True)
        for future in pending:
            print(json.dumps(future.result()), flush=True)
    if input() == "clock":
        print(time.monotonic_ns(), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
