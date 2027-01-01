"""Local operator-owned model, one UTF-8 JSON object in and one out per proposal.

stdin: {plan, instructions, files: {path: text|null}, feedback?}
stdout: {changes: {path: text|null}}. Null means absent on input and delete on output.
The process is trusted. Enforce OS filesystem and network isolation at deployment.
"""

import json
import math
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress

from . import workspace

LIMIT = 1 << 20
CHECKS = {"original_reproduced", "postgres", "redis", "worker", "page", "migration", "tests"}

# Set limits in a fresh interpreter. A preexec_fn would be unsafe in threaded workers.
_EXEC = """
import os, resource, sys
for name, limit in [('CORE',0), ('NOFILE',64), ('FSIZE',1048576), ('CPU',int(sys.argv[1]))]:
    resource.setrlimit(getattr(resource,'RLIMIT_'+name), (limit,limit))
os.execv(sys.argv[2], sys.argv[2:])
"""


class ModelError(ValueError):
    """Never include model output, operator arguments or user data in errors."""


def _check(ok):
    if not ok:
        raise ModelError("Invalid model configuration or message")


def _unique(items):
    data = dict(items)
    _check(len(data) == len(items))
    return data


def _invoke(command, message, timeout):
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryFile() as source:
        source.write(message)
        source.seek(0)
        until = time.monotonic() + timeout
        argv = (sys.executable, "-I", "-S", "-B", "-c", _EXEC, str(math.ceil(timeout)), *command)
        with subprocess.Popen(
            argv,
            cwd=root,
            env={"HOME": root, "TMPDIR": root, "PATH": "/usr/bin:/bin"},
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        ) as child:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = until - time.monotonic()
                        _check(remaining > 0 and selector.select(remaining))
                        chunk = os.read(child.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        output.extend(chunk)
                        _check(len(output) <= LIMIT)
                _check(child.wait(timeout=until - time.monotonic()) == 0)
                return json.loads(output.decode("utf-8"), object_pairs_hook=_unique)
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)


class Model:
    def __init__(self, command: tuple[str, ...], *, allowed_paths, in_scope, timeout=60):
        _check(
            isinstance(command, tuple)
            and command
            and all(type(arg) is str for arg in command)
            and os.path.isabs(command[0])
            and os.path.isfile(command[0])
            and os.access(command[0], os.X_OK)
            and callable(in_scope)
            and type(timeout) in (int, float)
            and 0 < timeout <= 600
            and not isinstance(allowed_paths, (str, bytes))
        )
        paths = frozenset(allowed_paths)
        workspace.tree({path: b"" for path in paths})
        _check(paths and not any(workspace._is_workflow(path) for path in paths))
        self.command, self.paths, self.timeout = command, paths, timeout
        self._policy = in_scope

    def in_scope(self, text):
        try:
            return isinstance(text, str) and self._policy(text) is True
        except Exception:
            return False

    def propose(self, plan, before, instructions):
        return self._propose(plan, before, instructions, None)

    def propose_retry(self, plan, before, instructions, feedback):
        _check(
            isinstance(feedback, dict)
            and feedback.keys() == CHECKS | {"failed_tests"}
            and all(type(feedback[k]) is bool for k in CHECKS)
            and isinstance(feedback["failed_tests"], list)
            and all(isinstance(k, str) for k in feedback["failed_tests"])
            and sorted(feedback["failed_tests"]) == sorted(k for k in CHECKS if not feedback[k])
        )
        return self._propose(plan, before, instructions, feedback)

    def _propose(self, plan, before, instructions, feedback):
        try:
            _check(
                isinstance(plan, str)
                and plan.strip()
                and isinstance(instructions, list)
                and all(self.in_scope(text) for text in instructions)
            )
            files = {p: before[p].decode("utf-8") if p in before else None for p in sorted(self.paths)}
            request = dict(plan=plan, files=files, instructions=instructions)
            if feedback is not None:
                request["feedback"] = feedback
            message = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
            _check(len(message) <= LIMIT)
            result = _invoke(self.command, message, self.timeout)
            _check(isinstance(result, dict) and result.keys() == {"changes"})
            changes = result["changes"]
            _check(isinstance(changes, dict) and changes and changes.keys() <= self.paths)
            _check(all(v is None or (isinstance(v, str) and "\0" not in v) for v in changes.values()))
            return {p: v.encode() if v is not None else None for p, v in changes.items()}
        except Exception:
            # Do not retain a decode error containing raw output or a subprocess's argv.
            pass
        raise ModelError("Model proposal unavailable or invalid")
