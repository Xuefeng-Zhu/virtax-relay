"""Exercise a simulated PR provider backed by disposable local Git objects. No network access."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from scripts.hub_build import lab_sources
from scripts.hub_orders import ROOT, run, write
from server.hub.identity import digest
from server.hub_delivery import (
    DeliveryError,
    Journal,
    apply,
    binding,
    file_map,
    integration_target,
    merge_check,
    observe,
    require,
)


class LocalPulls:
    """No GitHub write client. All commits and refs belong to a new empty local Git directory."""

    def __init__(self, folder, source):
        self.folder = Path(folder)
        self.folder.mkdir()
        self.source = source
        self.pr = None
        self.writes = 0
        self.lost = False
        self.hide_once = False
        self.git("init", "--bare", "-q", "--initial-branch=main")
        self.main = {
            "app/data.json": b'{"enabled":false}',
            "tests/case.json": b'{"expected":false}',
            "dependency.json": b'{"revision":1}',
        }
        self.original = self.commit(self.main, "main", None)

    def git(self, *args, payload=None, conflict=False):
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Local fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Local fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "GIT_AUTHOR_DATE": "2024-01-01T00:00:00+0000",
            "GIT_COMMITTER_DATE": "2024-01-01T00:00:00+0000",
        }
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.folder,
            env=env,
            input=payload,
            capture_output=True,
            timeout=10,
        )
        if conflict and result.returncode == 1:
            return None
        result.check_returncode()
        return result.stdout.decode().strip()

    def commit(self, files, ref, parent, old=None):
        self.git("read-tree", "--empty")
        for path, raw in sorted(files.items()):
            blob = self.git("hash-object", "-w", "--stdin", payload=raw)
            self.git("update-index", "--add", "--cacheinfo", "100644", blob, path)
        tree = self.git("write-tree")
        head = self.git("commit-tree", tree, *(["-p", parent] if parent else []), "-m", "Local example")
        self.git("update-ref", "refs/heads/" + ref, head, old or "0" * 40)
        return head

    def advance(self, change):
        base = self.git("rev-parse", "main")
        self.main.update(change)
        return self.commit(self.main, "main", base, old=base)

    def lookup(self, plan):
        if self.hide_once:
            self.hide_once = False
            return None
        if self.pr:
            head = self.git("rev-parse", self.pr["head"])
            require(head == self.pr["head_sha"], "PR branch was externally modified")
            return dict(self.pr)

    def write(self, plan, files, *, previous):
        require(previous == self.pr and not plan["draft"], "Invalid update")
        require(self.source["repo_id"] == plan["repo_id"], "Wrong repository")
        require(plan["directory"] == ".", "Lab writes a full root tree")
        head = self.commit(files, plan["head"], plan["base_sha"], previous and previous["head_sha"])
        require(
            self.git("ls-tree", "-r", "--name-only", head).splitlines() == sorted(files), "Wrong tree"
        )
        for path, raw in files.items():
            require(self.git("show", f"{head}:{path}") == raw.decode().strip(), "Wrong committed file")
        self.writes += 1
        self.pr = dict(plan, head_sha=head, number=previous["number"] if previous else 1, state="open")
        if self.lost:
            self.hide_once = True
            self.lost = False
            raise TimeoutError("Lost synthetic provider response")

    def target(self):
        head = self.git("rev-parse", self.pr["head"])
        base = self.git("rev-parse", "main")
        tree = self.git("merge-tree", "--write-tree", base, head, conflict=True)
        return dict(
            repo_id=self.source["repo_id"],
            number=self.pr["number"],
            base_sha=base,
            head_sha=head,
            merge_tree=tree,
            conflict=tree is None,
            dependencies=digest(self.git("show", f"{base}:dependency.json")),
            required_check=False,
            strict=False,
        )

    def test_merge(self, live):
        tree = live["merge_tree"]
        require(live == self.target() and not live["conflict"], "Stale integration tree")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in ("app/data.json", "tests/case.json", "dependency.json"):
                dest = root / path
                dest.parent.mkdir(exist_ok=True)
                dest.write_text(self.git("show", f"{tree}:{path}"))
            actual = json.loads((root / "app/data.json").read_text())
            expected = json.loads((root / "tests/case.json").read_text())
            pinned = digest((root / "dependency.json").read_text())
            passed = actual["enabled"] == expected["expected"] and pinned == live["dependencies"]
        return {"target": integration_target(live), "passed": passed}

    def observe(self, source):
        return dict(
            repo_id=self.source["repo_id"],
            branch="main",
            main_sha=self.git("rev-parse", "main"),
            state=self.pr["state"],
            merged=self.pr["state"] == "merged",
            merged_at=self.pr.get("merged_at"),
            merge_sha=self.pr.get("merge_sha"),
        )


def example(provider, version=1):
    scope = lab_sources()[1]
    scope.update(
        role="owner",
        actor_id="synthetic-owner",
        actor_version=1,
        member_version=1,
        service_version=1,
        task_id="sample-task",
        candidate_id=f"candidate-{version}",
        source=provider.source,
    )
    files = dict(provider.main)
    files.update(
        {
            "app/data.json": json.dumps({"enabled": True, "version": version}).encode(),
            "tests/case.json": b'{"expected":true}',
        }
    )
    hashes = file_map(files, ".")
    manifest = dict(
        repo=provider.source["repo"],
        branch="main",
        base_sha=provider.original,
        files=hashes,
        tree_sha256=digest(hashes),
        diff=["app/data.json", "tests/case.json"],
        image="sha256:" + digest(hashes),
        migrations=[],
        tests=["feature-enabled"],
        services=["api"],
    )
    report = {"passed": True, "candidate": version}
    accepted = {k: scope[k] for k in ("actor_id", "actor_version", "member_version", "service_version")}
    accepted.update(digest=digest(manifest), report_digest=digest(report))
    item = dict(
        id=scope["candidate_id"],
        task_id=scope["task_id"],
        version=version,
        manifest=manifest,
        digest=digest(manifest),
        accepted=accepted,
        report=report,
    )
    return item, scope, files


def exercise(tmp):
    source = lab_sources()[0]["api"]
    remote = LocalPulls(tmp / "local.git", source)
    journal = tmp / "delivery.sqlite"
    candidate, grant, files = example(remote)

    def authorized():
        return dict(grant)

    def send(approval):
        return apply(Journal(journal), candidate, approval, authorized, remote, files=files)

    try:
        send(None)
    except DeliveryError:
        pass
    else:
        raise DeliveryError("Missing approval was accepted")
    require(remote.writes == 0, "Unapproved writes")
    remote.lost = True
    approval = binding(candidate, grant)
    missing = send(approval)
    require(missing["status"] == "unknown" and remote.writes == 1, "Lost outcome")
    first = send(approval)
    require(
        first["status"] == "confirmed" and first == send(approval) and remote.writes == 1, "Duplicate PR"
    )
    candidate, grant, files = example(remote, version=2)
    final = send(binding(candidate, grant))
    require(
        remote.writes == 2
        and first["pr"]["number"] == final["pr"]["number"]
        and first["pr"]["head_sha"] != final["pr"]["head_sha"],
        "Expected one updated PR",
    )
    checks = []
    live = remote.target()
    receipt = remote.test_merge(live)
    require(merge_check(live, receipt)["status"] == "passed", "Initial integration failed")
    for version in (2, 3):
        remote.advance({"dependency.json": json.dumps({"revision": version}).encode()})
        live = remote.target()
        stale = merge_check(live, receipt)
        require(stale["status"] == "pending", "Old green reused")
        receipt = remote.test_merge(live)
        current = merge_check(live, receipt)
        require(current["status"] == "passed" and not current["required_check_verified"], "False gate")
        checks.append({"live": live, "previous": stale, "current": current, "receipt": receipt})
    remote.pr.update(state="closed")

    def read_tip(previous):
        return observe(Journal(journal), source, authorized, remote, previous)

    closed = read_tip(live["base_sha"])
    require(not closed["suggest_new_base"] and closed["state"] == "closed", "Unexpected closure")
    sha = remote.advance({"app/data.json": b'{"enabled":false,"version":3}'})
    require(merge_check(remote.target(), receipt)["status"] == "conflict", "Conflict was missed")
    require(remote.git("rev-parse", remote.pr["head"]) == final["pr"]["head_sha"], "Branch modified")
    # A provider read fixture exercises the merged state. It cannot merge or mutate a GitHub branch.
    remote.pr.update(state="merged", merged_at="2024-01-01T00:01:00Z", merge_sha=sha)
    observed = [read_tip(live["base_sha"]), read_tip(remote.original), read_tip(sha)]
    require([item["suggest_new_base"] for item in observed] == [True, False, False], "Duplicate refresh")
    return dict(
        provider="synthetic PR state backed by private temporary Git objects",
        real_github=False,
        unapproved_writes=0,
        lost=missing,
        reconciled=first,
        updated=final,
        writes=remote.writes,
        checks=checks,
        conflict_preserved=True,
        closed=closed,
        main_observations=observed,
        production_deployments=0,
        github_branch_protection="unverified",
    )


def main():
    (ROOT / "output").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="hub-delivery-", dir=ROOT / "output"))
    print(output, flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        proof = exercise(Path(tmp))
    proof.update(
        head=run("git", "rev-parse", "HEAD"),
        changes=run("git", "status", "--short", "--untracked-files=all").splitlines(),
    )
    write(output / "summary.json", proof)
    print("PASS G01–G04 local provider only")


if __name__ == "__main__":
    main()
