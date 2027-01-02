"""One disposable Northwind project. Real Git and containers, offline GitHub REST transport.

The lab uses seeded local rebuilds, scripted owner decisions and a deterministic
edit policy. Nothing here creates a hosted PR, contacts a model or forks a VM.
"""

from contextlib import ExitStack
from datetime import datetime, timezone

from test_hub_base_inputs import approve
from test_hub_github import manifest
from test_hub_workflow import action

from scripts.hub_host import seed
from scripts.hub_host_oci import BuiltHost, load
from scripts.hub_repair_lab import repair
from server.db import uid
from server.hub import development, lifecycle, sources
from server.hub.github import GitHubDelivery
from server.hub.identity import digest, grant
from server.hub.jobs import Runner
from server.hub_build import northwind_services, revision, tree_digest
from server.hub_github import blob_id

FEATURE = "Show the shipped order count on GET /orders"


def shipped_count(source):
    anchor = '"orders": rows,'
    assert source.count(anchor) == 1 and "shipped_count" not in source
    return source.replace(
        anchor, anchor + ' "shipped_count": sum(state == "shipped" for _, state in rows),'
    )


class LocalGit:
    """Back the existing REST test double with objects from the disposable Git repo."""

    def __init__(self, api, repository):
        self.api, (self.directory, self.git, self.snapshot) = api, repository
        assert not self.git("remote")
        self.mutate = api.mutate
        api.mutate = self.write
        # Open PRs have no provider-generated merge preview in this lab.
        api.preview = lambda: api.pr.update(mergeable=None, merge_commit_sha=None)
        self.number = 0
        self.publish_main()

    def entries(self, sha):
        entries = {}
        for line in self.git("ls-tree", sha).splitlines():
            mode, kind, oid, name = line.split()
            assert kind == "blob" and mode == "100644"
            entries[name] = (mode, oid)
        return entries

    def publish_main(self):
        sha, files = self.snapshot()
        assert sha == self.git("rev-parse", "main")
        assert not self.git("status", "--porcelain")
        entries = self.entries(sha)
        assert entries == {k: ("100644", blob_id(v)) for k, v in files.items()}
        self.api.files.update({blob_id(data): data for data in files.values()})
        self.api.refs["main"] = sha
        self.register(sha, entries)
        return sha, files

    def register(self, sha, entries):
        tree = self.git("rev-parse", sha + "^{tree}")
        parents = self.git("show", "-s", "--format=%P", sha).split()
        self.api.trees[tree] = entries
        self.api.commits[sha] = dict(
            sha=sha,
            tree={"sha": tree},
            parents=[{"sha": p} for p in parents],
            message=self.git("show", "-s", "--format=%B", sha),
        )
        return self.api.commits[sha]

    def write(self, route, method, data):
        assert method == "POST" and route in ("/git/trees", "/git/commits", "/git/refs", "/pulls")
        if route == "/git/commits":
            assert data["parents"] == [self.api.refs["main"]]
            assert data["tree"] == self.git("rev-parse", "HEAD^{tree}")
            sha = self.git("commit-tree", data["tree"], "-p", data["parents"][0], "-m", data["message"])
            return self.register(sha, self.entries(sha))
        result = self.mutate(route, method, data)
        if route == "/git/trees":
            entries = self.api.trees.pop(result["sha"])
            assert entries == self.entries("HEAD")
            oid = self.git("rev-parse", "HEAD^{tree}")
            self.api.trees[oid] = entries
            return {"sha": oid}
        if route == "/git/refs":
            assert data["ref"].startswith("refs/heads/relay/")
            self.git("update-ref", data["ref"], data["sha"], "0" * 40)
        if route == "/pulls":
            self.number += 1
            url = result["html_url"].rsplit("/", 1)[0]
            result.update(number=self.number, html_url=f"{url}/{self.number}")
        return result

    def main_change(self, message, append=False):
        file = self.directory / "api.py"
        text = file.read_text()
        note = "# " + message + "\n"
        file.write_text(text + "\n" + note if append else note + text)
        self.git("commit", "-qam", message)
        return self.publish_main()

    def merge(self, label):
        pr = self.api.pr
        branch, head = pr["head"]["ref"], pr["head"]["sha"]
        assert head == self.git("rev-parse", branch)
        parent = self.git("rev-parse", "main")
        self.git("merge", "-q", "--no-ff", branch, "-m", "Merge accepted " + label)
        sha, files = self.publish_main()
        assert self.git("show", "-s", "--format=%P", sha).split() == [parent, head]
        pr.update(
            state="closed",
            merged=True,
            merged_at=datetime.now(timezone.utc).isoformat(),
            merge_commit_sha=sha,
        )
        self.git("update-ref", "-d", "refs/heads/" + branch, head)
        del self.api.refs[branch]
        return sha, files


class Journey:
    project = staticmethod(development.project)

    def __init__(self, h, api, repository, compiler, configs, commits, trial, *, open_preview=None):
        self.h, self.api = h, api
        self.open_preview = open_preview
        self.repo = LocalGit(api, repository)
        self.compiler, self.configs = compiler, configs
        self.events, self.commits, self.trial = [], commits, trial
        self.registry = sources.Registry(h.database)
        self.runner = Runner(h.database)
        self.commits["base"] = self.repo.snapshot()
        approve(h, h.sid, "api", self.commits["base"][0])

    def emit(self, event, **fields):
        self.events.append(
            dict(
                sequence=len(self.events) + 1,
                at=datetime.now(timezone.utc).isoformat(),
                project=self.h.pid,
                event=event,
                **fields,
            )
        )

    def summary(self):
        return dict(
            project=self.h.pid,
            environment=self.h.eid,
            events=self.events,
            approvals="scripted local Hub owner",
            developer="deterministic edit policy",
            environments="local Docker rebuilds; controlled VM receipts",
            delivery="disposable Git repository; simulated GitHub REST",
        )

    def compile(self, label):
        sha, files = self.commits[label]
        assert self.repo.entries(sha) == {k: ("100644", blob_id(v)) for k, v in files.items()}

        def read():
            return self.registry.read(self.h.pid, self.h.sid)

        record = self.compiler.build(read()["source"], sha, files, read)
        assert record["inputs"]["commit"] == sha and record["inputs"]["tree_sha256"] == tree_digest(
            files
        )
        return record

    def runtime(self, cleanup, eid, record, version):
        image = record["image"]["digest"]
        identity = load(self.compiler.layout, record["image"], cleanup)
        images = dict(self.configs, api=image)
        rev = revision(northwind_services(images, version))
        directory = self.repo.directory.parent / eid
        directory.mkdir(mode=0o700)
        host = BuiltHost((self.h.pid, eid, 1), directory, images, ids={image: identity})
        cleanup.callback(host.close)
        host.ensure(rev)
        actual = host.inspect(rev)
        assert actual["ready"] and actual["tls"] and actual["migrations"] == ["orders-v1"]
        assert actual["services"]["api"]["image"] == image
        seed(host)
        assert (
            host.docker("inspect", "-f", "{{.Image}}", host.inventory()[host.read_route()]) == identity
        )
        return host, rev

    def base(self, record, version):
        h, eid = self.h, uid("env")
        with ExitStack() as cleanup:
            host, rev = self.runtime(cleanup, eid, record, version)
            point = host.development_point(rev)
            result = host.tls()
            if version == 41:
                assert "shipped_count" not in result
                self.original = result
            else:
                assert result["shipped_count"] == 1
            with h.database.connect() as db, db.transaction():
                rid = lifecycle.save_revision(db, h.pid, rev)
                db.execute(
                    """INSERT INTO hub_environment(id,project_id,name,kind,status,revision_id)
                    VALUES (%s,%s,'Development Base','development_base','ready',%s)""",
                    (eid, h.pid, rid),
                )
                self.base_manifest = dict(
                    environment_id=eid,
                    generation=1,
                    revision_id=rid,
                    ready=True,
                    synthetic_only=True,
                    production_access=False,
                    memory="local-rebuild",
                    disks=dict(
                        boot=record["image"]["digest"], postgres=point["seed"], redis=point["seed"]
                    ),
                    commit_sha=record["inputs"]["commit"],
                    seed=point["seed"],
                )
                self.base_point = point["point_id"]
                lifecycle.retain(
                    db, h.pid, eid, self.base_point, self.base_manifest, datetime.now(timezone.utc)
                )
                lifecycle.recommend(db, h.pid, version, self.base_point)
                if version == 41:
                    access = grant(db, h.owner, h.pid)
                    for feature in (
                        "tasks",
                        "previews",
                        "pr",
                        "recovery",
                        "investigation",
                        "compensation",
                    ):
                        lifecycle.enable(db, access, feature, True, "isolated-test")
        self.emit(
            "base.verified",
            environment=eid,
            version=version,
            point=self.base_point,
            commit=record["inputs"]["commit"],
            image=record["image"]["digest"],
            orders=result["orders"],
        )

    def run(self, path, kind, driver=None):
        lease = self.runner.claim("local-journey", [kind], self.h.get(path)["run_id"])
        assert lease
        receipt = self.runner.execute(lease, driver or self)
        if kind == "deliver":
            return receipt
        return self.h.get(path)

    def fork(self, path, plan, label):
        self.label, self.plan = label, plan
        self.task = path.rsplit("/", 1)[-1]
        row = self.run(path, "fork")
        if label == "feature":
            assert row["status"] == "plan_review"
            action(self.h, path, "approve_plan")
        assert self.h.get(path)["status"] == "running"
        self.emit(
            "task.planned",
            task=self.task,
            label=label,
            environment=row["environment_id"],
            plan=plan,
            branch=self.repo.git("branch", "--show-current"),
            base=self.prior[0],
            point=self.base_point,
        )

    def apply(self, op, guard):
        guard()
        h, label, info = self.h, self.label, op["intent"]
        assert info["task_id"] == self.task
        eid = op["environment_id"]
        receipt = dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id=uid("lab"),
            isolated=True,
            production_access=False,
            ready=True,
            point_id=info.get("point_id"),
        )
        if op["kind"] == "fork":
            assert info["point_id"] == self.base_point
            self.prior = self.repo.snapshot()
            assert self.prior[0] == self.base_manifest["commit_sha"] == self.api.refs["main"]
            self.repo.git("switch", "-q", "-c", "work/" + label, self.prior[0])
            assert self.repo.snapshot() == self.prior
            self.before = uid("point")
            with h.database.connect() as db, db.transaction():
                lifecycle.retain(
                    db,
                    h.pid,
                    eid,
                    self.before,
                    dict(self.base_manifest, environment_id=eid),
                    datetime.now(timezone.utc),
                )
            receipt.update(before_point=self.before, writes=0, plan=self.plan, exploration=["api.py"])
        elif op["kind"] == "agent":
            assert self.repo.snapshot() == self.prior and info["before_point"] == self.before
            file = self.repo.directory / "api.py"
            file.write_text((shipped_count if label == "feature" else repair)(file.read_text()))
            self.repo.git("commit", "-qam", self.plan)
            self.commits[label] = sha, files = self.repo.snapshot()
            self.build = self.compile(label)
            body = manifest(self.registry(op), files, self.prior[1])
            body.update(
                base_sha=self.prior[0],
                commit_sha=sha,
                image=self.build["image"]["digest"],
                tests=["standard order and shipped count"]
                if label == "feature"
                else ["express payload compatibility", "standard order and shipped count"],
            )
            self.candidate = digest(body)
            receipt.update(manifest=body)
            self.emit(
                "task.committed",
                task=self.task,
                label=label,
                commit=sha,
                parent=self.prior[0],
                branch=self.repo.git("branch", "--show-current"),
                tree=body["tree_sha256"],
                image=body["image"],
                diff=body["diff"],
            )
        elif op["kind"] == "qa":
            assert info["digest"] == self.candidate and info["point_id"] == self.before
            checks = self.trial(label, self.build)
            assert checks["rejected"] == 0 and checks["shipped"] == checks["orders"]
            if label == "candidate":
                assert checks["inputs"] == self.reproduction["inputs"]
                assert checks["case"] == self.reproduction["case"]
            receipt.update(
                report=dict(
                    digest=self.candidate,
                    source_point=self.before,
                    original_reproduced="shipped_count" not in self.original
                    if label == "feature"
                    else self.reproduction["rejected"] == 16,
                    postgres=True,
                    redis=True,
                    worker=checks["receipts"] == 2 * checks["shipped"],
                    page=True,
                    migration=bool(checks["schema"]),
                    tests=checks["shipped_count"] == checks["orders"],
                    evidence=digest(checks),
                    commit_sha=self.commits[label][0],
                    image=self.build["image"]["digest"],
                )
            )
        else:
            assert op["kind"] == "preview" and info["digest"] == self.candidate
            host, _ = self.runtime(self.preview, eid, self.build, 42)
            self.preview_target = host, receipt["external_id"]
            observed = host.tls()
            assert observed["shipped_count"] == 1
            receipt.update(
                url=f"https://{host.domain}:8443/orders",
                members_only=True,
                digest_candidate=self.candidate,
            )
            self.emit(
                "preview.checked",
                task=self.task,
                environment=eid,
                commit=self.commits[label][0],
                endpoint="GET /orders",
                shipped_count=observed["shipped_count"],
                orders=observed["orders"],
            )
        guard()
        return receipt

    def deliver(self, path):
        h, api, label = self.h, self.api, self.label
        is_repair = label == "candidate"
        self.run(path, "agent")
        row = self.run(path, "qa")
        self.emit(
            "task.tested",
            task=self.task,
            candidate=row["candidate_id"],
            commit=self.commits[label][0],
            status=row["status"],
        )
        if not is_repair:
            action(h, path, "share_preview")
        with ExitStack() as self.preview:
            ready = self.run(path, "preview")
            assert ready["status"] == "review"
            action(h, path, "open_pr", 409)
            if self.open_preview:
                cid = ready["candidate_id"]
                candidate = next(c for c in ready["candidates"] if c["id"] == cid)
                assert candidate["shared"] and candidate["digest"] == self.candidate
                host, vm_id = self.preview_target
                assert host.images["api"] == self.build["image"]["digest"]
                observed = self.open_preview(candidate, host, vm_id)
                self.emit(
                    "preview.opened",
                    task=self.task,
                    candidate=cid,
                    commit=self.commits[label][0],
                    environment=host.scope[1],
                    **observed,
                )
            review = next(r for r in h.get("")["reviews"] if r["target_id"] == self.task)
            action(h, path, "accept", review_id=review["id"])
            assert h.get(path)["status"] == "accepted"
            self.emit(
                "task.accepted", task=self.task, review=review["id"], commit=self.commits[label][0]
            )
        api.pr = None
        action(h, path, "open_pr")
        files = self.commits[label][1]
        driver = GitHubDelivery(
            h.database, self.registry, lambda *_: files, api.jwt, build_merged=is_repair
        )
        opened = self.run(path, "deliver", driver)
        assert h.get(path)["status"] == "pr_open"
        head = api.pr["head"]["sha"]
        assert opened["pr"]["head_sha"] == head
        assert self.repo.git("rev-parse", head + "^{tree}") == self.repo.git("rev-parse", "HEAD^{tree}")
        self.emit(
            "pr.opened",
            task=self.task,
            number=api.pr["number"],
            branch=api.pr["head"]["ref"],
            head=head,
            reviewed_commit=self.commits[label][0],
            git_tree=self.repo.git("rev-parse", "HEAD^{tree}"),
        )
        # HubWire writes a commit message containing the accepted intent. Verify
        # the exact delivery commit even when the work branch had the same tree.
        branch = label + "_head"
        self.commits[branch] = (head, files)
        self.trial(branch, self.compile(branch))
        self.repo.git("switch", "-q", "main")
        if is_repair:
            self.commits["main"] = self.repo.main_change("Update source comment")
            self.trial("main", self.compile("main"))
        parent = api.refs["main"]
        merged = "merged" if is_repair else "fault"
        self.commits[merged] = self.repo.merge(label)
        sha = self.commits[merged][0]
        if is_repair:
            self.commits["later"] = self.repo.main_change("Advance branch after merge", append=True)
        else:
            assert self.commits[merged][1] == files
        action(h, path, "check_pr")
        delivery = self.run(path, "deliver", driver)
        assert h.get(path)["status"] == "merged"
        assert delivery["pr"]["merge_sha"] == sha
        self.emit(
            "pr.merged",
            task=self.task,
            number=api.pr["number"],
            commit=sha,
            parents=[parent, head],
            later_tip=api.refs["main"],
        )
        return sha

    def develop(self):
        h = self.h
        self.base(self.compile("base"), 41)
        tid = h.post(
            h.path + "/tasks",
            dict(service_id=h.sid, name="Shipped order count", description=FEATURE),
            h.dev,
        )["id"]
        path = h.path + "/tasks/" + tid
        action(h, path, "plan")
        self.fork(path, FEATURE, "feature")
        self.deliver(path)
        self.initial = self.compile("fault")
        self.commits["feature_merge"] = self.commits["fault"]
        self.trial("feature_merge", self.initial)
        self.base(self.initial, 42)
        return self.initial

    def check_reproduction(self, op, point, revision_id):
        """In this journey the feature merge is still both main and the recommended Base."""
        assert op["intent"]["point_id"] == point["id"] == self.base_point
        assert point["revision_id"] == self.base_manifest["revision_id"] == revision_id
        assert point["manifest"] == self.base_manifest
        inputs = self.initial["inputs"]
        assert self.registry(op)["source"] == inputs["source"]
        assert self.repo.git("branch", "--show-current") == "main"
        commit, files = self.repo.snapshot()
        assert commit == self.api.refs["main"] == self.base_manifest["commit_sha"] == inputs["commit"]
        assert tree_digest(files) == inputs["tree_sha256"]
        assert self.base_manifest["disks"]["boot"] == self.initial["image"]["digest"]

    def repair(self, path):
        sha = self.deliver(path)
        with self.h.database.connect() as db:
            (job,) = db.execute(
                """SELECT * FROM hub_operation WHERE project_id=%s AND kind='build'
                                  AND intent->>'task_id'=%s""",
                (self.h.pid, self.task),
            ).fetchall()
        assert (
            job["intent"]["commit_sha"] == sha
            and job["intent"]["head_sha"] == self.api.pr["head"]["sha"]
        )
        return job, sha
