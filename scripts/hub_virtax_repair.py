"""Run O01 in the reserved, two-worker Northwind lab. Never stop an operator's source."""

import re
import time
from pathlib import Path

from scripts.hub_virtax import console
from scripts.hub_virtax_diagnosis import Diagnosis
from scripts.hub_virtax_diagnosis import run as diagnose
from scripts.hub_virtax_handoff import handoff
from scripts.hub_virtax_refund import Instrumented
from scripts.hub_virtax_refund_image import prepare
from scripts.hub_virtax_resume import stopped
from scripts.hub_virtax_workspace import _check_vm
from server.hub.identity import digest
from server.hub_virtax import devices, require


class Incident(Diagnosis):
    def finish(self):
        nested = self.state.get("development")
        if nested and not nested.get("closed"):
            Workspace(self).finish()
        super().finish()


class Workspace(Instrumented):
    """Different ownership, empty business stores and no incident disk inputs."""

    seed_action = "case-seed"
    read_action = "case-read"

    def __init__(self, parent):
        state = parent.state["development"]
        require(
            state["batch"] == parent.state["batch"] + "-workspace"
            and state["subjects"] == parent.state["subjects"]
            and state["trial"] == parent.state["trial"]
            and state["project"] == parent.state["project"]
            and state["repair_trial"] is True,
            "Foreign workspace",
        )
        self.parent = parent
        self.cleaning = False
        super().__init__(parent.t, state, None)

    def finish(self):
        self.cleaning = True
        try:
            super().finish()
        finally:
            self.cleaning = False

    def save(self, event):
        self.parent.save("development/" + event)

    def observers(self):
        # The dedicated synthetic writer has yielded its slot. The investigation
        # stays live for evidence checks but is never an eligible workspace VM.
        p = self.parent
        receipt = p.state["diagnosis_receipt"]
        mid = receipt["external_id"]
        writer = p.owned_vm(p.state["retired_writer"])
        require(
            stopped(writer)
            and writer.wanted == "stopped"
            and writer.labels == p.labels("source")
            and writer.on in (None, self.state["base_node"])
            and self.state["base_node"] == p.state["base_node"]
            and {mid, writer.id} <= set(self.state["inventory"]["machine"]),
            "Synthetic source has not released its slot",
        )
        if self.cleaning:
            observer = p.owned_vm(mid)
            if stopped(observer) and observer.wanted == "stopped":
                require(
                    observer.labels["hub-role"] == "machine"
                    and observer.labels["hub-op"] == receipt["operation_id"],
                    "Investigation ownership changed",
                )
                return set()
        clone = _check_vm(p, mid, receipt["operation_id"], "machine", p.trial)
        require(clone.on == receipt["node_id"] != writer.on, "Investigation moved")
        return {mid}

    def guest(self, mid, action, arg):
        require(action == "read", "Only empty workspace observations are allowed")
        return super().guest(mid, action, arg)

    def _verify(self, mid, action):
        self.t.verify()
        require(time.time() < self.t.layout["deadline"] and not self.c.port.list(), "Reservation lost")
        vm = self.owned_vm(mid)
        oid = vm.labels["hub-op"]
        role, _, _ = self._archive_scope(mid, action)
        _check_vm(self, mid, oid, vm.labels["hub-role"], self.trial)
        disks, _ = devices(vm.shape)
        require(set(disks.values()).isdisjoint(self.state["inventory"]["disk"]), "Incident disk")
        return role, oid

    def issue(self, mid, action, variant):
        role, oid = self._verify(mid, action)
        expected = {"reproduction": "original", "task": "fixed", "qa": "fixed", "preview": "fixed"}
        log = self.state.setdefault("commands", [])
        previous = [row for row in log if row["vm"] == mid]
        plan = ["build"] if role == "task" else ["build", "exercise"]
        require(
            role in expected
            and variant == expected[role]
            and all("receipt" in row and row["variant"] == variant for row in previous)
            and [row["action"] for row in previous] + [action] == plan[: len(previous) + 1],
            "Unapproved or repeated guest operation",
        )
        command = dict(role=role, vm=mid, operation=oid, action=action, variant=variant)
        log.append(command)
        self.save("before-" + action)
        print(role, action, variant, flush=True)
        result = console(self.c, mid, "case-" + action, variant)
        require(isinstance(result, dict), "No guest receipt")
        command["receipt"] = digest(result)
        self.save("after-" + action)
        return result

    def stop_guest(self, mid, oid):
        role, owner = self._verify(mid, "stop")
        require(role in ("reproduction", "qa") and oid == owner, "Foreign QA guest")
        self.save("before-qa-stop")
        self.c.machine.stop(mid, force=True, wait=True)
        vm = self.owned_vm(mid)
        require(stopped(vm) and vm.wanted == "stopped", "Stop not confirmed")
        self.record(
            role + "-stopped",
            dict(
                machine_id=mid,
                project_id=self.state["project"],
                operation_id=oid,
                inventory=self.inventory(),
            ),
        )


def proposal(stream):
    # Only a single allowlisted fixture edit, no code execution or unbounded file input.
    line = stream.read(64)
    require(re.fullmatch(rb"\(order, 1\),\n?", line), "Expected the approved fixture tuple")
    return line


def run(h, lab, root, line):
    receipt = diagnose(h, lab)
    (capture,) = [e for e in lab.state["events"] if e["event"] == "capture-dispatch"]
    writer = lab.source.id
    lab.t.verify()
    require(
        not lab.c.port.list()
        and lab.state["diagnosis_trial"]
        and writer == capture["machine_id"]
        and writer != receipt["external_id"]
        and lab.owned_vm(writer).labels == lab.labels("source")
        and lab.source.on == lab.state["base_node"]
        and time.time() + 600 < lab.t.layout["deadline"],
        "Wrong synthetic source or short reservation",
    )
    # This is a fixture teardown, not a production recovery instruction.
    lab.save("before-stop-fixture")
    lab.c.machine.stop(writer, force=True, wait=True)
    vm = lab.owned_vm(writer)
    require(stopped(vm) and vm.wanted == "stopped", "Fixture still running")
    lab.state["retired_writer"] = writer
    lab.state["development"] = dict(
        batch=lab.state["batch"] + "-workspace",
        subjects=lab.state["subjects"],
        project=h.pid,
        trial=lab.t.trial,
        archive_trial=True,
        repair_trial=True,
        inventory=lab.inventory(),
        base_node=lab.state["base_node"],
        events=[],
        resources=[],
    )
    lab.save("stopped-fixture")
    clean = Workspace(lab)
    clean.check()
    clean.overlay = prepare(repair=True)
    return handoff(
        h,
        clean,
        incident_id=capture["incident_id"],
        diagnosis=receipt,
        root=root.resolve(),
        fixture=Path("fixture"),
        proposal=line,
    )
