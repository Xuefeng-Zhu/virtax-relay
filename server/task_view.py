"""Read-only additive projection for governed workflow streams."""

from __future__ import annotations

import re
from . import factory_binding

_HEX64 = re.compile(r"[0-9a-f]{64}")
_WS_ID = re.compile(r"ws_[0-9a-f]{32}")


def _unknown(sid: str, rev: str) -> dict:
    return {
        "id": sid,
        "project": "vercel/ms",
        "revision": rev,
        "blueprint": "fortnight",
        "blueprint_version": 1,
        "environment": "local-fork",
        "state": "unknown",
        "lane": "review",
        "run_ids": [],
        "delivery": "none",
    }


def _selected_ok(v: dict) -> bool:
    rid, ab, rep, sel = v.get("run_id"), v.get("approved_by"), v.get("report"), v.get("selection")
    if not (isinstance(rid, str) and rid and isinstance(ab, str) and ab):
        return False
    if not isinstance(rep, dict) or rep.get("mode") != "local-fork" or not isinstance(sel, dict):
        return False
    branch, sha = sel.get("branch"), sel.get("sha256")
    if branch not in ("A", "B") or not isinstance(sha, str) or not _HEX64.fullmatch(sha):
        return False
    branches = rep.get("branches")
    if not isinstance(branches, list):
        return False
    named = [e for e in branches if isinstance(e, dict) and e.get("name") == branch]
    if len(named) != 1:
        return False
    attempts = named[0].get("attempts")
    if not isinstance(attempts, list) or not attempts:
        return False
    final = attempts[-1]
    return isinstance(final, dict) and final.get("passed") is True and final.get("sha256") == sha


def task_view(stream: dict, revision: str) -> dict:
    sid, vnum, versions = stream.get("id"), stream.get("version"), stream.get("versions")
    if not isinstance(sid, str) or not _WS_ID.fullmatch(sid):
        return _unknown("", revision)
    if (
        not isinstance(vnum, int)
        or isinstance(vnum, bool)
        or vnum <= 0
        or not isinstance(versions, list)
    ):
        return _unknown(sid, revision)
    matches = [
        v
        for v in versions
        if isinstance(v, dict)
        and isinstance(v.get("number"), int)
        and not isinstance(v.get("number"), bool)
        and v.get("number") > 0
        and v.get("number") == vnum
    ]
    if len(matches) != 1:
        return _unknown(sid, revision)
    cur, stage = matches[0], matches[0].get("stage")
    if not isinstance(stage, str):
        return _unknown(sid, revision)

    run_ids, seen = [], set()
    for v in sorted(
        (
            v
            for v in versions
            if isinstance(v, dict)
            and isinstance(v.get("number"), int)
            and not isinstance(v.get("number"), bool)
        ),
        key=lambda v: v["number"],
    ):
        rid = v.get("run_id")
        if isinstance(rid, str) and rid and rid not in seen:
            seen.add(rid)
            run_ids.append(rid)

    state, lane, delivery = stage, "review", "none"
    if stage in ("review", "approved"):
        lane = "planning"
    elif stage == "queued":
        lane = "backlog"
    elif stage == "running":
        spent = cur.get("spent")
        lane = (
            "verifying"
            if isinstance(spent, int) and not isinstance(spent, bool) and spent > 0
            else "implementing"
        )
        if cur.get("field_id") == "nextTask":
            last = next(
                (e.get("tag") for e in reversed(cur.get("events", [])) if e.get("kind") == "flow_phase"),
                None,
            )
            lane = "verifying" if last in ("retest", "retest2", "verify") else "implementing"
    elif stage == "selected":
        if _selected_ok(cur):
            state, lane, delivery = "selected", "done", "draft_ready"
        else:
            state = "unknown"
    elif stage not in ("tested", "blocked", "held", "superseded"):
        state = "unknown"

    return {
        "id": sid,
        "project": "vercel/ms",
        "revision": revision,
        "blueprint": "fortnight",
        "blueprint_version": 1,
        "environment": "local-fork",
        "state": state,
        "lane": lane,
        "run_ids": run_ids,
        "delivery": delivery,
        **factory_binding.describe(cur),
    }
