"""Exercise the fee task with a synthetic operator and a restricted agent."""

import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn

from scripts import sybil
from scripts.evidence import Experiment, now
from server import workload
from server.app import application
from server.local import ROOT, postgres

SPEC = """Edit fee.py. For integer minutes from 0 through 1440, parking is free for the first
15 minutes. Charge 125 cents per started 30-minute block after that. Return integer cents."""
FORMAT = """Return only JSON {"expression":"..."} with one Python return expression up to 160 ASCII
characters. Use only minutes, decimal integers, parentheses, + - * // %, two-argument min/max,
or a ternary with a single comparison. No imports, files, tools, comments or markup."""


def prompt(source, failures, step):
    change = (
        "Implement this first requirement without any daily cap."
        if step == 0
        else "The second requirement caps the total at 1000 cents. Fix the failing cases."
    )
    return "\n".join([SPEC, change, FORMAT, source, json.dumps(failures)])


def digest(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def controller(folder, port):
    tokens = {role: secrets.token_hex(32) for role in ("agent", "operator")}
    path = folder / "accounts.json"
    path.touch(mode=0o600)
    path.write_text(
        json.dumps(
            {
                role: dict(tenant="parking-lab", role=role, token_sha256=digest(token.encode()))
                for role, token in tokens.items()
            }
        )
    )
    os.environ["RELAY_OPERATORS_FILE"] = str(path)
    with postgres(folder / "db") as url, socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        server = uvicorn.Server(uvicorn.Config(application(url), log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    yield listener.getsockname()[1], tokens
                    return
                if not thread.is_alive():
                    break
                time.sleep(0.05)
            raise RuntimeError("Controller failed to start")
        finally:
            server.should_exit = True
            thread.join(10)


@contextmanager
def repo(folder):
    # Same resident as the Virtax guest. Only the trusted interpreter runs Python.
    folder.mkdir(mode=0o700)
    script = folder / "workload.py"
    script.write_bytes(Path(workload.__file__).read_bytes())
    (folder / "README.md").write_text(SPEC + "\nDaily cap of 1000 cents.\n")
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", str(script), "serve", "--task", "fee"],
        cwd=folder,
        env={"LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
    )
    try:
        yield folder / ".relay"
    finally:
        process.terminate()
        process.wait(timeout=5)


class AgentTrial(Experiment):
    def run_task(self, folder, tokens, propose):
        self.token = tokens["agent"]
        self.check("Agent scope", self.request("/api/runs")["role"] == "agent")
        self.operate("start", task="fee")
        self.report.update(provider=self.provider, task="fee", proposals=[])
        baseline = self.observe("main")
        with repo(folder / "candidate") as root:
            for step, branch in enumerate(["main", "capped"]):
                current = self.branch(branch)["state"]
                file = root / "fee.py"
                resident = workload._request(root, "status")
                self.check(
                    "Repository matches branch",
                    digest(file.read_bytes()) == current["sha256"] == resident["sha256"],
                )
                failures = [t for t in resident["tests"] if not t["passed"]]
                if step == 0:
                    failures = [t for t in failures if t["input"].isdigit() and int(t["input"]) < 226]
                message = prompt(file.read_text(), failures, step)
                expression, evidence = propose(step, message)
                workload.validate_fee(expression)
                self.report["proposals"].append(
                    dict(
                        branch=branch,
                        expression=expression,
                        input_sha256=digest(message.encode()),
                        **evidence,
                    )
                )
                self.persist()
                self.operate("mutate", branch, expression=expression)
                state = self.observe(branch)
                local = workload._request(root, "fee:" + expression)
                self.check(
                    "Local resident and ledger match",
                    digest(file.read_bytes()) == state["sha256"] == local["sha256"]
                    and local["tests"] == self.branch(branch)["state"]["tests"],
                )
                print(f"{branch}: {state['passed']}/{state['total']} groups", flush=True)
                if step == 0:
                    partial = state
                    self.check(
                        "Uncapped patch needs revision", baseline["passed"] < partial["passed"] < 9
                    )
                    checkpoint = self.capture(branch, partial)
                    self.operate("hibernate", branch)
                    self.operate("fork", branch, checkpoint_id=checkpoint, name="capped")
                    self.check("Fork inherited first patch", self.observe("capped") == partial)
            self.check("All 1441 integer inputs verified", state["passed"] == state["total"] == 9)
            self.operate("wake", "main")
            self.check("Original resumed separately", self.observe("main") == partial)
            self.token = tokens["operator"]
            self.check("Operator scope", self.request("/api/runs")["role"] == "operator")
            self.operate("select", "capped")
            data = self.request("/api/runs/" + self.run["id"] + "/artifact", raw=True)
            self.check(
                "Verified download", data == file.read_bytes() and digest(data) == state["sha256"]
            )
            self.report["selected_sha256"] = digest(data)
            return data


def run(args):
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    if args.live_free:

        def propose(_, text):
            return sybil.ask(text)
    else:
        replay = json.loads((ROOT / "results/agent/trial.json").read_text())["proposals"]

        def propose(i, text):
            if replay[i]["input_sha256"] != digest(text.encode()):
                raise ValueError("Replay task changed")
            return replay[i]["expression"], {"replay": True}

    with tempfile.TemporaryDirectory(prefix="fee-", dir="/tmp") as tmp:
        folder = Path(tmp)
        with controller(folder, args.port) as (port, tokens):
            trial = AgentTrial(port, "emulator", args.output / "trial.json")
            trial.report["model_mode"] = "live-free" if args.live_free else "offline-replay"
            print(f"Compute: emulator | Model: {trial.report['model_mode']}", flush=True)
            data = trial.run_task(folder, tokens, propose)
            (args.output / "fee.py").write_bytes(data)
            (args.output / "ledger.json").write_text(json.dumps(trial.run, indent=2) + "\n")
            trial.report.update(passed=True, ended_at=now())
            trial.persist()
            print("Verified selected artifact", trial.report["selected_sha256"], flush=True)
            if args.serve:
                key = folder / "operator"
                key.touch(mode=0o600)
                key.write_text(tokens["operator"])
                print(
                    f"Open http://127.0.0.1:{port}/ and use the temporary token from {key}", flush=True
                )
                try:
                    threading.Event().wait()
                except KeyboardInterrupt:
                    pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live-free", action="store_true", help="Use the configured free-only Sybil route twice"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "output" / ("fee-" + secrets.token_hex(5)))
    parser.add_argument(
        "--serve", action="store_true", help="Keep the private review UI open until Ctrl+C"
    )
    parser.add_argument("--port", type=int, default=0)
    run(parser.parse_args())
