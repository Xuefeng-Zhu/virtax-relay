"""Fixed data-only worker, with BASE and OPTIONS supplied by line_driver."""

import hashlib
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

BASE = globals()["BASE"]
OPTIONS = globals()["OPTIONS"]
COLD_SHA = globals()["COLD_SHA"]


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _fsync_dir(d):
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_text(path, text):
    tmp = path.parent / ("." + path.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def atomic_write_json(path, obj):
    tmp = path.parent / ("." + path.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


TRIAL = sys.argv[1]
MODE = sys.argv[2] if len(sys.argv) > 2 else "native"

if MODE == "local":
    BASE_DIR = Path.cwd() / "A"
elif MODE == "cold":
    BASE_DIR = Path.cwd() / "cold"
else:
    BASE_DIR = Path("/relay-task")

BASE_DIR.mkdir(parents=True, exist_ok=True)

index_path = BASE_DIR / "index.js"
status_path = BASE_DIR / "status.json"
input_path = BASE_DIR / "input.json"

# Random continuity witness. Publish the opening only after the fork boundary.
salt = secrets.token_hex(32)
marker = hashlib.sha256(salt.encode()).hexdigest()

if COLD_SHA is not None or MODE == "cold":
    # Local and OCI cold boots must independently recover the exact frozen bytes.
    if BASE is not None or OPTIONS or not index_path.is_file():
        raise ValueError("cold baseline unavailable")
    BASE = index_path.read_bytes().decode("utf-8")
    if sha(BASE) != COLD_SHA:
        raise ValueError("cold baseline changed")
else:
    if index_path.exists():
        if index_path.read_bytes() != BASE.encode():
            raise Exception("disk index.js does not match BASE")
        # retain existing file, do not rewrite
    else:
        atomic_write_text(index_path, BASE)

BASE_LINES = tuple(BASE.splitlines(keepends=True))
base_sha = sha(BASE)

assigned_branch = ""  # '' unassigned, then 'A' or 'B'; never switches once set
current_seq = 0
current_source = BASE
current_sha = base_sha
is_child = False
forked_pid = None


def publish(branch, nonce, seq, source_text, source_sha, answer=None):
    if answer is None:
        answer = hashlib.sha256((marker + ":" + nonce + ":" + source_sha).encode()).hexdigest()
    st = {
        "trial": TRIAL,
        "marker": marker,
        "base_sha256": base_sha,
        "seq": seq,
        "sha256": source_sha,
        "pid": os.getpid(),
        "nonce": nonce,
        "branch": branch,
        "source": source_text,
        "answer": answer,
        "opening": salt if nonce else "",
    }
    atomic_write_json(status_path, st)


# Initial status: answer is empty string per spec
publish("cold" if MODE == "cold" else "", "", 0, BASE, base_sha, answer="")


def valid_nonce(n):
    return isinstance(n, str) and len(n) == 64 and all(c in "0123456789abcdef" for c in n)


deadline = time.monotonic() + 420

try:
    while time.monotonic() < deadline:
        if not input_path.exists():
            time.sleep(0.05)
            continue

        try:
            with open(input_path, "r") as f:
                msg = json.load(f)
        except (json.JSONDecodeError, OSError):
            time.sleep(0.05)
            continue

        try:
            input_path.unlink()
        except OSError:
            pass

        if not isinstance(msg, dict):
            raise Exception("message is not a dict")

        op = msg.get("op")

        if op == "fork":
            if MODE != "local":
                raise Exception("fork only allowed in local mode")
            if assigned_branch:
                raise Exception("fork already done")

            parent = BASE_DIR.parent
            b_dir = parent / "B"
            cold_dir = parent / "cold"

            # Copy A to siblings BEFORE forking
            shutil.copytree(BASE_DIR, b_dir)
            shutil.copytree(BASE_DIR, cold_dir)

            pid = os.fork()
            if pid == 0:
                # Child B: redirect paths to sibling B, reissue status
                is_child = True
                BASE_DIR = b_dir
                index_path = BASE_DIR / "index.js"
                status_path = BASE_DIR / "status.json"
                input_path = BASE_DIR / "input.json"
                assigned_branch = "B"
                publish("B", "", 0, current_source, current_sha, answer="")
            else:
                # Parent A
                assigned_branch = "A"
                forked_pid = pid
                publish("A", "", 0, current_source, current_sha, answer="")

        elif op == "apply":
            branch = msg.get("branch")
            number = msg.get("number")
            nonce = msg.get("nonce")
            source = msg.get("source")

            if branch not in ("A", "B"):
                raise Exception("invalid branch")
            if number not in (1, 2):
                raise Exception("invalid number")
            if not valid_nonce(nonce):
                raise Exception("invalid nonce")
            if not isinstance(source, str):
                raise Exception("invalid source")

            key = branch + str(number)
            if key not in OPTIONS:
                raise Exception("unknown option key: " + key)
            if sha(source) != OPTIONS[key]:
                raise Exception("source digest mismatch for " + key)

            if number != current_seq + 1:
                raise Exception("sequence violation: expected %d got %d" % (current_seq + 1, number))

            if current_seq == 0:
                if "".join(BASE_LINES) != BASE:
                    raise Exception("in-memory lines do not reproduce BASE")

            if not assigned_branch:
                assigned_branch = branch
            elif assigned_branch != branch:
                raise Exception("branch switch not allowed")

            if index_path.read_bytes() != current_source.encode():
                raise ValueError("branch disk changed before apply")
            atomic_write_text(index_path, source)
            disk_text = index_path.read_bytes().decode("utf-8")
            disk_sha = sha(disk_text)

            current_seq = number
            current_source = disk_text
            current_sha = disk_sha

            publish(branch, nonce, number, disk_text, disk_sha)

        elif op == "check":
            branch = msg.get("branch")
            nonce = msg.get("nonce")

            if branch not in ("A", "B", "cold"):
                raise Exception("invalid branch")
            if not valid_nonce(nonce):
                raise Exception("invalid nonce")

            my_identity = "cold" if MODE == "cold" else assigned_branch
            if my_identity and branch != my_identity:
                raise Exception("branch mismatch: I am %r not %r" % (my_identity, branch))

            if msg.get("number") != current_seq or index_path.read_bytes() != current_source.encode():
                raise ValueError("sequence or disk changed")
            # NO mutation, NO seq increment
            publish(branch, nonce, current_seq, current_source, current_sha)

        elif op == "stop":
            if MODE not in {"local", "cold"}:
                raise Exception("stop only allowed in local mode")
            break

        else:
            raise Exception("unknown op: " + repr(op))

finally:
    if is_child:
        os._exit(0)
    if forked_pid is not None:
        os.waitpid(forked_pid, 0)
