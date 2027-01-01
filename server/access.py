"""Opt-in synthetic accounts. No credentials enter run state or guest inputs."""

import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass

from fastapi import HTTPException

AGENT_COMMANDS = {"checkpoint", "fork", "restore", "inspect", "hibernate", "wake", "mutate"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


@dataclass(frozen=True)
class Access:
    tenant: str | None
    role: str
    fleet: bool = False

    @property
    def tasks(self):
        if self.tenant is None:
            return ["duration"]
        return (
            ["fee"]
            if self.role == "agent"
            else ["duration", "fee"] + (["invoice"] if self.fleet else [])
        )

    def require_start(self, task):
        if self.role in ("read", "viewer") or task not in self.tasks:
            raise HTTPException(403, "Task creation forbidden")

    def require_command(self, command):
        if (
            self.role in ("read", "viewer")
            or (self.tenant is None and command.expression is not None)
            or (self.role == "agent" and command.kind not in AGENT_COMMANDS)
        ):
            raise HTTPException(403, "Operation forbidden")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate account or field")
    return obj


def _accounts(path, *, cloud=False):
    # Validate the opened file, so an atomic rotation can only switch whole files.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
        ):
            raise ValueError("Invalid file permissions")
        raw = os.read(fd, 65537)
    finally:
        os.close(fd)
    if len(raw) > 65536:
        raise ValueError("Oversized file")
    accounts = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(accounts, dict):
        raise ValueError("Expected account mapping")
    principals = {}
    for name, account in accounts.items():
        if (
            not IDENTIFIER.fullmatch(name)
            or not isinstance(account, dict)
            or set(account) != {"tenant", "role", "token_sha256"}
            or not IDENTIFIER.fullmatch(account["tenant"])
            or account["role"]
            not in ({"owner", "operator", "viewer"} if cloud else {"read", "agent", "operator"})
            or not re.fullmatch("[a-f0-9]{64}", account["token_sha256"])
            or account["token_sha256"] in principals
        ):
            raise ValueError("Invalid or ambiguous account")
        principals[account["token_sha256"]] = Access(account["tenant"], account["role"])
    return principals


def authenticate(path, headers, *, cloud=False):
    if path is None and not headers:
        return Access(None, "operator")
    if path is not None:
        try:
            accounts = _accounts(path, cloud=cloud)
        except (OSError, ValueError, TypeError, RecursionError):
            raise HTTPException(503, "Operator configuration unavailable") from None
        if len(headers) == 1:
            scheme, _, token = headers[0].partition(" ")
            if scheme.lower() == "bearer" and re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
                digest = hashlib.sha256(token.encode("ascii")).hexdigest()
                for expected, principal in accounts.items():
                    if hmac.compare_digest(digest, expected):
                        return principal
    raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
