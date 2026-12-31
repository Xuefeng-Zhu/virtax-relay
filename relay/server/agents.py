"""Trusted local CLI adapters for the coding & QA roles.

Public pair: {"coding": profile, "qa": profile} where a profile is
{"id", "model", "fingerprint", "protocol"} and never contains paths.
Custom adapters are operator-supplied single executables (no arguments)
speaking relay-cli/1 JSON lines over stdin/stdout; the built-in pair
uses vibe/1 via the legacy order broker.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time

PROTOCOL_RELAY = "relay-cli/1"
PROTOCOL_VIBE = "vibe/1"
BUILTIN_ID = "vibe"
BUILTIN_MODEL = "mistral-5-0-flash"
ADAPTER_VERSION = "1.2.3"
TIMEOUT = 90
MAX_CONFIG_BYTES = 16 * 1024
MAX_PROMPT_BYTES = 64 * 1024
MAX_STDOUT_BYTES = 32 * 1024
ROLES = ("coding", "qa")
RESERVED_IDS = frozenset({BUILTIN_ID})

_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_SEMVER_RE = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")

PROFILE_KEYS = frozenset({"id", "model", "fingerprint", "protocol"})
CONFIG_KEYS = frozenset({"id", "model", "executable", "sha256"})
RESPONSE_KEYS = frozenset(
    {
        "protocol",
        "role",
        "model",
        "prompt_sha256",
        "text",
        "version",
        "steps",
        "tools",
        "cost_usd",
        "usage",
    }
)
USAGE_KEYS = frozenset({"input_tokens", "output_tokens", "total_tokens", "cached_input_tokens"})
LEGACY_META_KEYS = frozenset(
    {"model", "version", "steps", "usage", "cost_usd", "elapsed_ms", "prompt_sha256", "response_sha256"}
)
CUSTOM_META_KEYS = LEGACY_META_KEYS | {"agent_id", "role", "fingerprint"}


def _invalid():
    raise ValueError("invalid agent config")


def _malformed():
    raise RuntimeError("malformed adapter response")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_executable(path, sha256):
    """Re-verify a configured adapter executable; False on any failure."""
    try:
        if not isinstance(path, str) or not os.path.isabs(path):
            return False
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return False
        if info.st_uid not in (os.geteuid(), 0):
            return False
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return False
        if not info.st_mode & stat.S_IXUSR:
            return False
        if not os.access(path, os.X_OK):
            return False
        return _sha256_file(path) == sha256
    except OSError:
        return False


def _reject_constant(_value):
    raise ValueError("non-finite number")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite number")
    return result


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _load_json(raw):
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
    )


def _parse_entry(entry):
    if not isinstance(entry, dict) or set(entry) != CONFIG_KEYS:
        _invalid()
    agent_id, model = entry["id"], entry["model"]
    executable, sha256 = entry["executable"], entry["sha256"]
    if (
        not isinstance(agent_id, str)
        or len(agent_id) > 64
        or not _ID_RE.fullmatch(agent_id)
        or agent_id in RESERVED_IDS
    ):
        _invalid()
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
        _invalid()
    if not isinstance(sha256, str) or not _HEX64_RE.fullmatch(sha256):
        _invalid()
    if not _verify_executable(executable, sha256):
        _invalid()
    fingerprint = hashlib.sha256(
        json.dumps({"id": agent_id, "model": model, "sha256": sha256}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    public = {"id": agent_id, "model": model, "fingerprint": fingerprint, "protocol": PROTOCOL_RELAY}
    return {
        "id": agent_id,
        "model": model,
        "executable": executable,
        "sha256": sha256,
        "fingerprint": fingerprint,
        "protocol": PROTOCOL_RELAY,
        "public": public,
    }


def load(path):
    """Load a closed local config JSON into a Pair; no CLI is invoked."""
    try:
        info = os.lstat(path)
    except OSError:
        _invalid()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        or info.st_size > MAX_CONFIG_BYTES
    ):
        _invalid()
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        _invalid()
    if len(raw) > MAX_CONFIG_BYTES:
        _invalid()
    try:
        data = _load_json(raw)
    except (UnicodeDecodeError, ValueError):
        _invalid()
    if not isinstance(data, dict) or set(data) != set(ROLES):
        _invalid()
    profiles = {role: _parse_entry(data[role]) for role in ROLES}
    return Pair(profiles["coding"], profiles["qa"])


def builtin():
    """Pair backed by the explicit built-in vibe adapter (both roles)."""
    fingerprint = hashlib.sha256(("vibe-adapter/" + ADAPTER_VERSION).encode("utf-8")).hexdigest()
    public = {
        "id": BUILTIN_ID,
        "model": BUILTIN_MODEL,
        "fingerprint": fingerprint,
        "protocol": PROTOCOL_VIBE,
    }
    profile = dict(public, public=dict(public))
    return Pair(dict(profile), dict(profile), builtin=True)


class Pair:
    """A coding/qa adapter pair: both built-in vibe or both custom CLI."""

    def __init__(self, coding, qa, builtin=False):
        self._builtin = builtin
        self._profiles = {"coding": coding, "qa": qa}

    def public(self):
        """Fresh public pair; contains no paths."""
        return {role: dict(p["public"]) for role, p in self._profiles.items()}

    def check(self):
        """Re-verify executable hashes, or built-in availability."""
        if self._builtin:
            return shutil.which("vibe") is not None
        return all(_verify_executable(p["executable"], p["sha256"]) for p in self._profiles.values())

    def call(self, role, prompt):
        if role not in ROLES:
            raise ValueError("unknown role")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("invalid prompt")
        if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise ValueError("prompt too large")
        if self._builtin:
            from .order_broker import call as broker_call

            return broker_call(prompt)
        profile = self._profiles[role]
        if not _verify_executable(profile["executable"], profile["sha256"]):
            raise RuntimeError("adapter failed verification")
        return _invoke(profile, role, prompt)


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _read_all(proc, timeout):
    """Read bounded stdout; raise on timeout, excess output, nonzero exit."""
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    chunks, total = [], 0
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError("adapter timeout")
            chunk = os.read(proc.stdout.fileno(), 1 << 16)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_STDOUT_BYTES:
                raise ValueError("adapter output too large")
            chunks.append(chunk)
    finally:
        selector.close()
    try:
        code = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise TimeoutError("adapter timeout") from None
    if code != 0:
        raise RuntimeError("adapter exited with error")
    return b"".join(chunks)


def _parse_response(raw, profile, role, prompt_sha):
    try:
        data = _load_json(raw)
    except (UnicodeDecodeError, ValueError):
        _malformed()
    if not isinstance(data, dict) or set(data) != RESPONSE_KEYS:
        _malformed()
    if data["protocol"] != PROTOCOL_RELAY or data["role"] != role:
        _malformed()
    if data["model"] != profile["model"] or data["prompt_sha256"] != prompt_sha:
        _malformed()
    if not isinstance(data["text"], str) or not data["text"].strip():
        _malformed()
    if data["tools"] is not False:
        _malformed()
    if not _is_int(data["steps"]) or data["steps"] != 1:
        _malformed()
    cost = data["cost_usd"]
    if (
        isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost != 0
    ):
        _malformed()
    if (
        not isinstance(data["version"], str)
        or len(data["version"]) > 48
        or not _SEMVER_RE.fullmatch(data["version"])
    ):
        _malformed()
    usage = data["usage"]
    if not isinstance(usage, dict) or set(usage) != USAGE_KEYS:
        _malformed()
    if any(not _is_int(v) or v < 0 for v in usage.values()):
        _malformed()
    if usage["total_tokens"] <= 0:
        _malformed()
    return data


def _invoke(profile, role, prompt):
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    request = {
        "protocol": PROTOCOL_RELAY,
        "role": role,
        "model": profile["model"],
        "prompt": prompt,
        "prompt_sha256": prompt_sha,
        "tools": False,
        "max_cost_usd": 0,
    }
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as td:
        env = {"PATH": os.defpath, "LANG": "en_US.UTF-8", "HOME": td, "TMPDIR": td}
        stdin_path = os.path.join(td, "request.jsonl")
        with open(stdin_path, "wb") as handle:
            handle.write(payload)
        with open(stdin_path, "rb") as stdin:
            try:
                proc = subprocess.Popen(
                    [profile["executable"]],
                    stdin=stdin,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=td,
                    env=env,
                    start_new_session=True,
                )
            except OSError:
                raise RuntimeError("Agent CLI failed to start") from None
            try:
                raw = _read_all(proc, TIMEOUT)
            except BaseException:
                _kill_group(proc)
                raise
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
    data = _parse_response(raw, profile, role, prompt_sha)
    text = data["text"]
    meta = {
        "model": data["model"],
        "version": data["version"],
        "steps": data["steps"],
        "usage": dict(data["usage"]),
        "cost_usd": data["cost_usd"],
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "prompt_sha256": prompt_sha,
        "response_sha256": hashlib.sha256(text.strip().encode("utf-8")).hexdigest(),
        "agent_id": profile["id"],
        "role": role,
        "fingerprint": profile["fingerprint"],
    }
    if not validate_meta(meta, profile["public"], role):
        raise RuntimeError("adapter returned invalid metadata")
    return text, meta


def validate_meta(meta, profile, role):
    """Strict metadata/profile validation; never raises."""
    try:
        if role not in ROLES or not isinstance(meta, dict):
            return False
        is_builtin = profile is None or profile == builtin().public()[role]
        if is_builtin:
            if set(meta) != LEGACY_META_KEYS or meta.get("model") != BUILTIN_MODEL:
                return False
        else:
            if not isinstance(profile, dict) or set(profile) != PROFILE_KEYS:
                return False
            if profile["protocol"] != PROTOCOL_RELAY:
                return False
            pid, pmodel, pfpring = profile["id"], profile["model"], profile["fingerprint"]
            if (
                not isinstance(pid, str)
                or len(pid) > 64
                or not _ID_RE.fullmatch(pid)
                or pid in RESERVED_IDS
            ):
                return False
            if not isinstance(pmodel, str) or not _MODEL_RE.fullmatch(pmodel):
                return False
            if not isinstance(pfpring, str) or not _HEX64_RE.fullmatch(pfpring):
                return False
            if set(meta) != CUSTOM_META_KEYS:
                return False
            if (
                meta["agent_id"] != pid
                or meta["role"] != role
                or meta["fingerprint"] != pfpring
                or meta["model"] != pmodel
            ):
                return False
        if not isinstance(meta["model"], str) or not _MODEL_RE.fullmatch(meta["model"]):
            return False
        if (
            not isinstance(meta["version"], str)
            or len(meta["version"]) > 48
            or not _SEMVER_RE.fullmatch(meta["version"])
        ):
            return False
        if not _is_int(meta["steps"]) or meta["steps"] != 1:
            return False
        cost = meta["cost_usd"]
        if (
            isinstance(cost, bool)
            or not isinstance(cost, (int, float))
            or not math.isfinite(cost)
            or cost != 0
        ):
            return False
        if not _is_int(meta["elapsed_ms"]) or meta["elapsed_ms"] < 0:
            return False
        for key in ("prompt_sha256", "response_sha256"):
            if not isinstance(meta[key], str) or not _HEX64_RE.fullmatch(meta[key]):
                return False
        usage = meta["usage"]
        if not isinstance(usage, dict) or set(usage) != USAGE_KEYS:
            return False
        if any(not _is_int(v) or v < 0 for v in usage.values()):
            return False
        return usage["total_tokens"] > 0
    except Exception:
        return False


def add_arguments(parser):
    """Install --agent-config FILE (alongside existing --confirm-vibe-pro)."""
    parser.add_argument(
        "--agent-config", metavar="FILE", default=None, help="path to a local adapter config JSON"
    )


def from_args(parser, args):
    """Resolve a Pair; exactly one of --confirm-vibe-pro/--agent-config."""
    use_builtin = bool(getattr(args, "confirm_vibe_pro", False))
    config_path = getattr(args, "agent_config", None)
    if use_builtin == (config_path is not None):
        parser.error("exactly one of --confirm-vibe-pro or --agent-config is required")
    if use_builtin:
        return builtin()
    try:
        return load(config_path)
    except (OSError, ValueError):
        parser.error("invalid agent config")


def _pair_of(gate):
    pair = getattr(gate, "agents", None)
    return pair if isinstance(pair, Pair) else None


def matches(gate, v):
    if gate is None:
        return False
    pair = _pair_of(gate)
    if pair is None:
        return "agents" not in v and getattr(gate, "agents", None) is None
    return bool(pair.check()) and pair.public() == v.get("agents")


def require(gate, v):
    if not matches(gate, v):
        raise ValueError("agent pin mismatch")


def pin(gate, v):
    pair = _pair_of(gate)
    if pair is None:
        return
    if not pair.check():
        raise ValueError("agent pair integrity check failed")
    v["agents"] = pair.public()


def _is_atlas_owner(service, actor):
    return actor.tenant == "atlas" and actor.role == "owner"


def profiles(service, actor):
    if not _is_atlas_owner(service, actor):
        return {}
    out = {}
    for blueprint, attr in (
        ("orders_live", "order_gate"),
        ("github_form", "form_gate"),
        ("github_app", "app_gate"),
    ):
        pair = _pair_of(getattr(service, attr, None))
        if pair is not None and pair.check():
            out[blueprint] = pair.public()
    return out


def meta_ok(meta, v, role):
    if not isinstance(meta, dict) or role not in ROLES:
        return False
    if "agents" not in v:
        return validate_meta(meta, None, role)
    agents = v["agents"]
    if not isinstance(agents, dict) or set(agents) != set(ROLES):
        return False
    if not all(isinstance(profile, dict) for profile in agents.values()):
        return False
    return validate_meta(meta, agents[role], role)


def invoke(call, v, role, prompt):
    if isinstance(call, Pair):
        if not call.check() or v.get("agents") != call.public():
            raise ValueError("pair verification failed")
        text, meta = call.call(role, prompt)
    elif "agents" not in v and callable(call):
        text, meta = call(prompt)
    else:
        raise ValueError("rejected call adapter")
    if not isinstance(text, str) or not meta_ok(meta, v, role):
        raise ValueError("invalid response or provenance")
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    response_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    if meta.get("prompt_sha256") != prompt_hash or meta.get("response_sha256") != response_hash:
        raise ValueError("integrity check failed")
    return text, meta


def runtime_pin():
    from pathlib import Path

    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


def available(gate, actor):
    if (
        gate is None
        or getattr(actor, "tenant", None) != "atlas"
        or getattr(actor, "role", None) != "owner"
    ):
        return False
    pair = _pair_of(gate)
    if pair is None:
        # Unprofiled test doubles: no .agents attribute, or .agents is None.
        return not hasattr(gate, "agents") or gate.agents is None
    if not isinstance(pair, Pair):
        return False
    try:
        return bool(pair.check())
    except Exception:
        return False
