"""Exercise a guarded takeover and lost-receipt reconciliation on one private Docker engine."""

import subprocess
import tempfile
from pathlib import Path

from server.hub import lifecycle, monitor, operations
from server.hub.identity import grant
from server.hub.response import Recovery
from server.hub.worker import Worker
from server.hub_build import revision
from server.hub_recovery import CHANNELS, require, verify_takeover

from .hub_orders import run
from .hub_virtax_lab_api import controller


class Peer:
    """Bind exactly one disposable Hub environment to its isolated Docker trial."""

    def __init__(self, worker, proof):
        self.trial, self.name = worker.trial, worker.trial.name
        self.scope = (worker.hub.pid, worker.hub.eid)
        self.revision, self.image = worker.rid, worker.image
        self.proof, self.calls = proof, []

    def _call(self, action, **params):
        require(self.trial.name == self.name, "Trial changed")
        self.calls.append(action)
        try:
            result = self.trial.call("control", "hub", dict(action=action, trial=self.name, **params))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise OSError("Controller unavailable") from None
        require(result["trial"] == self.name, "Cross-trial response")
        return result["value"]

    def _check(self, op):
        require(
            (op.project_id, op.environment_id) == self.scope and op.generation == 1,
            "Wrong trial writer",
        )

    def current_host(self):
        if writer := self.writer():
            return writer[1]
        for name in CHANNELS:
            require(
                self.witness(name)
                == dict(channel=name, old_host="a", target="b", generation=1, blocked=True),
                "Unconfirmed predecessor",
            )
        return "a"

    def writer(self):
        result = self._call("writer")
        return None if result is None else tuple(result)

    def witness(self, channel):
        return self._call("witness", channel=channel)

    def capacity(self, target):
        return target == "b" and self._call("capacity")

    def healthy(self, rid):
        return rid == self.revision and self.image == image(self.trial, "b") and self._call("healthy")

    def halt(self, op):
        self._check(op)
        self._call("halt")

    def block(self, op, channel, target):
        self._check(op)
        require(target == "b" and channel in CHANNELS, "Unexpected fence")
        self._call("block", channel=channel)

    def evidence(self):
        return self.proof

    def activate(self, op, target, rid):
        self._check(op)
        require(target == "b" and self.healthy(rid), "Wrong successor")
        require(self._call("activate", proof=self.proof) is True, "Activation unconfirmed")

    def notify(self, reason):
        self._call("notify", reason=reason)


def image(trial, role):
    return run("docker", "inspect", "-f", "{{.Image}}", trial.ids[role])


class WorkerTrial:
    def __init__(self, trial, command):
        self.trial = trial
        private = trial.stack.enter_context(tempfile.TemporaryDirectory(dir=trial.output))
        h = self.hub = trial.stack.enter_context(controller(Path(private)))
        self.image = image(trial, "a")
        require(image(trial, "b") == self.image, "Different successor image")
        service = dict(
            image=self.image,
            command=[*command, "serve"],
            depends_on=[],
            migrations=[],
            config_refs={"LAB_SOURCE": "config://peer/" + trial.report["sources_sha256"]},
        )
        # The private lab supplies a synthetic previous approval. No release is requested.
        with h.database.connect() as db, db.transaction():
            lifecycle.enable(db, grant(db, h.owner, h.pid), "recovery", True, "local-only")
            self.rid = lifecycle.save_revision(db, h.pid, revision(dict(api=service)))
            db.execute(
                """UPDATE hub_environment SET status='ready',revision_id=%s,observed='{"host":"a"}'
                WHERE id=%s AND project_id=%s AND kind='production' AND generation=1""",
                (self.rid, h.eid, h.pid),
            )
            db.execute(
                """INSERT INTO hub_deployment
                (project_id,environment_id,service_id,id,name,revision_id,status,approval)
                VALUES (%s,%s,%s,%s,'Lab v42',%s,'deployed','{"review":"fixture"}')""",
                (h.pid, h.eid, h.sid, self.rid, self.rid),
            )
        trial.log(
            "hub",
            project=h.pid,
            environment=h.eid,
            revision=self.rid,
            approval="local synthetic peer",
            image=self.image,
        )

    def observe(self):
        h = self.hub
        with h.database.connect() as db, db.transaction():
            now = monitor._seconds(db)
            self.iid = operations.observe(
                db,
                h.pid,
                dict(
                    id=self.trial.name,
                    at=now,
                    kind="host_down",
                    project_id=h.pid,
                    environment_id=h.eid,
                    service_id=h.sid,
                    deployment_id=self.rid,
                ),
            )
            access = grant(db, h.owner, h.pid)
            self.oid = monitor.respond(db, access, self.iid, now=now)["recover"]
        self.trial.log("incident", incident=self.iid, operation=self.oid, signal="simulated host_down")

    def _driver(self, peer):
        def policy(op):
            require(op["id"] == self.oid and op["intent"]["incident_id"] == self.iid, "Wrong incident")
            return dict(action="takeover", target_host="b", revision_id=self.rid)

        def backend(scope):
            require(scope == peer.scope, "Wrong Hub environment")
            return peer

        return Recovery(self.hub.database, backend, policy)

    def _check_state(self, proof, *, complete):
        h = self.hub
        with h.database.connect() as db:
            state = db.execute(
                """SELECT e.generation, e.observed->>'host' AS host, e.revision_id,
                o.status, o.receipt, w.operation_id, i.recovery, s.state
                FROM hub_environment e
                JOIN hub_operation o ON o.environment_id=e.id AND o.id=%s
                LEFT JOIN hub_production_write w ON w.environment_id=e.id
                JOIN hub_incident i ON i.environment_id=e.id AND i.id=%s
                JOIN hub_external_state s ON s.project_id=e.project_id AND s.scope=%s
                WHERE e.project_id=%s AND e.id=%s""",
                (self.oid, self.iid, f"recovery/{h.eid}/{self.oid}", h.pid, h.eid),
            ).fetchone()
        report = state["state"]["operations"][self.oid]["result"]
        expected = verify_takeover(proof)
        require(
            all(report[key] == value for key, value in expected.items())
            and state["revision_id"] == self.rid
            and (state["generation"], state["host"], state["status"], state["operation_id"])
            == ((2, "b", "completed", None) if complete else (1, "a", "held", self.oid)),
            "Unexpected takeover ledger",
        )
        if complete:
            require(
                state["recovery"] == "succeeded"
                and state["receipt"] == state["state"]["response"]["receipt"],
                "Receipt not projected",
            )
        self.trial.log(
            "ledger",
            status=state["status"],
            host=state["host"],
            generation=state["generation"],
            reservation=state["operation_id"],
            validated_protection=True,
        )
        return state["receipt"]

    def recover(self, proof):
        h, trial = self.hub, self.trial
        peer = Peer(self, proof)
        driver = self._driver(peer)
        apply = driver.apply

        def lost_reply(op, guard):
            receipt = apply(op, guard)
            require(receipt["recovery"] == "succeeded", "Failed takeover")
            raise TimeoutError("Simulated lost Hub reply")

        driver.apply = lost_reply
        result = Worker(h.database, "first", {"recover": driver}).tick(self.oid)
        require(result["status"] == "held" and peer.writer() == (2, "b"), "Unconfirmed interruption")
        self._check_state(proof, complete=False)

        fresh = Peer(self, proof)
        replacement = Worker(h.database, "second", {"recover": self._driver(fresh)})
        network, control = trial.networks["backend"], trial.ids["control"]
        run("docker", "network", "disconnect", network, control)
        try:
            require(replacement.reconcile(h.pid, self.oid) is None, "Unverified receipt accepted")
            self._check_state(proof, complete=False)
        finally:
            run("docker", "network", "connect", "--alias", "control", network, control)
        trial.restart("control")
        receipt = replacement.reconcile(h.pid, self.oid)
        require(
            receipt
            and receipt["writer_generation"] == 2
            and receipt["host_id"] == "b"
            and receipt["revision_id"] == self.rid
            and self._check_state(proof, complete=True) == receipt
            and replacement.tick(self.oid) is None
            and peer.calls.count("activate") == 1
            and fresh.calls == ["writer", "writer", "writer"],
            "Repeated or incorrect recovery",
        )
        trial.log("reconciled", operation=self.oid, activations=1, replacement_reads=len(fresh.calls))
