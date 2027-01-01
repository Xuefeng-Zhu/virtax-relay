"""Opt-in synthetic duplicate refunds on fresh development forks. No retained VM is booted."""

import hashlib
import re
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import virtax

from scripts.hub_orders import commit_fixture
from scripts.hub_refund_lab import CLEAN, _verify_runs, diff, fixture, qa_report, verify
from scripts.hub_virtax import console
from scripts.hub_virtax_archive import complete
from scripts.hub_virtax_boot import IMAGE
from scripts.hub_virtax_development import Development
from scripts.hub_virtax_refund_image import prepare
from scripts.hub_virtax_resume import stopped
from scripts.hub_virtax_workspace import _check_vm
from server.hub import agent, base
from server.hub.editors import Editors
from server.hub.git_source import LocalSource
from server.hub.identity import digest, grant
from server.hub.jobs import Runner, enqueue
from server.hub.lifecycle import fork
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub.workspace import tree_digest
from server.hub_build import source_for
from server.hub_virtax import devices, require

LOADER = Path(__file__).with_name("hub_virtax_refund_loader.py")


class Instrumented(Development):
    """Install fixed guest files on an owned copy before first boot."""

    def new_lan(self):
        (row,) = [r for r in self.state["resources"] if r["part"] == "system"]
        target = self.owned(row, self.c.disk.get(row["id"]))
        require(
            not target.frozen
            and target.size == 8 << 30
            and target.id != self.state["template"]["destination"],
            "Wrong EFI disk",
        )
        start = len(self.state["resources"])
        boot = self.new(
            "disk", "refund-loader", lambda labels: self.c.disk.from_image(IMAGE, labels=labels)
        )
        node = self.state["base_node"]
        vm = self.new(
            "machine",
            "refund-setup",
            lambda labels: self.c.machine.create(
                virtax.FromOci(disk=boot.id),
                on=node,
                memory=512 << 20,
                command=["/usr/local/bin/python"],
                args=["-c", "import time; time.sleep(300)"],
                when_it_ends="stop",
                devices=[virtax.BlockDevice(disk=target.id, name="refund-system")],
                labels=labels,
            ),
        )
        self.check()
        attached = self.owned(self.state["resources"][-1], self.c.machine.get(vm.id))
        require(
            attached.on == node
            and attached.shape.kind == "oci"
            and len(attached.shape.devices) == 2
            and all(
                isinstance(d, virtax.BlockDevice) and d.mount_at is None for d in attached.shape.devices
            )
            and {d.name: d.disk for d in attached.shape.devices}
            == {"boot": boot.id, "refund-system": target.id},
            "Loader must contain only its own boot disk and the detached EFI copy",
        )
        sha = hashlib.sha256(self.overlay).hexdigest()
        purpose = "diagnosis" if self.state.get("diagnosis_trial") else "refund"
        if self.state.get("repair_trial"):
            purpose = "repair"
        self.state[purpose + "_overlay"] = sha
        self.save("before-" + purpose + "-install")
        code = None
        result = bytearray()
        with self.c.inside.exec(
            vm.id,
            ["/usr/local/bin/python", "-I", "-c", LOADER.read_text(), sha],
            timeout=timedelta(seconds=90),
        ) as conn:
            conn.send(virtax.Chunk(bytes=self.overlay))
            conn.end()
            for msg in conn:
                if isinstance(msg, virtax.Output):
                    result.extend(msg.bytes)
                    require(len(result) < 4096, "Unexpected loader output")
                if isinstance(msg, virtax.Exited):
                    code = msg.code
        require(code == 0 and result.decode().strip() == sha, "Unverified guest overlay")
        self.save(purpose + "-installed")
        self.release(start)
        return super().new_lan()


class Refund(Instrumented):
    def setup(self, root):
        self.root = root.resolve()
        self.repo = self.root / "source"
        self.repo.mkdir(mode=0o700)
        for name, data in fixture("original").items():
            (self.repo / name).write_bytes(data)
        self.commit_sha = commit_fixture(self.repo, "refund")
        self.overlay = prepare()

    def issue(self, mid, action, arg=""):
        """Fence action, identity and turn in addition to normal SDK placement and guest guards."""
        self.t.verify()
        require(
            time.time() < self.t.layout["deadline"] and not self.c.port.list(), "Expired or exposed lab"
        )
        vm = self.owned_vm(mid)
        role, _, _ = self._archive_scope(mid, action)
        oid = vm.labels["hub-op"]
        _check_vm(self, mid, oid, vm.labels["hub-role"], self.trial)
        log = self.state.setdefault("refund_actions", [])
        previous = [(e["action"], e["arg"]) for e in log if e["vm"] == mid and e["action"] != "state"]
        if action != "state":
            verify_next(role, previous, action, arg, len(self.state.get("refund_results", [])))
        else:
            require(not arg and role in ("base", "task", "qa"), "Unexpected read")
        event = dict(vm=mid, role=role, operation=oid, action=action, arg=arg)
        log.append(event)
        self.save("before-refund-" + action)
        print("refund", role, action, arg, flush=True)
        result = console(self.c, mid, "refund-" + action, arg)
        require(isinstance(result, dict), "No guest receipt")
        event["receipt"] = digest(result)
        self.save("after-refund-" + action)
        return result

    def build(self, mid, variant, files):
        require(files == fixture(variant), "Unapproved refund code")
        result = self.issue(mid, "build", variant)
        require(
            re.fullmatch("sha256:[a-f0-9]{64}", result["image"])
            and result["tree"] == tree_digest(files),
            "Guest built different files",
        )
        return result["image"]

    def seed_refund(self, source):
        require(self.issue(source, "seed") == CLEAN, "Initial refund data not clean")
        self.original_image = self.build(source, "original", fixture("original"))
        (lan,) = devices(self.source.shape)[1].values()
        self.base_network = lan.network


def verify_next(role, previous, action, arg, turn):
    require(type(turn) is int and 0 <= turn <= 2, "Unexpected refund turn")
    variant = ("original", "candidate1", "candidate2")[turn]
    plan = {
        "base": [("seed", ""), ("build", "original")],
        "task": [("build", "candidate1"), ("build", "candidate2")],
        "qa": [("build", variant), ("install", variant), ("exercise", "")],
    }.get(role, [])
    require(
        previous + [(action, arg)] == plan[: len(previous) + 1]
        and (role != "base" or turn == 0)
        and (role != "task" or turn == len(previous) + 1),
        "Unexpected refund action",
    )


def exercise(h, lab, record, summary, challenge, initial):
    original = fixture("original")
    tid, task, before = summary["task_id"], summary["machine_id"], summary["before_point"]
    path = h.path + "/tasks/" + tid
    source = source_for("api", h.pid, 1, 1)
    authorization = dict(
        project_id=h.pid,
        source=source,
        installation_id=1,
        generation=1,
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
        active=True,
        write_repo_id=source["repo_id"],
    )
    mirror = LocalSource(
        {(h.pid, source["repo_id"], source["repo"]): lab.repo}, base.revision_reader(h.database)
    )
    checkouts = lab.root / "checkouts"
    checkouts.mkdir(mode=0o700)

    def clean():
        require(
            lab.guest(lab.source.id, "read", challenge) == initial
            and lab.guest(task, "read", challenge) == dict(initial, value="a"),
            "Workspace mutation",
        )
        require(lab.issue(lab.source.id, "state") == CLEAN, "Base refund contamination")
        result = lab.issue(task, "state")
        require(result == CLEAN, "Task refund contamination")
        return result

    evidence = dict(
        dev_before=clean(),
        dev_network=lab.base_network,
        dev_image=lab.original_image,
        points=dict(fork=before, qa=[]),
        diffs={},
        base_sha=lab.commit_sha,
        digests={"reproduction": dict(tree=tree_digest(original), build_image=lab.original_image)},
    )
    results = lab.state["refund_results"] = []
    built = []

    class Model:
        def in_scope(self, text):
            return "refund" in str(text).lower()

        def propose(self, plan, files, instructions):
            require(not built and files == original and "refund" in plan, "Wrong initial checkout")
            return edits(files, 1)

        def propose_retry(self, plan, files, instructions, feedback):
            require(
                len(built) == 1
                and files == fixture("candidate1")
                and feedback["failed_tests"] == ["postgres", "redis", "worker", "tests"],
                "Unverified retry",
            )
            evidence["failed_checks"] = feedback["failed_tests"]
            return edits(files, 2)

    def edits(files, attempt):
        return {k: v for k, v in fixture(f"candidate{attempt}").items() if files.get(k) != v}

    def build(op, files):
        require(
            op["intent"]["task_id"] == tid
            and op["intent"]["before_point"] == before
            and len(results) == len(built) + 1,
            "Build not authorized for this attempt",
        )
        name = f"candidate{len(built) + 1}"
        image = lab.build(task, name, files)
        built.append((dict(files), image))
        evidence["diffs"][name] = diff(original, files)
        evidence["digests"][name] = dict(tree=tree_digest(files), build_image=image)
        return dict(
            tree_sha256=tree_digest(files),
            image=image,
            tests=["test_refund.py"],
            services=["api", "worker"],
            migrations=["migration.sql"],
        )

    def workload(op, mid, guard):
        guard()
        n = len(results)
        oid = op["id"]
        info = op["intent"]
        require(
            op["kind"] == "qa"
            and info["point_id"] == before
            and info["task_id"] == tid
            and n == len(built)
            and n < 3
            and mid not in {task, lab.source.id, *(r["machine_id"] for r in results)},
            "Wrong QA destination",
        )
        vm = _check_vm(lab, mid, oid, "machine", lab.trial)
        require(vm.on == lab.source.on and vm.on != lab.owned_vm(task).on, "Wrong QA host")
        record("qa-bound", oid, machine_id=mid)
        require(
            lab.guest(mid, "read", challenge) == initial, "QA did not resume the original checkpoint"
        )
        (nic,) = devices(vm.shape)[1].values()
        variant = f"candidate{n}" if n else "original"
        name = variant if n else "reproduction"
        files, image = built[-1] if n else (original, lab.original_image)
        start = lab.issue(mid, "state")
        require(start == CLEAN, "Refunded before QA")
        guard()
        require(lab.build(mid, variant, files) == image, "Rebuilt image differs from the Task")
        guard()
        installed = lab.issue(mid, "install", variant)
        require(
            installed == dict(tree=tree_digest(files), image=image, migration=True),
            "Missing migration or wrong build",
        )
        require(lab.issue(mid, "state") == CLEAN, "Migration changed a business row")
        guard()
        observed = lab.issue(mid, "exercise")
        evidence[name] = dict(
            observed, initial=start, network=nic.network, image=image, migration=installed["migration"]
        )
        clean()
        if n:
            evidence["points"]["qa"].append(before)
            report = qa_report(evidence, n, info)
        else:
            _verify_runs(evidence, 0)
            report = dict(
                original_reproduced=True,
                digest=info["digest"],
                source_point=before,
                observed=digest(evidence[name]),
            )
        results.append(
            dict(
                machine_id=mid,
                operation_id=oid,
                environment_id=op["environment_id"],
                worker=vm.on,
                report=report,
                variant=variant,
            )
        )
        lab.state["refund_evidence"] = evidence
        lab.save("observed-" + variant)
        return dict(report=report)

    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    drivers = platform.workspace_drivers(SimpleNamespace(run=workload), None, None)
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid, "owner")
        eid = fork(db, h.pid, "qa", "Original refund reproduction", before)
        replay = enqueue(
            db,
            access,
            "reproduce-" + tid,
            "qa",
            eid,
            dict(
                phase="reproduce",
                task_id=tid,
                point_id=before,
                digest=digest(evidence["digests"]["reproduction"]),
            ),
            sid=h.sid,
        )

    def reproduced(db, op, receipt):
        require(
            op["id"] == replay
            and receipt["point_id"] == before
            and len(results) == 1
            and receipt["external_id"] == results[0]["machine_id"]
            and receipt["report"] == results[0]["report"]
            and receipt["isolated"] is True
            and receipt["production_access"] is False
            and receipt["ready"] is True,
            "Unverified reproduction",
        )
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
            VALUES ('vm',%s,%s,%s,%s)""",
            (receipt["external_id"], h.pid, eid, op["generation"]),
        )
        db.execute("UPDATE hub_environment SET status='ready' WHERE id=%s", (eid,))

    def run_qa(oid):
        record("qa-dispatch", oid, source_id=task, worker=lab.source.on)
        driver = drivers["qa"]
        if oid == replay:
            driver = SimpleNamespace(apply=driver.apply, project=reproduced)
        w = Worker(h.database, "refund-qa", {"qa": driver})
        w.runner = Runner(h.database, seconds=300)
        receipt = complete(w, oid)
        mid = receipt["external_id"]
        require(
            receipt["point_id"] == before
            and mid == results[-1]["machine_id"]
            and receipt["report"] == results[-1]["report"],
            "Lost QA binding",
        )
        vm = lab.owned_vm(mid)
        require(
            vm.labels["hub-op"] == oid and lab._archive_scope(mid, "stop")[0] == "qa", "Not this QA VM"
        )
        _check_vm(lab, mid, oid, "machine", lab.trial)
        lab.t.verify()
        lab.save("before-qa-stop")
        lab.client.machine.stop(mid, force=True, wait=True)
        settled = lab.owned_vm(mid)
        require(stopped(settled) and settled.wanted == "stopped", "QA did not stop")
        record("refund-stopped", oid, machine_id=mid)
        print(
            "verified",
            results[-1]["variant"],
            "effects",
            list(
                evidence[k]["effects"]
                for k in ("reproduction", "candidate1", "candidate2")
                if k in evidence
            ),
            flush=True,
        )

    run_qa(replay)
    row = h.get(path)
    require(row["status"] == "plan_review" and not row["candidates"], "Reproduction changed Task")
    h.post(path + "/actions", {"action": "approve_plan", "version": row["version"]}, h.dev)
    for n in (1, 2):
        editor = Editors(
            h.database,
            checkouts,
            source_reader=mirror,
            model_reader=lambda _: Model(),
            build=build,
            grant_reader=lambda _: authorization,
        )
        w = Worker(h.database, "refund-agent", {"agent": editor})
        w.runner = Runner(h.database, seconds=300)
        agent_receipt = complete(w, h.get(path)["run_id"])
        manifest = agent_receipt["manifest"]
        files, image = built[-1]
        require(
            manifest["image"] == image
            and manifest["tree_sha256"] == tree_digest(files)
            and manifest["diff"] == agent.plan_diff(original, files)
            and manifest["base_sha"] == lab.commit_sha,
            "Manifest drift",
        )
        pending = h.get(path)
        require(
            pending["status"] == "testing" and pending["candidates"][0]["digest"] == digest(manifest),
            "Candidate not pinned",
        )
        run_qa(pending["run_id"])
        row = h.get(path)
        require(
            row["status"] == ("running" if n == 1 else "passed")
            and row["candidates"][0]["qa"]["state"] == ("failed" if n == 1 else "passed"),
            "Unexpected QA verdict",
        )
    evidence["statuses"] = [c["status"] for c in row["candidates"]]
    evidence["dev_after"] = clean()
    require(len({r["environment_id"] for r in results}) == 3, "QA environment reused")
    verify(evidence)
    lab.save("refund-verified")
    print("Refund QA verified", flush=True)
    return evidence
