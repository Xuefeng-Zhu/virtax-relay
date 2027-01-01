"""G01–G04. A single-repository delivery intent, reconciliation and read-only merge observations."""

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import PurePosixPath

from .hub.identity import digest
from .hub_build import BuildError, authorize_source


class DeliveryError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise DeliveryError(message)


def file_map(files, directory):
    require(isinstance(files, dict) and files, "Empty candidate")
    mapping = {}
    for path, data in files.items():
        require(isinstance(path, str) and isinstance(data, bytes), "Invalid file")
        relative = PurePosixPath(path)
        require(
            not relative.is_absolute()
            and relative.as_posix() == path
            and relative.parts
            and all(part not in ("..", ".") and part.casefold() != ".git" for part in relative.parts)
            and all(ord(c) >= 32 and c != "\\" for c in path),
            "Unsafe path",
        )
        require(
            relative.is_relative_to(directory) and relative != PurePosixPath(directory),
            "Outside authorized directory",
        )
        mapping[path] = hashlib.sha256(data).hexdigest()
    return mapping


def binding(candidate, grant):
    """Compute the target to store atomically with an explicit owner decision. Never grants approval."""
    try:
        source = authorize_source(grant["source"], grant, repair=True)
    except BuildError as error:
        raise DeliveryError(str(error)) from error
    manifest = candidate["manifest"]
    require(
        manifest["repo"] == source["repo"] and manifest["branch"] == source["branch"], "Wrong target"
    )
    require(
        grant["role"] == "owner"
        and grant["task_id"] == candidate["task_id"]
        and grant["candidate_id"] == candidate["id"],
        "Owner and current candidate required",
    )
    accepted = candidate.get("accepted")
    require(isinstance(accepted, dict), "Human acceptance required")
    for key in ("actor_id", "actor_version", "member_version", "service_version"):
        require(accepted.get(key) and accepted[key] == grant[key], f"Changed {key}")
    require(accepted["digest"] == candidate["digest"] == digest(manifest), "Candidate changed")
    require(accepted["report_digest"] == digest(candidate["report"]), "Test evidence changed")
    require(candidate["report"].get("passed") is True, "Passing QA required")
    require(re.fullmatch("[0-9a-f]{40}", manifest["base_sha"]), "Expected a Git commit")
    require(re.fullmatch("sha256:[0-9a-f]{64}", manifest["image"]), "Unpinned image")
    require(
        manifest["tests"] and manifest["diff"] and "migrations" in manifest and manifest["services"],
        "Incomplete candidate evidence",
    )
    return delivery_intent(candidate, source)


def delivery_intent(candidate, source):
    """Canonical PR identity for comparing the decision with its recorded journal."""
    return {
        "candidate": candidate["id"],
        "task": candidate["task_id"],
        "version": candidate["version"],
        "source": source,
        "acceptance": dict(candidate["accepted"]),
        "action": "create-ready-pr",
    }


class Journal:
    """Durable reservations for one controller. Never re-send an entry without a definitive outcome."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS delivery(
                    branch TEXT PRIMARY KEY, intent TEXT NOT NULL, number INTEGER, status TEXT NOT NULL,
                    head_sha TEXT);
                CREATE TABLE IF NOT EXISTS base_requests(
                    project TEXT, repo INTEGER, sha TEXT, PRIMARY KEY(project,repo,sha));
            """)

    def reserve(self, branch, intent, remote):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT intent,number,status,head_sha FROM delivery WHERE branch=?", (branch,)
            ).fetchone()
            if prior:
                key, number, status, head_sha = prior
                if status == "sent":
                    require(key == intent, "Previous delivery requires reconciliation")
                    return "lookup"
                require(
                    remote
                    and number == remote["number"]
                    and remote["intent"] == key
                    and remote.get("head_sha") == head_sha,
                    "Prior PR identity changed",
                )
                if key == intent:
                    return "lookup"
                require(remote["state"] == "open", "Closed or merged PR needs review")
            else:
                require(remote is None, "Unexpected pre-existing PR")
            db.execute(
                """INSERT INTO delivery VALUES (?,?,?,'sent',NULL)
                ON CONFLICT(branch) DO UPDATE SET intent=excluded.intent,status='sent'""",
                (branch, intent, remote and remote["number"]),
            )
            return "send"

    def confirmed(self, branch, intent, number, head_sha):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                """UPDATE delivery SET status='confirmed',number=?,head_sha=?
                WHERE branch=? AND intent=? AND (number IS NULL OR number=?)
                AND (status='sent' OR head_sha=?)""",
                (number, head_sha, branch, intent, number, head_sha),
            )
            require(row.rowcount == 1, "Superseded delivery or replaced PR")

    def suggest_base(self, project_id, repo_id, sha):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "INSERT OR IGNORE INTO base_requests VALUES (?,?,?)", (project_id, repo_id, sha)
            )
            return row.rowcount == 1


def apply(store, candidate, approval, grant_reader, transport, *, files):
    """Supply only trusted DB records. The transport owns credentials and refuses non-CAS updates."""
    require(approval and binding(candidate, grant_reader()) == approval, "Acceptance or target changed")
    data = dict(files)
    source = approval["source"]
    manifest = candidate["manifest"]
    hashes = file_map(data, source["directory"])
    require(
        hashes == manifest["files"] and digest(hashes) == manifest["tree_sha256"],
        "Files differ from approved candidate",
    )
    branch = "relay/" + digest([source["project_id"], source["repo_id"], approval["task"]])[:32]
    intent = digest(approval)
    plan = {
        "repo_id": source["repo_id"],
        "repo": source["repo"],
        "base": source["branch"],
        "base_sha": manifest["base_sha"],
        "head": branch,
        "intent": intent,
        "draft": False,
        "tree_sha256": manifest["tree_sha256"],
        "directory": source["directory"],
    }
    remote = transport.lookup(plan)
    if remote:
        require(
            all(remote[k] == plan[k] for k in ("repo_id", "repo", "head", "base", "draft")),
            "PR destination changed",
        )
    require(binding(candidate, grant_reader()) == approval, "Authorization changed")
    if store.reserve(branch, intent, remote) == "send":
        try:
            transport.write(plan, data, previous=remote)
        except (TimeoutError, ConnectionError):
            pass
        remote = transport.lookup(plan)
    if not remote or remote.get("intent") != intent:
        return {"status": "unknown", "intent": intent, "head": branch}
    require(
        all(
            remote.get(k) == plan[k] for k in ("repo_id", "repo", "base", "head", "draft", "tree_sha256")
        )
        and type(remote.get("number")) is int
        and remote["number"] > 0
        and re.fullmatch("[a-f0-9]{40}", remote["head_sha"]),
        "Mismatched PR receipt",
    )
    store.confirmed(branch, intent, remote["number"], remote["head_sha"])
    return {"status": "confirmed", "pr": remote, "intent": intent}


def integration_target(live):
    """Green checks are valid only for this exact merge tree, target tip, PR and dependencies."""
    fields = ("repo_id", "number", "base_sha", "head_sha", "merge_tree", "dependencies")
    require(all(live.get(k) for k in fields), "Incomplete integration target")
    require(
        all(re.fullmatch("[0-9a-f]{40}", live[key]) for key in ("base_sha", "head_sha", "merge_tree")),
        "Unpinned integration input",
    )
    require(
        type(live["repo_id"]) is int
        and type(live["number"]) is int
        and live["repo_id"] > 0
        and live["number"] > 0,
        "Invalid repository or PR",
    )
    return digest({k: live[k] for k in fields})


def merge_check(live, receipt):
    enforced = live.get("required_check") is True and live.get("strict") is True
    if live.get("conflict"):
        state = "conflict"
    elif not receipt or receipt.get("target") != integration_target(live):
        state = "pending"
    else:
        state = "passed" if receipt.get("passed") is True else "failed"
    return {"status": state, "required_check_verified": enforced}


def observe(store, source, grant_reader, transport, prior_main):
    """Events only trigger a fresh provider read. No merge, archive or deploy operation exists here."""
    authorize_source(source, grant_reader())
    current = transport.observe(source)
    authorize_source(source, grant_reader())
    require(
        current["repo_id"] == source["repo_id"] and current["branch"] == source["branch"],
        "Wrong observed repository",
    )
    require(re.fullmatch("[0-9a-f]{40}", current["main_sha"]), "Invalid target tip")
    state = current["state"]
    require(state in ("open", "closed", "merged", "absent"), "Unexpected PR state")
    if state == "merged":
        require(
            current.get("merged") is True
            and current.get("merged_at")
            and re.fullmatch("[0-9a-f]{40}", current.get("merge_sha") or ""),
            "Missing merge evidence",
        )
    else:
        require(not current.get("merged"), "Inconsistent PR state")
    moved = current["main_sha"] != prior_main
    refresh = moved and store.suggest_base(source["project_id"], source["repo_id"], current["main_sha"])
    return {"state": state, "main_sha": current["main_sha"], "suggest_new_base": refresh}
