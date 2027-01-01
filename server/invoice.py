"""Two synthetic invoice checks and a local, volatile worker for one run.

The hash links demonstrate continuity of private process state under a trusted
controller. They do not attest the host or authenticate the business records.
"""

import hashlib
import json
import os
import resource
import selectors
import subprocess
import sys
import threading
import time


def document(version: int = 1) -> dict:
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Only synthetic PO revisions 1 and 2 are available")
    return dict(
        version=version,
        invoice_id="DEMO-INV-1042",
        po_id="DEMO-PO-308",
        supplier="Demo Packaging Co.",
        currency="USD",
        lines=[
            dict(
                sku="CARTON-24",
                invoiced_qty=12,
                ordered_qty=10 if version == 1 else 12,
                invoice_cents=1250,
                po_cents=1250,
            ),
            dict(
                sku="TAPE-6",
                invoiced_qty=6,
                ordered_qty=6,
                invoice_cents=500,
                po_cents=500 if version == 1 else 400,
            ),
        ],
    )


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def revision(doc: dict) -> str:
    return hashlib.sha256(_canonical(doc)).hexdigest()


def _version(doc):
    expected = document(doc.get("version") if type(doc) is dict else None)
    # Python equality alone would accept True for 1 and 6.0 for 6.
    if doc != expected or _canonical(doc) != _canonical(expected):
        raise ValueError("Only the exact synthetic documents are supported")
    return expected["version"]


def _match(doc):
    """Index and extend the immutable invoice once, independently of PO terms."""
    rows = {
        r["sku"]: dict(
            qty=r["invoiced_qty"],
            cents=r["invoice_cents"],
            subtotal=r["invoiced_qty"] * r["invoice_cents"],
        )
        for r in doc["lines"]
    }
    identity = {k: doc[k] for k in ("invoice_id", "po_id", "supplier", "currency")}
    return dict(**identity, rows=rows, invoice_total=sum(r["subtotal"] for r in rows.values()))


def context_sha256(doc: dict) -> str:
    return revision(_match(document(_version(doc))))


def _compare(context, doc):
    po_total = 0
    exceptions = []
    for order in doc["lines"]:
        sku = order["sku"]
        matched = context["rows"][sku]
        subtotal = order["ordered_qty"] * order["po_cents"]
        po_total += subtotal
        if matched["qty"] != order["ordered_qty"] or matched["cents"] != order["po_cents"]:
            reason = "quantity" if matched["qty"] != order["ordered_qty"] else "unit_price"
            exceptions.append(dict(sku=sku, reason=reason, variance=matched["subtotal"] - subtotal))
    return dict(
        invoice_total=context["invoice_total"],
        po_total=po_total,
        variance=context["invoice_total"] - po_total,
        exceptions=exceptions,
        decision="review" if exceptions else "matched",
    )


def calculate(doc: dict) -> dict:
    checked = document(_version(doc))
    return _compare(_match(checked), checked)


_LIMIT = 1 + 2 * 256  # inspect, then complete pause/resume pairs
_TIMEOUT = 3
_MAX_LINE = 2048


def _next(command, seq, version):
    # The one-byte protocol admits no document content or caller-supplied code.
    if seq >= _LIMIT:
        raise RuntimeError("Resident witness limit reached")
    if seq == 0 and command == b"i":
        return 1
    if seq % 2 and command == b"p":
        return version
    if seq and not seq % 2 and command in (b"1", b"2") and int(command) >= version:
        return int(command)
    raise RuntimeError("Invalid resident transition")


def _serve():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    links = [os.urandom(32)]
    for _ in range(_LIMIT + 1):  # leave the seed undisclosed even on the last turn
        links.append(hashlib.sha256(links[-1]).digest())
    previous = links.pop().hex()
    print(previous, flush=True)
    seq = version = 0
    while command := sys.stdin.buffer.read(1):
        version = _next(command, seq, version)
        doc = document(version)
        if seq == 0:
            context = _match(doc)
        seq += 1
        proof = links.pop().hex()
        record = dict(
            pid=os.getpid(),
            seq=seq,
            context_sha256=revision(context),
            proof=proof,
            previous=previous,
            revision=revision(doc),
            result=_compare(context, doc),
        )
        print(json.dumps(record), flush=True)
        previous = proof


def _line(stream):
    """A partial line cannot extend the absolute deadline."""
    deadline = time.monotonic() + _TIMEOUT
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while len(data) < _MAX_LINE:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise RuntimeError("Resident response timeout")
            chunk = os.read(stream.fileno(), _MAX_LINE - len(data))
            if not chunk:
                raise RuntimeError("Resident exited")
            data.extend(chunk)
            if b"\n" in data:
                if data.index(b"\n") != len(data) - 1:
                    break
                return data[:-1].decode("ascii")
    raise RuntimeError("Invalid resident response framing")


def _link(value):
    if type(value) is not str or len(value) != 64 or bytes.fromhex(value).hex() != value:
        raise ValueError("Invalid hash link")
    return bytes.fromhex(value)


class Resident:
    """One process and one witness chain. An uncertain turn invalidates both."""

    def __init__(self):
        self._lock = threading.RLock()
        self._seq = self._version = 0
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-u", os.path.abspath(__file__)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                cwd="/",
                env={},
                bufsize=0,
            )
        except OSError:
            raise RuntimeError("Resident failed to launch") from None
        try:
            os.set_blocking(self._process.stdin.fileno(), False)
            self.commitment = self._previous = _line(self._process.stdout)
            _link(self.commitment)
        except (OSError, RuntimeError, ValueError):
            self.close()
            raise RuntimeError("Resident failed to initialize") from None

    def alive(self) -> bool:
        return self._process.poll() is None

    def inspect(self, doc: dict) -> dict:
        if _version(doc) != 1:
            raise ValueError("Inspection requires PO revision 1")
        return self._request(b"i")

    def pause(self) -> dict:
        return self._request(b"p")

    def resume(self, doc: dict) -> dict:
        return self._request(str(_version(doc)).encode())

    def _request(self, command):
        with self._lock:
            version = _next(command, self._seq, self._version)
            doc = document(version)
            p = self._process
            try:
                if not self.alive() or p.stdin.write(command) != 1:
                    raise RuntimeError("Resident unavailable")
                record = json.loads(_line(p.stdout))
                proof = record["proof"]
                expected = dict(
                    pid=p.pid,
                    seq=self._seq + 1,
                    context_sha256=context_sha256(doc),
                    proof=proof,
                    previous=self._previous,
                    revision=revision(doc),
                    result=calculate(doc),
                )
                previous = hashlib.sha256(_link(proof)).hexdigest()
                if previous != self._previous or _canonical(record) != _canonical(expected):
                    raise ValueError("Witness mismatch")
            except (KeyError, OSError, RuntimeError, TypeError, ValueError, RecursionError):
                self.close()
                raise RuntimeError("Resident unavailable or invalid witness") from None
            self._version, self._seq, self._previous = version, self._seq + 1, proof
            return record

    def close(self) -> None:
        with self._lock:
            p = self._process
            p.stdin.close()  # EOF also ends the worker if the parent disappears.
            p.stdout.close()
            try:
                p.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=1)


if __name__ == "__main__":
    _serve()
