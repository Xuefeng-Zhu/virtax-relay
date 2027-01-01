"""Scoped GitHub App sessions for branch reads and reviewed Hub deliveries."""

import hashlib
import re
from contextlib import closing
from datetime import UTC, datetime

from fastapi import HTTPException

from .github_wire import AppWire
from .hub import workspace
from .hub.agent import plan_diff
from .hub.identity import digest
from .hub_build import authorize_source
from .hub_delivery import DeliveryError, integration_target, merge_check, require


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value), "Invalid Git object")
    return value


def blob_id(raw):
    """Git object identity for REST interoperability. Approval uses SHA-256 separately."""
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()


def branch_for(approval):
    source = approval["source"]
    return "relay/" + digest([source["project_id"], source["repo_id"], approval["task"]])[:32]


def in_scope(path, directory):
    return directory == "." or path.startswith(directory + "/")


def merge_result(pr, live_dependencies, receipt):
    """Return only a verdict for the exact observed pair and its test merge tree."""
    if pr["state"] == "open" and pr["conflict"]:
        return {"status": "conflict", "required_check_verified": False}
    if pr["state"] != "open" or not pr["merge_tree"] or not live_dependencies:
        return {"status": "pending", "required_check_verified": False}
    live = dict(
        repo_id=pr["repo_id"],
        number=pr["number"],
        base_sha=pr["base_sha"],
        head_sha=pr["head_sha"],
        merge_tree=pr["merge_tree"],
        conflict=pr["conflict"],
        dependencies=live_dependencies,
    )
    result = merge_check(live, receipt)
    result["target"] = integration_target(live)
    return result


class _InstallationWire(AppWire):
    """The App JWT is used only to narrow the installation token. Never persisted or sent to a repo."""

    def __init__(self, source, app_jwt, authorize):
        super().__init__(source["repo_id"], source["repo"], source["installation_id"], app_jwt)
        self.source = source
        self.authorize = authorize
        self.permissions = {"contents": "read"}
        self.connected = False
        self.prefix = "/repos/" + self._repo_path
        self.base = source["branch"]

    def _req(self, method, path, **kwargs):
        # A previously minted installation token can outlive the Hub grant.
        require(self.authorize() is not False, "GitHub access revoked")
        return super()._req(method, path, **kwargs)

    def close(self):
        self._token = lambda: None
        super().close()

    def _repository(self, row):
        require(
            isinstance(row, dict)
            and type(row.get("id")) is int
            and row["id"] == self.repo_id
            and row.get("full_name") == self.repo
            and row.get("private") is True,
            "Repository mismatch",
        )

    def inspect(self):
        require(self.connected, "No scoped token")
        data = self._get("/installation/repositories", params={"per_page": 2})
        require(
            isinstance(data, dict)
            and type(data.get("total_count")) is int
            and data["total_count"] == 1
            and isinstance(data.get("repositories"), list)
            and len(data["repositories"]) == 1,
            "Wrong installation scope",
        )
        self._repository(data["repositories"][0])
        return self.source

    def connect(self):
        if self.connected:
            require(self.authorize() is not False, "GitHub access revoked")
            return
        permissions = self.permissions
        response = self._req(
            "POST",
            f"/app/installations/{self.installation}/access_tokens",
            body={"repository_ids": [self.repo_id], "permissions": permissions},
        )
        require(
            isinstance(response, dict)
            and response.get("permissions") in (permissions, permissions | {"metadata": "read"}),
            "Wrong token permissions",
        )
        token = response.get("token")
        require(
            isinstance(token, str) and token and not any(c.isspace() for c in token),
            "No installation token",
        )
        try:
            expires = datetime.fromisoformat(response["expires_at"])
            require(expires > datetime.now(UTC), "Expired installation token")
        except (KeyError, ValueError, TypeError):
            raise DeliveryError("Invalid token expiration") from None
        self._token = lambda: token
        self.connected = True
        self.inspect()

    def _head(self, branch):
        require(self.connected, "No scoped token")
        data = self._get(f"{self.prefix}/git/ref/heads/{branch}")
        if data is None:
            return None
        require(
            isinstance(data, dict)
            and data.get("ref") == "refs/heads/" + branch
            and isinstance(data.get("object"), dict)
            and data["object"].get("type") == "commit",
            "Ref mismatch",
        )
        return sha(data["object"].get("sha"))


class BranchTip:
    """Read a Publisher tip from operator-owned project and service bindings."""

    def __init__(self, source_reader, grant_reader, app_jwt):
        self.source_reader, self.grant_reader, self.app_jwt = source_reader, grant_reader, app_jwt

    def __call__(self, pid, sid):
        def binding():
            source = authorize_source(self.source_reader(pid, sid), self.grant_reader(pid, sid))
            require(source["kind"] == "github" and source["project_id"] == pid, "Wrong source")
            return source

        source = binding()

        def authorize():
            require(binding() == source, "Branch binding changed")

        with closing(_InstallationWire(source, self.app_jwt, authorize)) as wire:
            wire.connect()
            authorize()
            tip = wire._head(source["branch"])
            require(tip, "Missing branch")
            wire.inspect()
            authorize()
            return tip


class HubWire(_InstallationWire):
    def __init__(self, approval, manifest, app_jwt, authorize, prepare_ref, *, writable):
        source = approval["source"]
        super().__init__(source, app_jwt, authorize)
        self.approval = approval
        self.manifest = manifest
        self.prepare_ref = prepare_ref
        self.writable = writable
        mode = "write" if writable else "read"
        self.permissions = {"contents": mode, "pull_requests": mode}
        self.branch = branch_for(approval)
        self.directory = source["directory"]
        self.intent = digest(approval)
        self.created_number = None
        self.title = f"Relay task {approval['task']}"
        self.body = f"Reviewed changes for {self.branch}."
        require(self.branch != self.base and manifest["source"] == source, "Unbound source")

    def _commit(self, revision):
        commit = self._get(f"{self.prefix}/git/commits/{sha(revision)}")
        require(commit and commit.get("sha") == revision, "Commit mismatch")
        sha(commit["tree"]["sha"])
        return commit

    def head(self, base):
        require(base in (self.base, self.branch), "Unexpected ref")
        return self._head(base)

    def _tree(self, tree):
        data = self._get(f"{self.prefix}/git/trees/{sha(tree)}", params={"recursive": "1"})
        require(
            data
            and data.get("sha") == tree
            and data.get("truncated") is False
            and isinstance(data.get("tree"), list),
            "Incomplete Git tree",
        )
        leaves = {}
        seen = set()
        for entry in data["tree"]:
            path = entry["path"]
            require(path and path not in seen, "Duplicate tree entry")
            seen.add(path)
            if entry["type"] == "tree":
                continue
            if in_scope(path, self.directory):
                require(
                    entry["type"] == "blob" and entry["mode"] in ("100644", "100755"),
                    "Unsupported file mode",
                )
            leaves[path] = (entry["mode"], entry["type"], sha(entry["sha"]))
        return leaves

    def _desired(self, base, files, revision):
        # Require the complete approved diff, including every removed file. A partial checkout
        # must never turn a missing file into an unreviewed delete.
        scoped = {path: meta for path, meta in base.items() if in_scope(path, self.directory)}
        workspace.tree(dict.fromkeys(scoped, b""))
        workspace.tree(files)
        before = {}
        for path, (_, _, obj) in scoped.items():
            if path in files and blob_id(files[path]) == obj:
                before[path] = files[path]
            else:
                raw = self.content(path, revision).encode()
                require(blob_id(raw) == obj, "Changed base content")
                before[path] = raw
        changes = {
            path: files.get(path)
            for path in before.keys() | files.keys()
            if before.get(path) != files.get(path)
        }
        checked = workspace.propose(
            before,
            changes,
            repo=self.repo,
            authorized_repo=self.repo,
            root=self.directory,
            plan_approved=True,
            remaining=1,
            expected=workspace.tree_digest(before),
        )
        require(
            checked == files and plan_diff(before, files) == self.manifest["diff"], "Diff not accepted"
        )
        desired = {k: v for k, v in base.items() if k not in scoped}
        desired.update(
            {k: (scoped.get(k, ("100644",))[0], "blob", blob_id(v)) for k, v in files.items()}
        )
        return desired

    def _plan(self):
        return {
            "repo_id": self.repo_id,
            "repo": self.repo,
            "base": self.base,
            "base_sha": self.manifest["base_sha"],
            "head": self.branch,
            "intent": self.intent,
            "draft": False,
            "tree_sha256": self.manifest["tree_sha256"],
            "directory": self.directory,
        }

    def _pull(self):
        pulls = self._get(
            self.prefix + "/pulls",
            params={"state": "all", "head": f"{self._owner}:{self.branch}", "per_page": 2},
        )
        require(isinstance(pulls, list) and len(pulls) <= 1, "Ambiguous pull requests")
        if not pulls:
            return None
        number = pulls[0]["number"]
        require(
            type(number) is int and number > 0 and self.created_number in (None, number),
            "Invalid pull request",
        )
        pr = self._get(f"{self.prefix}/pulls/{number}")
        require(
            pr
            and pr.get("number") == number
            and pr.get("draft") is False
            and pr.get("html_url") == f"https://github.com/{self.repo}/pull/{number}"
            and pr.get("title") == self.title
            and pr.get("body") == self.body,
            "PR identity changed",
        )
        for entry, key in ((pr["head"], self.branch), (pr["base"], self.base)):
            self._repository(entry["repo"])
            require(entry["ref"] == key, "Retargeted PR")
            sha(entry["sha"])
        require(pr["state"] in ("open", "closed") and type(pr["merged"]) is bool, "Unknown PR state")
        if pr["merged"]:
            require(pr["state"] == "closed" and pr.get("merged_at"), "Missing merge evidence")
            sha(pr.get("merge_commit_sha"))
        else:
            require(not pr.get("merged_at"), "Inconsistent merge evidence")
        return pr

    def lookup(self, plan):
        require(plan == self._plan(), "Delivery plan changed")
        return self.refresh()

    def refresh(self):
        self.connect()
        pr = self._pull()
        head = self.head(self.branch)
        if pr is None:
            require(head is None or not self.writable, "Branch exists without a PR. Reconcile manually")
            return None
        current = pr["head"]["sha"]
        state = "merged" if pr["merged"] else pr["state"]
        require(current == head or (head is None and state != "open"), "Branch changed")
        tip = sha(self.head(self.base))
        require(state != "open" or tip == pr["base"]["sha"], "Stale PR base")
        commit = self._commit(current)
        match = re.fullmatch(
            r"Relay candidate ([a-f0-9]{64})\n\nRelay-Tree: ([a-f0-9]{64})", commit["message"]
        )
        require(match and len(commit["parents"]) == 1, "Unrecognized delivery commit")
        merge_tree = None
        conflict = state == "open" and pr.get("mergeable") is False
        if state == "open" and pr.get("mergeable") is True:
            preview = self._commit(pr["merge_commit_sha"])
            require([p["sha"] for p in preview["parents"]] == [tip, current], "Stale merge commit")
            merge_tree = preview["tree"]["sha"]
        require(
            self.head(self.base) == tip and self.head(self.branch) == head,
            "Refs moved during verification",
        )
        return dict(
            repo_id=self.repo_id,
            repo=self.repo,
            head=self.branch,
            base=self.base,
            draft=False,
            base_sha=tip,
            head_sha=current,
            parent=sha(commit["parents"][0]["sha"]),
            git_tree=commit["tree"]["sha"],
            tree_sha256=match[2],
            intent=match[1],
            state=state,
            number=pr["number"],
            url=pr["html_url"],
            merge_tree=merge_tree,
            conflict=conflict,
            merged_at=pr.get("merged_at"),
            merge_sha=pr["merge_commit_sha"] if pr["merged"] else None,
        )

    def _mutate(self, method, path, payload, *, head, previous):
        require(self.writable, "Read-only operation")
        self.inspect()
        current = self._pull()
        require(
            (not previous and current is None)
            or (
                previous
                and current
                and current["number"] == previous["number"]
                and current["state"] == "open"
                and current["head"]["sha"] == head
            ),
            "Previous PR changed",
        )
        require(
            self.head(self.base) == self.dispatch_tip and self.head(self.branch) == head,
            "Branch advanced before dispatch",
        )
        try:
            data = self._req(method, self.prefix + path, body=payload)
        except HTTPException as exc:
            if exc.status_code == 502:
                raise ConnectionError("Provider outcome requires reconciliation") from None
            raise
        require(data, "Provider write not confirmed")
        return data

    def write(self, plan, files, *, previous):
        require(
            plan == self._plan() and workspace.tree(files) == self.manifest["files"],
            "Delivery plan changed",
        )
        require(self.connected and self.writable, "Read-only operation")
        self.dispatch_tip = sha(self.head(self.base))
        if self.dispatch_tip != plan["base_sha"]:
            compare = self._get(
                f"{self.prefix}/compare/{plan['base_sha']}...{self.dispatch_tip}", params={"per_page": 1}
            )
            require(
                compare
                and compare["status"] == "ahead"
                and compare["base_commit"]["sha"] == plan["base_sha"]
                and compare["merge_base_commit"]["sha"] == plan["base_sha"],
                "Target history changed",
            )
        old = previous and previous["head_sha"]
        parent = old or plan["base_sha"]
        parent_tree = self._commit(parent)["tree"]["sha"]
        require(not previous or previous["git_tree"] == parent_tree, "Prior tree changed")
        existing = self._tree(parent_tree)
        desired = self._desired(existing, files, parent)
        changes = []
        for path in sorted(existing.keys() | desired.keys()):
            if desired.get(path) == existing.get(path):
                continue
            require(in_scope(path, self.directory), "Changed unscoped tree")
            mode = (desired.get(path) or existing[path])[0]
            require(mode in ("100644", "100755"), "Unexpected mode")
            change = {"path": path, "type": "blob", "mode": mode}
            if path in files:
                change["content"] = files[path].decode()
            else:
                change["sha"] = None
            changes.append(change)
        require(changes, "No new changes to deliver")

        def mutate(method, path, payload):
            return self._mutate(method, path, payload, head=old, previous=previous)

        tree = sha(mutate("POST", "/git/trees", {"base_tree": parent_tree, "tree": changes})["sha"])
        require(self._tree(tree) == desired, "Created tree differs from approved files")
        message = f"Relay candidate {self.intent}\n\nRelay-Tree: {plan['tree_sha256']}"
        new = sha(
            mutate("POST", "/git/commits", {"message": message, "tree": tree, "parents": [parent]})[
                "sha"
            ]
        )
        created = self._commit(new)
        require(
            created["tree"]["sha"] == tree
            and created["message"] == message
            and [p["sha"] for p in created["parents"]] == [parent],
            "Unexpected commit",
        )
        self.prepare_ref(new, tree, parent)
        ref = "refs/heads/" + self.branch
        if previous:
            result = mutate("PATCH", "/git/" + ref, {"sha": new, "force": False})
        else:
            result = mutate("POST", "/git/refs", {"ref": ref, "sha": new})
        require(result["ref"] == ref and result["object"]["sha"] == new, "Unexpected ref")
        if not previous:
            pr = self._mutate(
                "POST",
                "/pulls",
                {
                    "title": self.title,
                    "body": self.body,
                    "head": self.branch,
                    "base": self.base,
                    "draft": False,
                },
                head=new,
                previous=None,
            )
            require(type(pr.get("number")) is int and pr["number"] > 0, "Missing PR number")
            self.created_number = pr["number"]
