"""Standalone OCI command. Only public responses and requests touch the mailbox."""

import hashlib
import json
import os
import sys
import time
import zlib
from pathlib import Path

MIB = 1 << 20
SLICE = 256 << 10
LOW = 192
URGENT = 1
CUT = LOW // 2
TOTAL = LOW * 2


def rss_bytes():
    return next(
        int(row.split()[1]) * 1024
        for row in Path("/proc/self/status").read_text().splitlines()
        if row.startswith("VmRSS:")
    )


class Compressor:
    """One deterministic stream, including live zlib and digest state across the barrier."""

    def __init__(self, trial, role):
        self.trial, self.role = trial, role
        self.size = LOW if role == "low" else URGENT
        self.limit = TOTAL if role == "low" else URGENT
        self.blocks = [
            hashlib.shake_256(f"intermission/{role}/{i}".encode()).digest(MIB) for i in range(self.size)
        ]
        self.encoder = zlib.compressobj(level=1)
        self.output = hashlib.sha256()
        self.incarnation = os.urandom(16).hex()
        self.hops = [os.urandom(32)]
        for _ in range(8):
            self.hops.append(hashlib.sha256(self.hops[-1]).digest())
        self.done = self.seq = self.output_bytes = self.work_ns = 0

    def _memory_digest(self):
        # Re-read every retained page on each challenge, including after wake.
        memory = hashlib.sha256()
        for block in self.blocks:
            memory.update(block)
        return memory.digest()

    def report(self, nonce=""):
        return self._report(nonce, self._memory_digest())

    def _report(self, nonce, memory_digest):
        proof = self.hops[-1]
        answer = hashlib.sha256(bytes.fromhex(nonce) + proof + memory_digest + self.output.digest())
        return dict(
            trial=self.trial,
            role=self.role,
            pid=os.getpid(),
            incarnation=self.incarnation,
            seq=self.seq,
            nonce=nonce,
            proof=proof.hex(),
            answer=answer.hexdigest(),
            rss_bytes=rss_bytes(),
            input_mib=len(self.blocks),
            input_sha256=memory_digest.hex(),
            processed_mib=self.done,
            work_ns=self.work_ns,
            output_bytes=self.output_bytes,
            output_sha256=self.output.hexdigest(),
        )

    def advance(self, message, *, mark=0, publish=None):
        target = message["target"]
        if (
            message["trial"] != self.trial
            or message["incarnation"] != self.incarnation
            or message["seq"] != self.seq + 1
            or len(bytes.fromhex(message["nonce"])) != 16
            or not self.done <= target <= self.limit
            or len(self.hops) <= 1
        ):
            raise ValueError("unexpected command")
        memory_digest = None
        if mark and self.role == "low" and self.seq == 0 and target == CUT:
            if type(mark) is not int or not 0 < mark < CUT or not callable(publish):
                raise ValueError("invalid progress mark")
            # Read the immutable input once, after accepting this challenge. Only the
            # final reply advances the proof chain and binds the new output digest.
            memory_digest = self._memory_digest()
        start = time.monotonic_ns()
        old = self.done
        while self.done < target:
            # Bound transient output buffers while preserving the original
            # resident input, zlib stream and MiB progress boundaries.
            block = memoryview(self.blocks[self.done % self.size])
            width = SLICE if self.role == "low" else MIB
            for offset in range(0, MIB, width):
                data = self.encoder.compress(block[offset : offset + width])
                self.output.update(data)
                self.output_bytes += len(data)
            self.done += 1
            if self.done == self.limit:
                data = self.encoder.flush()
                self.output.update(data)
                self.output_bytes += len(data)
            if memory_digest is not None and self.done == mark:
                # This atomic publication counts toward work time. Continue immediately.
                publish(
                    dict(
                        trial=self.trial,
                        incarnation=self.incarnation,
                        seq=1,
                        nonce=message["nonce"],
                        processed_mib=self.done,
                        input_sha256=memory_digest.hex(),
                    )
                )
        if self.done != old:
            self.work_ns += time.monotonic_ns() - start
        self.seq += 1
        self.hops.pop()
        if memory_digest is not None:
            return self._report(message["nonce"], memory_digest)
        return self.report(message["nonce"])


def prepare_mailbox(folder, trial, role):
    # An OCI cold start can reuse the boot disk. Only replace our own last
    # public report. An unconsumed request or foreign directory is ambiguous.
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise ValueError("unsafe mailbox")
    status = folder / "status.json"
    entries = list(folder.iterdir())
    if entries:
        if entries != [status] or status.is_symlink() or not status.is_file():
            raise ValueError("unexpected mailbox contents")
        prior = json.loads(status.read_bytes())
        if (prior.get("trial"), prior.get("role")) != (trial, role):
            raise ValueError("foreign mailbox")
        status.unlink()


def serve(trial, role, mark=0):
    mark = int(mark)
    if mark not in (0, 82, 84) or (mark and role != "low"):
        raise ValueError("invalid progress mark")
    folder = Path("/tmp/intermission")
    prepare_mailbox(folder, trial, role)
    inbox = folder / "input.json"

    def publish(report):
        tmp = folder / ".new"
        tmp.write_text(json.dumps(report))
        tmp.replace(folder / "status.json")

    job = Compressor(trial, role)
    publish(job.report())
    while True:
        try:
            request = inbox.read_bytes()
        except FileNotFoundError:
            time.sleep(0.002)
            continue
        inbox.unlink()
        publish(job.advance(json.loads(request), mark=mark, publish=publish))


if __name__ == "__main__":
    serve(*sys.argv[1:])
