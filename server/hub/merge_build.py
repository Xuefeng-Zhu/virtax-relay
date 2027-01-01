"""Turn a confirmed merge into an isolated build and an independent release review."""

import re
from copy import deepcopy
from types import SimpleNamespace

from ..hub_build import BuildError, authorize_source, revision, tree_digest
from ..hub_delivery import DeliveryError, delivery_intent
from . import development, jobs, lifecycle, operations, qa, sources
from .base_build import _directory, _proof
from .catalog import environment, record, service
from .github import verify_pr
from .identity import Problem, digest, grant, require
from .runtime import Journal


def _valid(ok):
    return require(ok, 409, "merge", "Merge build evidence or production baseline changed")


def _inputs(db, pid, task_id, pending=None):
    """Derive the entire build target from ledger evidence, never a browser-supplied SHA."""
    task = record(db, pid, "tasks", task_id)
    _valid(task["status"] == "merged" and task["pr_status"] == "merged")
    if pending:
        delivery, receipt = pending
    else:
        delivery = jobs.operation(db, pid, task["run_id"])
        _valid(delivery["status"] == "completed")
        receipt = delivery["receipt"]
    sid = task["service_id"]
    svc = service(db, pid, sid)
    item = development.candidate(db, task)
    qa.require_pass(db, task, item, svc["version"])
    intent = delivery["intent"]
    source = item["manifest"]["source"]
    pr = receipt["pr"]
    generation = sources.generation(db, pid, sid)
    _valid(
        delivery["project_id"] == pid
        and delivery["kind"] == "deliver"
        and delivery["id"] == task["run_id"] == receipt["operation_id"]
        and delivery["digest"] == receipt["digest"]
        and delivery["service_id"] == sid
        and delivery["service_version"] == svc["version"]
        and delivery["feature_epoch"] == lifecycle.epoch(db, pid, "deliver")
        and generation
        and source["generation"] == generation == delivery["source_generation"]
        and item["status"] == "accepted"
        and item["accepted"] == intent["acceptance"]
        and item["accepted"]["report_digest"] == digest(item["report"])
        and item["report"]["passed"] is True
        and item["report"]["source_point"] == item["source_point"]
        and item["report"]["digest"] == item["digest"] == item["accepted"]["digest"]
        and item["digest"] == intent["digest"]
        and intent["task_id"] == task_id
        and item["id"] == receipt["candidate_id"] == intent["candidate_id"]
        and receipt["state"] == pr["state"] == "merged"
        and pr["merged_at"]
        and task["pr_url"] == pr["url"] == receipt["url"]
        and receipt["external_id"] == f"github:{source['repo_id']}:{pr['number']}"
        and re.fullmatch("[0-9a-f]{40}", pr["merge_sha"])
    )
    actor = grant(db, delivery["actor_id"], pid, "owner")
    _valid(
        (actor.actor_version, actor.member_version)
        == (delivery["actor_version"], delivery["member_version"])
    )
    journal = _valid(
        db.execute(
            "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s FOR SHARE",
            (pid, "github/" + task_id),
        ).fetchone()
    )["state"]
    _valid(
        journal["source"] == source
        and journal["status"] == "confirmed"
        and journal["intent"] == digest(delivery_intent(item, source))
    )
    try:
        verify_pr(journal, pr)
    except DeliveryError:
        _valid(False)
    env = environment(db, pid)
    _valid(env["status"] == "ready" and env["revision_id"])
    current = _valid(
        db.execute(
            "SELECT manifest,digest FROM hub_revision WHERE project_id=%s AND id=%s FOR SHARE",
            (pid, env["revision_id"]),
        ).fetchone()
    )
    manifest = current["manifest"]
    _valid(
        current["digest"] == digest(manifest)
        and manifest == revision(manifest["services"])
        and svc["name"] in manifest["services"]
    )
    repair = _repair_case(db, pid, sid, task_id)
    target = dict(
        task_id=task_id,
        delivery_id=delivery["id"],
        delivery_digest=digest(receipt),
        candidate_id=item["id"],
        candidate_digest=item["digest"],
        commit_sha=pr["merge_sha"],
        head_sha=pr["head_sha"],
        pr_number=pr["number"],
        source_digest=digest(source),
        service_name=svc["name"],
        configuration=digest(svc["config"]),
        from_version=env["revision_id"],
        from_digest=current["digest"],
        repair=repair,
    )
    return env, sid, target, manifest


def _repair_case(db, pid, sid, task_id):
    """Neither side of a recorded incident link may disappear from a release."""
    incidents = db.execute(
        """SELECT id,service_id FROM hub_incident WHERE project_id=%s AND linked_task=%s
        FOR SHARE""",
        (pid, task_id),
    ).fetchall()
    case = db.execute(
        "SELECT incident_id,case_digest FROM hub_repair WHERE task_id=%s FOR SHARE", (task_id,)
    ).fetchone()
    if incidents or case:
        _valid(
            case
            and incidents == [dict(id=case["incident_id"], service_id=sid)]
            and re.fullmatch("[0-9a-f]{64}", case["case_digest"])
        )
    return case


def request(db, access, task_id, pending=None, *, retry_failed=None):
    pid = access.project_id
    _valid(grant(db, access.actor_id, pid, "owner") == access)
    env, sid, target, _ = _inputs(db, pid, task_id, pending)
    _valid(operations.release_authorized(db, pid, {"from_version": target["from_version"]}))
    epoch = lifecycle.epoch(db, pid, "build")
    if retry_failed is not None:
        previous = jobs.operation(db, pid, retry_failed)
        _valid(
            previous["kind"] == "build"
            and previous["status"] == "completed"
            and previous["intent"] == target
            and previous["generation"] == env["generation"]
            and previous["feature_epoch"] == epoch
            and previous["receipt"].get("passed") is False
            and _journal_receipt(db, previous) == previous["receipt"]
        )
    # _inputs locks the candidate. Two owners requesting the same merge should
    # observe one build even though the generic queue keys are per actor.
    key = "merge-build/" + digest([target, env["generation"], epoch, retry_failed])
    prior = db.execute(
        """SELECT * FROM hub_operation WHERE project_id=%s AND kind='build'
        AND request_key=%s""",
        (pid, key),
    ).fetchone()
    if prior:
        _valid(prior["intent"] == target)
        jobs.check(db, prior)
        return prior["id"]
    return jobs.enqueue(db, access, key, "build", env["id"], target, sid=sid)


def after_merge(db, op, receipt):
    """A closed release gate must never discard the confirmed PR or its archive request."""
    pid = op["project_id"]
    tid = op["intent"]["task_id"]
    try:
        with db.transaction():
            request(db, grant(db, op["actor_id"], pid, "owner"), tid, (op, receipt))
    except Problem:
        development.note(
            db, pid, tid, "Merged. Check repository access and release eligibility before building."
        )
    else:
        development.note(db, pid, tid, "Merged. Building the merge commit for separate release review.")


def _baseline(db, op):
    pid, intent = op["project_id"], op["intent"]
    jobs.check(db, op)
    env, sid, target, manifest = _inputs(db, pid, intent["task_id"])
    _valid(
        op["kind"] == "build"
        and env["id"] == op["environment_id"]
        and sid == op["service_id"]
        and op["generation"] == env["generation"]
        and intent == target
    )
    return manifest


def _release(baseline, intent, image):
    services = deepcopy(baseline["services"])
    spec = services[intent["service_name"]]
    spec["image"] = image
    return revision(services)


def _review(op, receipt, release):
    intent = op["intent"]
    proof = receipt["artifact"]
    _valid(
        receipt["operation_id"] == op["id"]
        and receipt["digest"] == op["digest"]
        and receipt["generation"] == op["generation"]
        and receipt["external_id"] == "oci/" + proof["key"]
        and receipt["revision_digest"] == digest(release)
        and receipt["passed"] is True
        and re.fullmatch("[0-9a-f]{64}", receipt["evidence"])
    )
    return dict(
        build_id=op["id"],
        task_id=intent["task_id"],
        candidate_id=intent["candidate_id"],
        delivery_id=intent["delivery_id"],
        pr_number=intent["pr_number"],
        commit_sha=intent["commit_sha"],
        artifact=proof,
        repair=intent["repair"],
        evidence=receipt["evidence"],
    )


def verify_review(db, row, binding):
    """Recompute source and artifact bindings on approval and worker admission."""
    pid = row["project_id"]
    op = jobs.operation(db, pid, row["binding"]["merge"]["build_id"])
    _valid(
        op["status"] == "completed"
        and op["kind"] == "build"
        and op["service_id"] == row["service_id"]
        and op["environment_id"] == row["environment_id"]
    )
    baseline = _baseline(db, op)
    receipt = op["receipt"]
    _valid(_journal_receipt(db, op) == receipt)
    release = _release(baseline, op["intent"], receipt["artifact"]["image"])
    _valid(binding["revision_digest"] == digest(release))
    return _review(op, receipt, release)


def _journal_receipt(db, op):
    return _valid(
        db.execute(
            "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s FOR SHARE",
            (op["project_id"], "merge-build/" + op["id"]),
        ).fetchone()
    )["state"]


def _compile_failure(op):
    return dict(
        operation_id=op["id"],
        generation=op["generation"],
        digest=op["digest"],
        external_id="compile-failed/" + op["id"],
        passed=False,
        failure="compile",
    )


class MergeBuild:
    """Compiler and regression verifier are operator-owned. Neither can deploy."""

    def __init__(self, database, read_merge, compiler, regression):
        self.database = database
        self.registry = sources.Registry(database)
        self.read_merge = read_merge
        self.compiler = compiler
        self.regression = regression

    def _source(self, op):
        access = self.registry(op)
        source = authorize_source(access["source"], access)
        _valid("write_repo_id" not in access and digest(source) == op["intent"]["source_digest"])
        return access

    def _journal(self, op, guard):
        return Journal(self.database, op, "merge-build/" + op["id"], guard)

    def apply(self, op, guard):
        guard()
        with self.database.connect() as db, db.transaction():
            baseline = _baseline(db, op)
        journal = self._journal(op, guard)
        _valid(journal.version is None)
        source = self._source(op)["source"]
        commit, paths = self.read_merge(op)
        _valid(commit == op["intent"]["commit_sha"])
        files = _directory(paths, source["directory"])
        tree = tree_digest(files)

        def scope():
            guard()
            return self._source(op)

        scope()
        try:
            record = self.compiler.build(dict(source), commit, files, scope)
        except BuildError:
            # Only a definitive compiler rejection is safe to record here.
            # Unknown outcomes still require reconciliation.
            scope()
            receipt = _compile_failure(op)
            journal(SimpleNamespace(operation_id=op["id"]), "merge.compile_failed", receipt)
            return receipt
        proof = _proof(record, source, commit)
        _valid(proof["tree"] == tree)
        release = _release(baseline, op["intent"], proof["image"])
        scope()
        report = self.regression(deepcopy(op), deepcopy(release), guard)
        _valid(
            report["operation_id"] == op["id"]
            and report["commit_sha"] == commit
            and report["revision_digest"] == digest(release)
            and report["repair"] == op["intent"]["repair"]
            and type(report["passed"]) is bool
            and report["isolated"] is True
            and report["production_access"] is False
            and re.fullmatch("[0-9a-f]{64}", report["evidence"])
        )
        receipt = dict(
            operation_id=op["id"],
            generation=op["generation"],
            digest=op["digest"],
            external_id="oci/" + proof["key"],
            artifact=proof,
            revision_digest=digest(release),
            passed=report["passed"],
            evidence=report["evidence"],
        )
        journal(SimpleNamespace(operation_id=op["id"]), "merge.build_checked", receipt)
        return receipt

    def lookup(self, op):
        receipt = self._journal(op, None).state
        if not receipt:
            return None
        source = self._source(op)["source"]
        if receipt == _compile_failure(op):
            return receipt
        record = self.compiler.inspect(receipt["artifact"]["key"])
        _valid(_proof(record, source, op["intent"]["commit_sha"]) == receipt["artifact"])
        return receipt

    def project(self, db, op, receipt):
        pid, intent = op["project_id"], op["intent"]
        baseline = _baseline(db, op)
        _valid(_journal_receipt(db, op) == receipt)
        if receipt == _compile_failure(op):
            development.note(
                db, pid, intent["task_id"], "Merge compilation failed. No release requested."
            )
            return
        release = _release(baseline, intent, receipt["artifact"]["image"])
        if not receipt["passed"] or release == baseline:
            text = (
                "Merge checks failed."
                if not receipt["passed"]
                else "Production already uses this image."
            )
            development.note(db, pid, intent["task_id"], text)
            return
        proof = _review(op, receipt, release)
        rid = lifecycle.save_revision(db, pid, release)
        operations.deployment(db, pid, op["service_id"], op["environment_id"], rid, merge=proof)
        development.note(db, pid, intent["task_id"], "Merge build passed. Production approval required.")
