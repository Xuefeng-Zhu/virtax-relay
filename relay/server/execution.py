"""Shared execution contract. Projections have no authority to dispatch operations."""

import copy

WORKFLOW_VERSION = 1

_LIVE_TRANSITIONS = {
    ("review", "approve"): "approved",
    ("approved", "generate"): "generating",
    ("prepared", "dispatch"): "running",
    ("tested", "select"): "selected",
}

_STATUS_BY_STAGE = {
    "queued": "queued",
    "running": "running",
    "generating": "running",
    "blocked": "blocked",
    "held": "held",
    "review": "review",
    "tested": "review",
    "selected": "completed",
}

_CHECKPOINT_FIELDS = ("id", "kind", "readiness", "branch_id", "generation", "restored_verified")


def workstream_plan(repair: bool) -> dict:
    plan = {
        "review": [],
        "prepare": ["review"],
        "A1": ["prepare"],
        "B1": ["prepare"],
    }
    if repair:
        plan["B2"] = ["B1"]
    plan["select"] = ["A1", "B2" if repair else "B1"]
    plan["draft"] = ["select"]
    return plan


def next_live_stage(stage: str, action: str) -> str:
    try:
        return _LIVE_TRANSITIONS[(stage, action)]
    except KeyError:
        raise ValueError(f"unsupported live transition: {stage!r} {action!r}") from None


def operation_intent(run_id: str, kind: str, key: str, params: dict) -> dict:
    identifiers = (run_id, kind, key)
    if not all(isinstance(value, str) and value.strip() for value in identifiers):
        raise ValueError("run_id, kind and key must be non-empty identifiers")
    return {
        "run_id": run_id,
        "kind": kind,
        "request_key": key,
        "params": copy.deepcopy(params),
        "status": "queued",
    }


def _project_branches(report: dict) -> list[dict]:
    """Project the allowlisted branch and attempt fields from a report."""
    raw_branches = report.get("branches")
    if not isinstance(raw_branches, list):
        return []

    branches = []
    for raw_branch in raw_branches:
        branch = raw_branch if isinstance(raw_branch, dict) else {}
        raw_attempts = branch.get("attempts")
        if not isinstance(raw_attempts, list):
            raw_attempts = []

        attempts = []
        for number, raw_attempt in enumerate(raw_attempts, start=1):
            attempt = raw_attempt if isinstance(raw_attempt, dict) else {}
            checks = attempt.get("checks")
            if not isinstance(checks, list):
                checks = []

            attempts.append(
                {
                    "number": number,
                    "sha256": attempt.get("sha256"),
                    "passed": attempt.get("passed") is True,
                    "checks_passed": sum(
                        1 for check in checks if isinstance(check, dict) and check.get("passed") is True
                    ),
                    "checks_total": len(checks),
                }
            )

        branches.append(
            {
                "id": branch.get("id"),
                "name": branch.get("name"),
                "generation": branch.get("generation"),
                "attempts": attempts,
            }
        )

    return branches


def observed_checkpoint(operation: dict) -> str | None:
    if operation.get("status") != "succeeded":
        return None

    kind = operation.get("kind")
    if kind == "restore":
        params = operation.get("params")
        if not isinstance(params, dict):
            return None
        checkpoint_id = params.get("checkpoint_id")
    elif kind == "worker_loss":
        result = operation.get("result")
        if (
            not isinstance(result, dict)
            or result.get("shared_ready") is not True
            or not result.get("generation")
        ):
            return None
        checkpoint_id = result.get("checkpoint_id")
    else:
        return None

    if isinstance(checkpoint_id, str) and checkpoint_id:
        return checkpoint_id
    return None


def checkpoint_origin(
    provider: str | None,
    point: dict,
    resource: dict | None,
) -> tuple[str, str]:
    simulated = point.get("simulated")

    if provider == "emulator" and (simulated is True or simulated is None):
        kind = "emulator-point"
    elif provider == "virtax" and simulated is False:
        kind = "virtax-point"
    else:
        kind = "unknown"

    if resource is None:
        return kind, "unknown"
    if resource.get("destroyed") is True:
        return kind, "released"
    if resource.get("removing") is True:
        return kind, "removing"
    if simulated is None or kind == "unknown":
        return kind, "unknown"
    if kind == "emulator-point" and simulated is True and point.get("shared_ready") is True:
        return kind, "shared-ready"
    return kind, "local"


def selected_branch(selected: dict | None, branch: dict) -> dict | None:
    if selected is None:
        return None

    branch_id = branch.get("id")
    if not branch_id or selected.get("branch_id") != branch_id:
        return None

    generation = selected.get("generation")
    if (
        not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation <= 0
        or generation != branch.get("generation")
    ):
        return None

    sha256 = selected.get("sha256")
    if not sha256 or sha256 != (branch.get("state") or {}).get("sha256"):
        return None

    return {"branch": branch.get("name"), "sha256": sha256}


def fleet_checkpoints(state: dict) -> list[dict]:
    """Project checkpoint readiness, restore verification, and pending captures."""
    raw_resources = state.get("resources")
    if not isinstance(raw_resources, list):
        raw_resources = []
    resources = {
        resource.get("id"): resource for resource in raw_resources if isinstance(resource, dict)
    }

    raw_operations = state.get("operations")
    if not isinstance(raw_operations, list):
        raw_operations = []

    restored_checkpoint_ids = set()
    pending_captures = []
    for operation in raw_operations:
        if not isinstance(operation, dict):
            continue

        params = operation.get("params")
        if not isinstance(params, dict):
            params = {}
        kind = operation.get("kind")
        status = operation.get("status")
        if restored := observed_checkpoint(operation):
            restored_checkpoint_ids.add(restored)

        if kind == "checkpoint" and status in {"pending", "running", "queued"}:
            pending_captures.append(
                {
                    "id": operation.get("id"),
                    "branch_id": params.get("branch_id"),
                    "generation": params.get("generation"),
                    "kind": "capture",
                    "readiness": "requested",
                    "restored_verified": False,
                }
            )

    raw_checkpoints = state.get("checkpoints")
    if not isinstance(raw_checkpoints, list):
        raw_checkpoints = []

    checkpoints = []
    for raw_checkpoint in raw_checkpoints:
        checkpoint = raw_checkpoint if isinstance(raw_checkpoint, dict) else {}
        resource = resources.get(checkpoint.get("point_id"))
        kind, readiness = checkpoint_origin(state.get("provider"), checkpoint, resource)
        checkpoints.append(
            {
                "id": checkpoint.get("id"),
                "branch_id": checkpoint.get("branch_id"),
                "generation": checkpoint.get("generation"),
                "kind": kind,
                "readiness": readiness,
                "restored_verified": checkpoint.get("id") in restored_checkpoint_ids,
            }
        )

    return checkpoints + pending_captures


def _project_checkpoints(source: str, report: dict, extra: dict) -> list:
    checkpoints = [
        {field: checkpoint.get(field) for field in _CHECKPOINT_FIELDS}
        for checkpoint in (extra.get("checkpoints") or [])
    ]
    point = report.get("point")
    if source == "live" and point and report.get("mode") == "virtax":
        if not isinstance(point, dict):
            point = {"id": point} if isinstance(point, str) else {}
        checkpoints.append(
            {
                "id": point.get("id"),
                "kind": point.get("kind") or "virtax-point",
                "readiness": "released",
                "restored_verified": True,
                "branch_id": point.get("branch_id"),
                "generation": point.get("generation"),
            }
        )
    return checkpoints


def _project_events(events: list | None) -> list:
    projected = []
    for index, event in enumerate(events or [], 1):
        seq = event.get("seq")
        at = event.get("at")
        projected.append(
            {
                "seq": index if seq is None else seq,
                "kind": event.get("kind"),
                "at": event.get("at_ms") if at is None else at,
            }
        )
    return projected


def snapshot(
    run_id: str,
    source: str,
    stage: str,
    *,
    spec: dict | None = None,
    report: dict | None = None,
    events: list | None = None,
    selected: dict | None = None,
    **extra,
) -> dict:
    if source not in {"workstream", "live", "fleet"}:
        raise ValueError("source must be 'workstream', 'live' or 'fleet'")

    spec = spec or {}
    report = report or {}
    if source in {"fleet", "workstream"} and extra.get("status"):
        status = extra["status"]
    else:
        status = _STATUS_BY_STAGE.get(stage, "waiting")

    if source == "workstream":
        runtime = "local-fork"
    elif source == "live":
        runtime = "private-handoff"
    else:
        runtime = extra.get("runtime") or "unknown"

    return {
        "run_id": run_id,
        "source": source,
        "workflow_version": WORKFLOW_VERSION,
        "stage": stage,
        "status": status,
        "spec_digest": spec.get("digest"),
        "spec_version": spec.get("number"),
        "revision": extra.get("revision"),
        "runtime": runtime,
        "capabilities": list(extra.get("capabilities") or []),
        "branches": _project_branches(report),
        "checkpoints": _project_checkpoints(source, report, extra),
        "events": _project_events(events),
        "selected": None
        if selected is None
        else {
            "branch": selected.get("branch"),
            "sha256": selected.get("sha256"),
        },
    }


def fleet_snapshot(job: dict, state: dict, events: list) -> dict:
    """Project a scoped, consistent job read. Do not grant actions from observations."""
    branches = []
    selected = None
    for branch in state["branches"]:
        item = {k: branch[k] for k in ("id", "name", "generation")}
        state_at_head = branch["state"]
        tests = state_at_head.get("tests", [])
        if tests and state_at_head.get("sha256"):
            item["attempts"] = [
                {
                    "sha256": state_at_head["sha256"],
                    "passed": all(t.get("passed") is True for t in tests),
                    "checks": tests,
                }
            ]
        branches.append(item)
        selected = selected or selected_branch(state["selected"], branch)

    return snapshot(
        state["id"],
        "fleet",
        job["stage"],
        status=job["status"],
        runtime="local-python" if state["task"] == "invoice" else state["provider"],
        report=dict(branches=branches),
        events=events,
        selected=selected,
        capabilities=job["actions"],
        checkpoints=fleet_checkpoints(state),
    )
