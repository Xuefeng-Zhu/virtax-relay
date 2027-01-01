"""Driver for the local synthetic line-branch QA experiment (stdlib only).

The fixed guest program (scripts/line_guest.py, provided separately) runs
outside this process.  This module only builds the guest text via
guest_text(), spawns it as isolated processes, and exchanges JSON messages
through atomic mailbox files.  No untrusted string is evaluated here.
"""

import abc
import hashlib
import json
import math
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

_HEX = frozenset("0123456789abcdef")
_TIMEOUT = 8.0
_BRANCHES = ("A", "B", "cold")


def sha(text):
    """SHA-256 hex digest of a string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_hex64(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX for ch in value)


def guest_text(base, options):
    """Build the guest program: BASE/OPTIONS first lines + fixed guest source."""
    header = (
        "BASE = "
        + repr(base)
        + "\n"
        + "OPTIONS = "
        + repr({key: sha(text) for key, text in options.items()})
        + "\n"
    )
    return header + "COLD_SHA = None\n" + _worker()


def cold_text(expected):
    """A disk-only restart receives a digest, never a second copy of index.js."""
    if not _is_hex64(expected):
        raise ValueError("invalid cold baseline")
    return f"BASE = None\nOPTIONS = {{}}\nCOLD_SHA = {expected!r}\n" + _worker()


def _worker():
    return (Path(__file__).resolve().parents[1] / "scripts" / "line_guest.py").read_text(
        encoding="utf-8"
    )


class Driver(abc.ABC):
    """Shared core; subclasses implement the transport hooks."""

    mode = "local-fork"

    def __init__(self):
        self.trial = "line_" + uuid.uuid4().hex
        self._t0 = None
        self._prepared = False
        self._closed = False
        self._seq = {"A": 0, "B": 0, "cold": 0}
        self._pids = {}
        self._final = {}
        self._observations = []
        self._marker = None
        self._cold_marker = None
        self._base_sha256 = None
        self._baseline_source = None
        self._baseline_sha = None

    # -- abstract hooks -----------------------------------------------------

    @abc.abstractmethod
    def _prepare(self, text):
        """Start the guest(s); return (prepared_status_dict, cold_status_dict)."""

    @abc.abstractmethod
    def _exchange(self, messages):
        """Publish ALL messages first, then wait; return {branch: status}."""

    @abc.abstractmethod
    def close(self):
        """Release all resources; must be idempotent."""

    # -- shared status validation -------------------------------------------

    def _status_fields(self, st):
        if not isinstance(st, dict):
            raise ValueError("status is not a dict")
        for key in (
            "trial",
            "branch",
            "marker",
            "opening",
            "seq",
            "nonce",
            "sha256",
            "base_sha256",
            "pid",
            "source",
        ):
            if key not in st:
                raise ValueError("status missing " + key)
        for key in ("trial", "branch", "marker", "opening", "nonce", "sha256", "base_sha256", "source"):
            if not isinstance(st[key], str):
                raise ValueError("status field not a string: " + key)
        if isinstance(st["seq"], bool) or not isinstance(st["seq"], int):
            raise ValueError("status seq is not an int")
        if isinstance(st["pid"], bool) or not isinstance(st["pid"], int):
            raise ValueError("status pid is not an int")
        if sha(st["source"]) != st["sha256"]:
            raise ValueError("status source digest mismatch")
        if not _is_hex64(st["marker"]) or not _is_hex64(st["base_sha256"]):
            raise ValueError("status marker/base_sha256 not 64hex")

    def _check_op_status(self, st, name, msg):
        """Validate a status produced after an apply or check message."""
        self._status_fields(st)
        if st["trial"] != self.trial:
            raise ValueError("status trial mismatch")
        if st["branch"] != name:
            raise ValueError("status branch mismatch")
        if st["nonce"] != msg["nonce"]:
            raise ValueError("status nonce mismatch")
        if st["seq"] != msg["number"]:
            raise ValueError("status seq mismatch")
        if st["base_sha256"] != self._base_sha256:
            raise ValueError("status base_sha256 changed")
        if not _is_hex64(st["opening"]) or sha(st["opening"]) != st["marker"]:
            raise ValueError("status opening does not reveal marker")
        known = self._pids.get(name)
        if known is None:
            self._pids[name] = st["pid"]
        elif known != st["pid"]:
            raise ValueError("status pid changed for branch " + name)

    # -- public API ----------------------------------------------------------

    def prepare(self, text):
        if self._prepared or self._closed:
            raise RuntimeError("driver already used")
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        self._t0 = time.monotonic()
        try:
            prepared, cold = self._prepare(text)
            for st, branch in ((prepared, "A"), (cold, "cold")):
                self._status_fields(st)
                if st["trial"] != self.trial:
                    raise ValueError("status trial mismatch")
                if st["branch"] != (branch if self.mode == "local-fork" else ""):
                    raise ValueError("status branch mismatch")
                if st["seq"] != 0:
                    raise ValueError("status seq is not zero")
                if st["opening"] != "":
                    raise ValueError("opening already revealed at prepare")
            if prepared["source"] != cold["source"] or prepared["sha256"] != cold["sha256"]:
                raise ValueError("baseline source/digest not identical")
            if prepared["base_sha256"] != cold["base_sha256"]:
                raise ValueError("baseline base_sha256 not identical")
            if prepared["marker"] == cold["marker"]:
                raise ValueError("prepared and cold markers do not differ")
            self._marker = prepared["marker"]
            self._cold_marker = cold["marker"]
            self._base_sha256 = prepared["base_sha256"]
            self._baseline_source = prepared["source"]
            self._baseline_sha = prepared["sha256"]
            self._final = {"A": prepared["source"], "B": prepared["source"]}
            self._pids = {"A": prepared["pid"], "cold": cold["pid"]}
            self._prepared = True
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise

    def apply(self, requests):
        """requests: {branch: (seq, source)}; returns {branch: readback source}."""
        if not self._prepared or self._closed:
            raise RuntimeError("driver is not prepared")
        if not isinstance(requests, dict) or not requests:
            raise ValueError("requests must be a non-empty dict")
        messages = {}
        for name, req in requests.items():
            if name not in ("A", "B"):
                raise ValueError("cannot apply to branch " + repr(name))
            if not isinstance(req, tuple) or len(req) != 2:
                raise ValueError("request must be a (number, source) tuple")
            number, source = req
            if isinstance(number, bool) or not isinstance(number, int) or not isinstance(source, str):
                raise ValueError("bad apply request for " + name)
            if number != self._seq[name] + 1:
                raise ValueError("bad seq for branch " + name)
            messages[name] = {
                "op": "apply",
                "number": number,
                "branch": name,
                "nonce": secrets.token_hex(32),
                "source": source,
            }
        statuses = self._exchange(messages)
        if not isinstance(statuses, dict) or set(statuses) != set(messages):
            raise ValueError("exchange returned wrong branch set")
        for name, msg in messages.items():
            st = statuses[name]
            self._check_op_status(st, name, msg)
            if st["marker"] != self._marker:
                raise ValueError("marker not bound to prepared A/B")
            if st["sha256"] != sha(msg["source"]):
                raise ValueError("payload sha mismatch")
            if st["source"] != msg["source"]:
                raise ValueError("readback text mismatch")
        result = {}
        for name, msg in messages.items():
            st = statuses[name]
            self._seq[name] = msg["number"]
            self._final[name] = st["source"]
            self._observations.append(
                {
                    "name": name,
                    "seq": st["seq"],
                    "pid": st["pid"],
                    "marker": st["marker"],
                    "opening": st["opening"],
                    "nonce": msg["nonce"],
                    "sha256": st["sha256"],
                }
            )
            result[name] = st["source"]
        return result

    def finish(self):
        """Fresh check readbacks for A, B, cold; returns the proof dict."""
        if not self._prepared or self._closed:
            raise RuntimeError("driver is not prepared")
        messages = {
            name: {
                "op": "check",
                "number": self._seq[name],
                "branch": name,
                "nonce": secrets.token_hex(32),
            }
            for name in _BRANCHES
        }
        statuses = self._exchange(messages)
        if not isinstance(statuses, dict) or set(statuses) != set(messages):
            raise ValueError("exchange returned wrong branch set")
        for name, msg in messages.items():
            self._check_op_status(statuses[name], name, msg)
        a, b, c = statuses["A"], statuses["B"], statuses["cold"]
        if a["marker"] != self._marker or b["marker"] != self._marker:
            raise ValueError("A/B no longer show the prepared marker")
        if c["marker"] != self._cold_marker or c["marker"] == self._marker:
            raise ValueError("cold marker is not distinct")
        if a["source"] != self._final["A"] or b["source"] != self._final["B"]:
            raise ValueError("branch final source changed")
        if a["source"] == b["source"]:
            raise ValueError("A and B final sources must differ")
        if c["source"] != self._baseline_source or c["sha256"] != self._baseline_sha:
            raise ValueError("cold is no longer at baseline")
        return {
            "marker": self._marker,
            "cold_marker": self._cold_marker,
            "base_sha256": self._base_sha256,
            "elapsed_ms": round((time.monotonic() - self._t0) * 1000.0, 3),
            "isolated": True,
            "branches": [
                {
                    "name": name,
                    "pid": statuses[name]["pid"],
                    "seq": statuses[name]["seq"],
                    "sha256": statuses[name]["sha256"],
                    "opening": statuses[name]["opening"],
                    "nonce": messages[name]["nonce"],
                    "marker": statuses[name]["marker"],
                }
                for name in _BRANCHES
            ],
            "observations": [dict(o) for o in self._observations],
        }


def _repo_base_sha():
    try:
        from . import repo_patch
    except ImportError:
        import repo_patch
    return sha(repo_patch.base())


def validate_proof(proof, branches, mode, *, expected_base=None):
    """Crosscheck a proof against the attempted drafts; raises on any mismatch."""
    if mode not in ("local-fork", "virtax"):
        raise ValueError("unknown mode " + repr(mode))
    if not isinstance(proof, dict):
        raise ValueError("proof must be a dict")
    for key in (
        "marker",
        "cold_marker",
        "base_sha256",
        "elapsed_ms",
        "isolated",
        "branches",
        "observations",
    ):
        if key not in proof:
            raise ValueError("proof missing " + key)
    marker = proof["marker"]
    cold_marker = proof["cold_marker"]
    base_sha256 = proof["base_sha256"]
    for label, value in (("marker", marker), ("cold_marker", cold_marker), ("base_sha256", base_sha256)):
        if not _is_hex64(value):
            raise ValueError(label + " is not 64hex")
    if marker == cold_marker:
        raise ValueError("marker and cold_marker must differ")
    if proof["isolated"] is not True:
        raise ValueError("isolated must be true")
    elapsed = proof["elapsed_ms"]
    if (
        isinstance(elapsed, bool)
        or not isinstance(elapsed, (int, float))
        or not math.isfinite(elapsed)
        or elapsed < 0
    ):
        raise ValueError("bad elapsed_ms")
    expected = expected_base if expected_base is not None else _repo_base_sha()
    if base_sha256 != expected:
        raise ValueError("proof base mismatch")

    entries = proof["branches"]
    if not isinstance(entries, list) or len(entries) != 3:
        raise ValueError("proof branches must list A, B, cold")
    by_name = {}
    nonces = []
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError("bad proof branch entry")
        for key in ("name", "pid", "seq", "sha256", "opening", "nonce", "marker"):
            if key not in e:
                raise ValueError("proof branch entry missing " + key)
        name = e["name"]
        if name not in _BRANCHES or name in by_name:
            raise ValueError("bad proof branch name")
        by_name[name] = e
        for key in ("sha256", "opening", "nonce", "marker"):
            if not _is_hex64(e[key]):
                raise ValueError("proof branch field not 64hex: " + key)
        if sha(e["opening"]) != e["marker"]:
            raise ValueError("proof branch opening/marker mismatch")
        if isinstance(e["pid"], bool) or not isinstance(e["pid"], int):
            raise ValueError("bad proof branch pid")
        if isinstance(e["seq"], bool) or not isinstance(e["seq"], int) or e["seq"] < 0:
            raise ValueError("bad proof branch seq")
        nonces.append(e["nonce"])
    if set(by_name) != set(_BRANCHES):
        raise ValueError("proof branches must be A, B, cold")
    if by_name["A"]["marker"] != marker or by_name["B"]["marker"] != marker:
        raise ValueError("A/B marker not bound to proof marker")
    if by_name["cold"]["marker"] != cold_marker:
        raise ValueError("cold marker mismatch")
    if by_name["A"]["sha256"] == by_name["B"]["sha256"]:
        raise ValueError("A and B final digests must differ")
    if by_name["cold"]["sha256"] != base_sha256:
        raise ValueError("cold is not at baseline")
    if by_name["cold"]["seq"] != 0:
        raise ValueError("cold seq must be 0")

    if not isinstance(branches, (list, tuple)):
        raise ValueError("branches must be a list")
    attempts = {}
    for b in branches:
        if not isinstance(b, dict) or "name" not in b or "attempts" not in b:
            raise ValueError("bad branches entry")
        name = b["name"]
        if name not in ("A", "B") or name in attempts:
            raise ValueError("bad branch name in branches")
        items = b["attempts"]
        if not isinstance(items, (list, tuple)):
            raise ValueError("attempts must be a list")
        digests = []
        for item in items:
            if not isinstance(item, dict) or not _is_hex64(item.get("sha256")):
                raise ValueError("bad attempt entry")
            digests.append(item["sha256"])
        attempts[name] = digests
    if set(attempts) != {"A", "B"}:
        raise ValueError("branches must cover A and B")

    obs = proof["observations"]
    if not isinstance(obs, list):
        raise ValueError("observations must be a list")
    per_branch = {"A": [], "B": []}
    for o in obs:
        if not isinstance(o, dict):
            raise ValueError("bad observation")
        for key in ("name", "seq", "pid", "marker", "opening", "nonce", "sha256"):
            if key not in o:
                raise ValueError("observation missing " + key)
        name = o["name"]
        if name not in ("A", "B"):
            raise ValueError("observation for invalid branch")
        for key in ("marker", "opening", "nonce", "sha256"):
            if not _is_hex64(o[key]):
                raise ValueError("observation field not 64hex: " + key)
        if sha(o["opening"]) != o["marker"]:
            raise ValueError("observation opening/marker mismatch")
        if o["marker"] != marker:
            raise ValueError("observation marker not bound to proof marker")
        if o["pid"] != by_name[name]["pid"]:
            raise ValueError("observation pid inconsistent for " + name)
        if isinstance(o["seq"], bool) or not isinstance(o["seq"], int):
            raise ValueError("bad observation seq")
        nonces.append(o["nonce"])
        per_branch[name].append(o)
    for name in ("A", "B"):
        items = sorted(per_branch[name], key=lambda o: o["seq"])
        if [o["seq"] for o in items] != list(range(1, len(items) + 1)):
            raise ValueError("observation seqs not contiguous for " + name)
        if [o["sha256"] for o in items] != attempts[name]:
            raise ValueError("observation digests do not match attempts for " + name)
        if by_name[name]["seq"] != len(items):
            raise ValueError("final seq does not match attempt count for " + name)
        if items and by_name[name]["sha256"] != items[-1]["sha256"]:
            raise ValueError("final digest does not match last attempt for " + name)
    if len(set(nonces)) != len(nonces):
        raise ValueError("nonces are not fresh and unique")
    if mode == "local-fork":
        pids = [by_name[n]["pid"] for n in _BRANCHES]
        if len(set(pids)) != len(pids):
            raise ValueError("local-fork requires distinct pids per branch")
    return True


class LocalDriver(Driver):
    """Runs the guest as local POSIX processes under a TemporaryDirectory."""

    def __init__(self):
        super().__init__()
        self._tmp = None
        self._root = None
        self._procs = []

    # -- process / mailbox helpers ------------------------------------------

    def _spawn(self, argv):
        proc = subprocess.Popen(
            argv,
            cwd=str(self._root),
            env={"LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._procs.append(proc)
        return proc

    def _read_status(self, name):
        try:
            with open(self._root / name / "status.json", "r", encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            return None
        return st if isinstance(st, dict) else None

    def _wait_status(self, name, predicate, timeout=_TIMEOUT):
        deadline = time.monotonic() + timeout
        while True:
            st = self._read_status(name)
            if st is not None and predicate(st):
                return st
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for " + name + " status")
            time.sleep(0.01)

    def _post(self, directory, message, timeout=_TIMEOUT):
        """Atomically publish one message without replacing an existing one."""
        target = directory / "input.json"
        data = json.dumps(message).encode("utf-8")
        deadline = time.monotonic() + timeout
        while True:
            tmp = directory / (".msg-" + secrets.token_hex(8) + ".tmp")
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.link(tmp, target)
            except FileExistsError:
                os.unlink(tmp)
                if time.monotonic() >= deadline:
                    raise TimeoutError("mailbox busy: " + str(target))
                time.sleep(0.01)
            else:
                os.unlink(tmp)
                return

    # -- hooks ----------------------------------------------------------------

    def _prepare(self, text):
        self._tmp = tempfile.TemporaryDirectory(prefix="line-driver-")
        self._root = Path(self._tmp.name)
        try:
            return self._prepare_run(text)
        except Exception:
            self._cleanup()
            raise

    def _prepare_run(self, text):
        self._spawn([sys.executable, "-I", "-S", "-u", "-c", text, self.trial, "local"])
        self._wait_status("A", lambda st: st.get("trial") == self.trial and st.get("seq") == 0)
        self._post(self._root / "A", {"op": "fork"})
        a = self._wait_status(
            "A",
            lambda st: st.get("trial") == self.trial and st.get("branch") == "A" and st.get("seq") == 0,
        )
        b = self._wait_status(
            "B",
            lambda st: st.get("trial") == self.trial and st.get("branch") == "B" and st.get("seq") == 0,
        )
        if a.get("marker") != b.get("marker"):
            raise RuntimeError("A/B markers differ after fork")
        second = self._spawn(
            [sys.executable, "-I", "-S", "-u", "-c", cold_text(a["sha256"]), self.trial, "cold"]
        )
        c = self._wait_status(
            "cold",
            lambda st: (
                st.get("trial") == self.trial
                and st.get("branch") == "cold"
                and st.get("seq") == 0
                and st.get("pid") == second.pid
            ),
        )
        if c.get("marker") == a.get("marker"):
            raise RuntimeError("cold marker is not distinct")
        return a, c

    def _exchange(self, messages):
        for name, msg in messages.items():
            self._post(self._root / name, msg)
        deadline = time.monotonic() + _TIMEOUT
        pending = dict(messages)
        out = {}
        while pending:
            for name, msg in list(pending.items()):
                st = self._read_status(name)
                if st is not None and st.get("trial") == self.trial and st.get("nonce") == msg["nonce"]:
                    out[name] = st
                    del pending[name]
            if pending:
                if time.monotonic() >= deadline:
                    raise TimeoutError("exchange timed out for: " + ", ".join(sorted(pending)))
                time.sleep(0.01)
        return out

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._root is not None and any(p.poll() is None for p in self._procs):
                for name in _BRANCHES:
                    directory = self._root / name
                    if directory.is_dir():
                        try:
                            self._post(directory, {"op": "stop"}, timeout=1.0)
                        except (OSError, TimeoutError):
                            pass
            deadline = time.monotonic() + 4.0
            for proc in self._procs:
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            self._cleanup()

    def _cleanup(self):
        for proc in self._procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        self._procs = []
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
            self._root = None
