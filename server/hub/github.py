"""Opt-in GitHub delivery driver. The HTTP server never receives a GitHub credential."""

from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from ..hub_delivery import apply, binding, require
from ..hub_github import HubWire, branch_for, merge_result
from . import development
from .catalog import record, service
from .identity import digest, grant
from .jobs import check, operation
from .runtime import Journal


def scope(op):
    return "github/" + op["intent"]["task_id"]


def approved(db, op, provider):
    check(db, op)
    intent = op["intent"]
    pid = op["project_id"]
    require(op["kind"] == "deliver" and intent["action"] in ("open_pr", "check_pr"), "Not a delivery")
    access = grant(db, op["actor_id"], pid, "owner")
    task = record(db, pid, "tasks", intent["task_id"], lock=True)
    require(
        task["run_id"] == op["id"]
        and task["status"] == "delivering"
        and task["service_id"] == op["service_id"]
        and task["environment_id"] == op["environment_id"]
        and task["branch_id"] == intent["branch_id"]
        and task["candidate_id"] == intent["candidate_id"],
        "Stale task or candidate",
    )
    item = development.candidate(db, task)
    svc = service(db, pid, op["service_id"])
    fields = dict(
        role=access.role,
        actor_id=access.actor_id,
        actor_version=access.actor_version,
        member_version=access.member_version,
        service_version=svc["version"],
        task_id=task["id"],
        candidate_id=item["id"],
        project_id=pid,
    )
    require(
        isinstance(provider, dict)
        and provider.get("project_id") == pid
        and all(provider.get(k, v) == v for k, v in fields.items()),
        "Wrong grant",
    )
    live = dict(provider, **fields)
    require(
        item["status"] == "accepted"
        and item["project_id"] == pid
        and item["digest"] == intent["digest"]
        and item["report"]["digest"] == item["digest"]
        and item["report"]["source_point"] == item["source_point"]
        and item["accepted"] == intent["acceptance"]
        and item["preview_id"]
        and item["preview"],
        "Acceptance changed",
    )
    decision = binding(item, live)
    source = decision["source"]
    require(
        item["manifest"].get("source") == source
        and source["service"] == svc["name"]
        and svc["source"]
        == {
            "type": "github",
            "repo": source["repo"],
            "branch": source["branch"],
            "path": source["directory"],
        },
        "Service source changed",
    )
    return item, live, decision


def verify_pr(state, pr):
    require(
        all(
            pr.get(k) and pr[k] == state.get(k)
            for k in ("intent", "head", "head_sha", "parent", "git_tree", "tree_sha256")
        )
        and (state["number"] is None or pr["number"] == state["number"])
        and pr["repo_id"] == state["source"]["repo_id"]
        and pr["repo"] == state["source"]["repo"]
        and pr["base"] == state["source"]["branch"]
        and pr["draft"] is False
        and pr["url"] == f"https://github.com/{pr['repo']}/pull/{pr['number']}",
        "PR does not match the persisted delivery",
    )


class DeliveryJournal:
    """Reserve once per task and pin the exact new Git objects before creating or advancing a ref."""

    def __init__(self, database, op, guard, approval, manifest, writable):
        self.op = op
        self.store = Journal(database, op, scope(op), guard)
        self.record = self.store.state
        self.approval = approval
        self.manifest = manifest
        self.writable = writable

    def save(self, event, state):
        self.store(SimpleNamespace(operation_id=self.op["id"]), event, state)
        self.record = state

    def reserve(self, branch, intent, remote):
        current = self.record
        if current:
            require(
                current["source"] == self.approval["source"] and current["head"] == branch,
                "Source or branch changed",
            )
            if current["status"] == "pending":
                require(
                    current["operation_id"] == self.op["id"] and current["intent"] == intent,
                    "Earlier delivery unresolved",
                )
                return "lookup"
            require(current["status"] == "confirmed" and remote, "Previous PR missing")
            verify_pr(current, remote)
            if current["intent"] == intent:
                return "lookup"
            require(
                remote["state"] == "open"
                and current["version"] < self.approval["version"]
                and current["base_sha"] == self.manifest["base_sha"],
                "Incompatible prior PR",
            )
        else:
            require(remote is None, "Unexpected PR")
        require(self.writable, "No delivery to reconcile")
        self.save(
            "github.reserved",
            dict(
                status="pending",
                operation_id=self.op["id"],
                head=branch,
                source=self.approval["source"],
                version=self.approval["version"],
                intent=intent,
                tree_sha256=self.manifest["tree_sha256"],
                base_sha=self.manifest["base_sha"],
                number=remote and remote["number"],
                parent=remote["head_sha"] if remote else self.manifest["base_sha"],
            ),
        )
        return "send"

    def prepare_ref(self, head, tree, parent):
        require(
            self.writable
            and self.record["status"] == "pending"
            and self.record["operation_id"] == self.op["id"]
            and self.record["parent"] == parent
            and "head_sha" not in self.record,
            "Unreserved Git update",
        )
        self.save("github.prepared", dict(self.record, head_sha=head, git_tree=tree))

    def confirmed(self, branch, intent, number, head_sha):
        current = self.record
        require(
            current.get("head_sha") == head_sha
            and current["intent"] == intent
            and current["head"] == branch
            and current["number"] in (None, number),
            "Unexpected PR receipt",
        )
        # The final state is committed by project() in the Runner receipt transaction.


class GitHubDelivery:
    def __init__(self, database, grant_reader, files_reader, app_jwt, *, integration_reader=None):
        self.database = database
        self.grant_reader = grant_reader
        self.files_reader = files_reader
        self.app_jwt = app_jwt
        self.integration_reader = integration_reader

    def _run(self, op, guard, *, reconcile):
        writable = not reconcile and op["intent"]["action"] == "open_pr"

        def live():
            if guard is not None:
                guard()
            provider = self.grant_reader(op)
            with self.database.connect() as db, db.transaction():
                current = operation(db, op["project_id"], op["id"])
                require(
                    current["digest"] == op["digest"]
                    and current["status"] == ("held" if reconcile else "running"),
                    "Operation no longer active",
                )
                return approved(db, current, provider)

        candidate, _, decision = live()

        def grant_reader():
            _, fresh, bound = live()
            require(bound == decision, "Approval changed")
            return fresh

        journal = DeliveryJournal(
            self.database, op, grant_reader, decision, candidate["manifest"], writable
        )
        files = self.files_reader(op, deepcopy(candidate))
        with closing(
            HubWire(
                decision,
                candidate["manifest"],
                self.app_jwt,
                grant_reader,
                journal.prepare_ref,
                writable=writable,
            )
        ) as wire:
            result = apply(journal, candidate, decision, grant_reader, wire, files=files)
            if result["status"] != "confirmed":
                return None
            pr = result["pr"]
            verify_pr(journal.record, pr)
            dependencies, receipt = None, None
            if self.integration_reader and pr["state"] == "open":
                dependencies, receipt = self.integration_reader(op, deepcopy(pr))
                pr = wire.refresh()
                require(pr and pr["number"] == result["pr"]["number"], "PR changed during integration")
                verify_pr(journal.record, pr)
        verdict = merge_result(pr, dependencies, receipt)
        grant_reader()
        return dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id=f"github:{pr['repo_id']}:{pr['number']}",
            candidate_id=candidate["id"],
            state=pr["state"],
            url=pr["url"],
            pr=pr,
            integration=verdict,
        )

    def apply(self, op, guard):
        result = self._run(op, guard, reconcile=False)
        require(result, "Delivery requires reconciliation")
        return result

    def lookup(self, op):
        return self._run(op, None, reconcile=True)

    def project(self, db, op, receipt):
        _, _, decision = approved(db, op, self.grant_reader(op))
        params = (op["project_id"], scope(op))
        prior = db.execute(
            "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s FOR UPDATE", params
        ).fetchone()
        require(
            prior
            and prior["state"]["intent"] == digest(decision)
            and prior["state"]["head"] == branch_for(decision),
            "Missing delivery reservation",
        )
        state = prior["state"]
        pr = receipt["pr"]
        verify_pr(state, pr)
        require(
            (state["status"] == "confirmed" or state["operation_id"] == op["id"])
            and receipt["state"] == pr["state"]
            and receipt["url"] == pr["url"]
            and receipt["external_id"] == f"github:{pr['repo_id']}:{pr['number']}",
            "Stale delivery receipt",
        )
        saved = dict(state, status="confirmed", number=pr["number"], tip=pr["base_sha"])
        db.execute(
            """UPDATE hub_external_state SET state=%s,version=version+1
                      WHERE project_id=%s AND scope=%s""",
            (Jsonb(saved), *params),
        )
        development.project(db, op, receipt)
