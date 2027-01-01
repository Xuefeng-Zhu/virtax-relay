"""Witness a single guest coding agent. The model broker stays on the operator's Mac."""

import argparse
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts import resident_guest as guest
from scripts import sybil
from server import workload


def source():
    # Only the fixed resident and the reviewed interpreter go into the OCI command.
    code = Path(guest.__file__).read_text()
    functions = Path(workload.__file__).read_text().split("\ndef same_state(")[0]
    line = "from server.workload import _fee_function, execute"
    if code.count(line) != 1:
        raise RuntimeError("Guest source changed")
    return code.replace(line, functions)


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Local:
    """A real child process, no VM operations. Disk-copy control has a fresh interpreter."""

    def __init__(self, program, trial, journal):
        self.program, self.trial, self.log = program, trial, journal
        self.temp = tempfile.TemporaryDirectory(prefix="relay-resident-")
        self.root = Path(self.temp.name)
        self.processes = {}

    def start(self, name):
        self.active = name
        self.log(dict(kind="fresh_launch_intent", role=name))
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-u", "-c", self.program, self.trial, name],
            cwd=self.root,
            env={"LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
        )
        self.processes[name] = proc
        self.log(dict(kind="local_child", machine_id=name, pid=proc.pid))
        return name

    def launch(self):
        return self.start("original")

    def restart(self):
        target = self.root / "cold"
        target.mkdir(mode=0o700)
        for file in ("README.md", "fee.py", "session.json"):
            shutil.copyfile(self.root / "original" / file, target / file)
        return self.start("cold")

    def select(self, machine):
        require(machine in self.processes, "Unknown local process")
        self.active = machine

    def read(self):
        process = self.processes[self.active]
        require(process.poll() is None, "Agent exited")
        try:
            state = json.loads((self.root / self.active / "status.json").read_bytes())
        except FileNotFoundError:
            return {}
        require(state["pid"] == process.pid, "Unexpected local process")
        return state

    def deliver(self, message):
        target = self.root / self.active / "input.json"
        require(not target.exists(), "Undelivered message")
        guest.store(target, json.dumps(message))

    def close(self):
        for process in self.processes.values():
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.temp.cleanup()
        self.log(
            dict(kind="cleanup", verified=True, issues=[], remaining=dict(machine=[], disk=[], point=[]))
        )


class Journal:
    def __init__(self, folder, native, live):
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.folder = folder
        self.start = time.monotonic_ns()
        self.record = dict(
            version=1,
            trial=secrets.token_hex(16),
            started=datetime.now(UTC).isoformat(),
            backend="virtax" if native else "local",
            live=live,
            guest_sha256=guest.digest(source().encode()),
            events=[],
        )
        self.flush()

    def flush(self):
        guest.store(self.folder / "trial.json", json.dumps(self.record, indent=2) + "\n")

    def __call__(self, event):
        rows = self.record["events"]
        rows.append(
            dict(event, index=len(rows) + 1, ms=round((time.monotonic_ns() - self.start) / 1e6, 3))
        )
        self.flush()


def fixture(stage):
    expr = "125*((minutes+14)//30)"
    return (expr if stage == "base" else f"min({expr},1000)"), {"model": "fixture"}


class Trial:
    def __init__(self, journal, engine):
        self.log, self.engine = journal, engine
        self.trial = journal.record["trial"]
        self.machine = None
        self.resident = None

    def action(self, name, point=None):
        result = getattr(self.engine, name)()
        if name in ("launch", "restore", "restart"):
            self.machine = result
        if name == "capture":
            point = result
        self.log(dict(kind="action", name=name, machine_id=self.machine, point_id=point))
        return result

    def wait(self, *phases, after=0, cold=False):
        until = time.monotonic() + 25
        while time.monotonic() < until:
            s = self.engine.read()
            if s and s["phase"] in phases and s["seq"] > after:
                require(s["trial"] == self.trial, "Wrong trial")
                if cold and self.resident == s["incarnation"]:
                    time.sleep(0.05)
                    continue
                if self.resident is None:
                    self.resident = s["incarnation"]
                require((self.resident == s["incarnation"]) != cold, "Wrong process incarnation")
                return s
            time.sleep(0.05)
        raise TimeoutError("Resident did not reach its next tool boundary")

    def sample(self, label, state):
        self.log(dict(kind="sample", label=label, machine_id=self.machine, status=state))
        print(label, state["phase"], state["seq"], "tests", state["passed"], flush=True)
        return state

    def send(self, state, kind, **fields):
        self.engine.deliver(
            dict(
                kind=kind, trial=self.trial, incarnation=state["incarnation"], seq=state["seq"], **fields
            )
        )

    def prove(self, label, state, boundary, cold=False):
        for key in ("session_sha256", "seq", "expression", "sha256", "trial"):
            require(state[key] == boundary[key], "Workspace or session changed")
        token = secrets.token_hex(16)
        self.log(dict(kind="challenge", label=label, machine_id=self.machine, challenge=token))
        self.send(state, "challenge", challenge=token)
        proof = self.wait("proved", after=state["seq"], cold=cold)
        require(proof["challenge"] == token, "Old proof")
        recovered = guest.digest(bytes.fromhex(proof["pipe_payload"]))
        require(recovered == state["pipe_digest"], "Pipe unreadable")
        require((recovered == boundary["pipe_digest"]) != cold, "Unexpected pipe continuity")
        return self.sample(label, proof)

    def solve(self, state, stage, goal):
        # Rebuild the exact synthetic prompt locally. Never forward guest-provided text.
        expression = "0" if stage == "base" else self.base
        for attempt in (1, 2):
            require(state["stage"] == stage and state["attempt"] == attempt, "Unexpected tool request")
            require(state["expression"] == expression, "Workspace diverged before proposal")
            question = guest.prompt(stage, expression)
            sha = guest.digest(question.encode())
            require(sha == state["prompt_sha256"], "Unexpected prompt")
            request = dict(
                request_id=secrets.token_hex(12), stage=stage, seq=state["seq"], prompt_sha256=sha
            )
            self.log(dict(kind="model_request", **request))
            expression, proof = sybil.ask(question) if self.log.record["live"] else fixture(stage)
            workload.validate_fee(expression)
            self.log(dict(kind="model_result", **request, expression=expression, proof=proof))
            self.send(state, "edit", expression=expression)
            state = self.wait("model", goal, after=state["seq"])
            require(state["expression"] == expression, "Patch did not reach disk")
            if state["phase"] == goal:
                require(not guest.failures(stage, expression), "Agent reported a false pass")
                return state
        raise RuntimeError("Agent did not solve the requested edit")

    def run(self):
        original = self.action("launch")
        initial = self.sample("initial", self.wait("model"))
        boundary = self.sample("boundary", self.solve(initial, "base", "boundary"))
        self.base = boundary["expression"]
        point = None
        if self.log.record["backend"] == "virtax":
            point = self.action("capture")
            self.action("hibernate")
            self.action("wake")
            wake = self.sample("wake", self.wait("boundary"))
            self.prove("wake_proof", wake, boundary)
            active = self.action("restore", point)
            restored = self.sample("restore", self.wait("boundary"))
            proof = self.prove("restore_proof", restored, boundary)
        else:
            active = original
            proof = self.prove("local_proof", boundary, boundary)

        self.action("restart", point)
        cold = self.sample("restart", self.wait("boundary", cold=True))
        self.prove("restart_proof", cold, boundary, cold=True)
        self.engine.select(active)
        self.machine = active
        self.send(proof, "add_cap")
        cap = self.sample("cap_request", self.wait("model", after=proof["seq"]))
        final = self.sample("complete", self.solve(cap, "cap", "complete"))
        trusted = workload.execute("fee:" + final["expression"])
        require(trusted["passed"] == trusted["total"] == 9, "Failed verification")
        for field in ("source", "diff", "tests", "sha256"):
            require(final[field] == trusted[field], "Independent verification failed")
        self.log.record["artifact"] = {
            k: trusted[k] for k in ("source", "diff", "sha256", "tests", "passed", "total")
        }
        self.log.flush()


def run(folder, live=False, ssh=None):
    journal = Journal(folder, ssh is not None, live)
    if ssh is not None:
        from scripts.resident_link import Link

        engine = Link(ssh, journal.record["trial"], journal)
    else:
        engine = Local(source(), journal.record["trial"], journal)
    try:
        Trial(journal, engine).run()
    finally:
        engine.close()
    from scripts.verify_resident import verify

    summary = verify(journal.record)
    artifact = journal.record["artifact"]
    guest.store(folder / "fee.py", artifact["source"])
    guest.store(folder / "fee.diff", artifact["diff"])
    print(json.dumps(summary, indent=2))
    return journal.record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live-free", action="store_true", help="Use only guarded Sybil DeepSeek")
    parser.add_argument("--native-ssh", help="Existing pinned SSH alias of a disposable one-server host")
    args = parser.parse_args()
    run(args.output, args.live_free, args.native_ssh)
