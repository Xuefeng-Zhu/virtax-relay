"""Deterministic incident reducers. Persist the returned state and effects atomically in the control plane."""

from copy import deepcopy

from .hub.identity import digest


class IncidentError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise IncidentError(message)


def seconds(value):
    require(type(value) is int and value >= 0, "Expected nonnegative Unix seconds")
    return value


def rolling(points, now, *, since, incidents=(), overloaded=False, writer_generation=None):
    """One environment per call. Preserve slot metadata even after the underlying Point expires."""
    require(seconds(since) <= seconds(now), "Invalid window")
    require(len({p["id"] for p in points}) == len(points), "Ambiguous Point")
    scopes = {row.get("environment_id") for row in [*points, *incidents] if row.get("environment_id")}
    require(len(scopes) <= 1, "Mixed environments")
    width = 60 if overloaded else 10
    slot = now // 10 * 10
    start = (max(since, slot - 86400) + 9) // 10 * 10
    scheduled = set()
    held, usable, pending = set(), [], []
    seen = set()
    for p in points:
        at = seconds(p["at"])
        require(at <= now, "Future capture")
        kind = p["kind"]
        require(kind in ("scheduled", "incident", "manual"), "Unknown capture kind")
        planned = p.get("slot", at // 10 * 10)
        if kind == "scheduled":
            require(seconds(planned) % 10 == 0 and planned <= at, "Invalid slot")
            seen.add(planned)
        if p.get("pending"):
            pending.append(p)
            continue
        if p.get("ready") is not True or p.get("verified") is not True:
            continue
        # An older grant can reserve a slot without satisfying the new schedule.
        if kind == "scheduled" and p.get("current_schedule", True) and at < planned + 10:
            scheduled.add(planned)
        if p.get("retired"):
            continue
        usable.append(p)
        if p.get("references"):
            held.add(p["id"])
    usable.sort(key=lambda p: (p["at"], p["id"]), reverse=True)
    keep, buckets = set(), set()
    for p in usable:
        age = now - p["at"]
        if age >= 86400:
            continue
        period = 10 if age < 300 else 60 if age < 3600 else 900
        bucket = (period, p["at"] // period)
        if bucket not in buckets:
            keep.add(p["id"])
            buckets.add(bucket)

    pins, requests = {}, []
    for inc in sorted(incidents, key=lambda i: (i["first_at"], i["id"])):
        if inc.get("released"):
            continue
        incident_id = inc["id"]
        first = seconds(inc["first_at"])
        require(first <= now, "Future incident")
        generation = inc.get("production_generation")
        # A successor cut in the same second cannot establish a pre-failure state.
        # An explicit additional capture may still observe the new writer after recovery.
        before = next(
            (
                p["id"]
                for p in usable
                if p["at"] <= first
                and p.get("incident_id") != incident_id
                and (generation is None or p.get("generation") == generation)
            ),
            None,
        )
        extras = [
            p["id"]
            for p in usable
            if p["kind"] == "incident" and p.get("incident_id") == incident_id and p["at"] >= first
        ]
        already = any(p.get("incident_id") == incident_id and p["kind"] == "incident" for p in pending)
        held.update(extras)
        if before:
            held.add(before)
        pins[incident_id] = {"before": before, "additional": extras}
        if not extras and not already:
            requests.append(incident_id)
    gaps = [s for s in range(start, slot, 10) if s not in scheduled]
    total = len(range(start, slot, 10))
    due = slot >= since and slot not in seen and slot % width == 0
    capture = None
    # A late operation on a fenced predecessor remains visible for reconciliation.
    # It never reserves the successor's capture slot. Unknown ownership still blocks.
    if not any(
        writer_generation is None
        or type(p.get("generation")) is not int
        or not 0 < p["generation"] < writer_generation
        for p in pending
    ):
        if requests:
            capture = {"kind": "incident", "incident_id": requests[0]}
        elif due:
            capture = {"kind": "scheduled", "slot": slot}
    keep.update(held)
    return {
        "interval": width,
        "capture": capture,
        "pending": [p["id"] for p in pending],
        "pins": pins,
        "keep": sorted(keep),
        "release": sorted(p["id"] for p in usable if p["id"] not in keep),
        "since": start,
        "planned": total,
        "covered": total - len(gaps),
        "gaps": gaps,
    }


DEFAULTS = {"p1_objects": 3, "p0_objects": 25, "p1_seconds": 120, "p0_seconds": 600}
KINDS = {
    "host_down": "P0",
    "resource": "P3",
    "process_exit": "P1",
    "5xx": "P2",
    "missing_order": "P2",
    "sdk": "P2",
}
SCOPE = ("project_id", "environment_id", "service_id", "deployment_id")


def detect(probe):
    """Classify configured checks. Business comparisons need an authoritative expected set and deadline."""
    kind = probe["kind"]
    if kind in KINDS:
        return kind
    if kind == "pressure":
        return "resource" if probe["value"] >= probe["threshold"] else None
    if kind == "process":
        return "process_exit" if probe["running"] is False else None
    if kind == "http":
        return "5xx" if 500 <= probe["status"] < 600 else None
    if kind == "order_probe":
        require(probe.get("object_id") and probe.get("expected") is True, "Missing order identity")
        if seconds(probe["at"]) >= seconds(probe["due_at"]) and probe["observed"] is False:
            return "missing_order"
        return None
    raise IncidentError("Unknown signal")


def ingest(previous, signal, *, policy=None, writer_generation=None):
    """Reduce one authenticated observation into a scoped active episode. Ignore repeated event IDs."""
    kind = detect(signal)
    if not kind:
        return deepcopy(previous)
    now = seconds(signal["at"])
    scope = {key: signal[key] for key in SCOPE}
    require(
        all(isinstance(s, str) and s for s in [*scope.values(), signal["id"]]), "Invalid signal scope"
    )
    episode = [scope, signal.get("rule", kind)]
    # Keep the original key on the first writer, even across a controller upgrade.
    if writer_generation is not None and writer_generation > 1:
        episode.append(writer_generation)
    key = digest(episode)
    if previous is not None:
        require(previous["key"] == key, "Observation belongs to a different episode")
        if signal["id"] in previous["events"]:
            return deepcopy(previous)
    cfg = DEFAULTS | (policy or {})
    require(
        all(type(n) is int for n in cfg.values())
        and 1 < cfg["p1_objects"] <= cfg["p0_objects"]
        and 0 < cfg["p1_seconds"] <= cfg["p0_seconds"],
        "Invalid severity policy",
    )
    result = (
        deepcopy(previous)
        if previous
        else dict(
            **scope,
            key=key,
            id="inc_" + digest([key, signal["id"]])[:32],
            kind=kind,
            first_at=now,
            last_at=now,
            events=[],
            objects=[],
            severity=KINDS[kind],
            escalation_at=None,
            affected=0,
            duration=0,
        )
    )
    result["first_at"] = min(result["first_at"], now)
    result["last_at"] = max(result["last_at"], now)
    result["events"].append(signal["id"])
    if signal.get("object_id") is not None:
        require(type(signal["object_id"]) in (int, str), "Invalid business object")
        result["objects"] = sorted(set(result["objects"]) | {str(signal["object_id"])})
    # Only direct measurements of continuous impact can advance duration. Repeated notices cannot.
    impact = signal.get("affected", 1)
    require(type(impact) is int and impact >= 1, "Invalid affected count")
    result["affected"] = max(result["affected"], len(result["objects"]), impact)
    result["duration"] = max(result["duration"], seconds(signal.get("duration", 0)))
    level = min(result["severity"], KINDS[kind])
    for priority in ("p1", "p0"):
        if (
            result["affected"] >= cfg[priority + "_objects"]
            or result["duration"] >= cfg[priority + "_seconds"]
        ):
            level = min(level, priority.upper())
    if level in ("P0", "P1") and result["escalation_at"] is None:
        result["escalation_at"] = now
    result["severity"] = level
    return result


def schedule(incident, nodes, *, now, manual=False, recovery="pending", timeout=120):
    """Return idempotent intents only. Recheck safe capacity at dispatch and wait for the actual release."""
    now = seconds(now)
    level = incident["severity"]
    require(level in ("P0", "P1", "P2", "P3") and type(manual) is bool, "Invalid severity or trigger")
    require(recovery in ("pending", "failed", "intervention", "succeeded"), "Invalid recovery state")
    actions = []

    def emit(action, **kwargs):
        key = incident["id"] + ":" + action
        if key not in incident.get("issued", ()):
            actions.append({"key": key, "action": action, **kwargs})

    urgent = level == "P0"
    automatic = level in ("P0", "P1")
    if level == "P1":
        emit("notify")
        urgent = recovery in ("failed", "intervention") or (
            recovery == "pending" and now - incident["escalation_at"] >= seconds(timeout)
        )
    if urgent:
        emit("page")
    if automatic and recovery == "pending":
        emit("recover")
    mode = "evidence_only"
    if (
        automatic
        or manual
        or incident.get("manual_requested") is True
        or incident.get("investigation_id")
    ):
        mode = "queued"
        candidates = sorted(
            (
                n
                for n in nodes
                if n.get("pool") == "development"
                and n.get("isolated") is True
                and n.get("healthy") is True
                and n.get("production") is False
                and n.get("host")
                and n["host"] != incident.get("production_host")
                and type(n.get("valid_until")) is int
                and n["valid_until"] > now
            ),
            key=lambda n: n["id"],
        )
        available = next((n for n in candidates if type(n.get("free")) is int and n["free"] > 0), None)
        if incident.get("investigation_id"):
            mode = "assigned"
        elif available:
            mode = "ready"
            emit("investigate", node_id=available["id"])
        else:
            victim = next(
                (
                    (n, t)
                    for n in candidates
                    for t in n.get("tasks", ())
                    if t.get("interruptible") is True and t.get("safe_step") is True
                ),
                None,
            )
            if victim:
                emit("hibernate", node_id=victim[0]["id"], task_id=victim[1]["id"])
    return {"investigation": mode, "actions": actions, "urgent": urgent}


STATES = {
    "ready",
    "pending",
    "queued",
    "shipped",
    "incompatible",
    "failed",
    "missing",
    "accepted",
    "rejected",
}


def inspect_fork(original, restored):
    """Verify a trusted platform observation, never edit the protected source or return its raw bytes."""
    reasons = []
    for field in ("protected", "verified", "ready"):
        if original.get(field) is not True:
            reasons.append(field)
    for field in ("point_id", "memory", "revision"):
        if not original.get(field) or restored.get(field) != original[field]:
            reasons.append(field)
    disks = original.get("disks", {})
    if not (
        isinstance(disks, dict)
        and {"boot", "postgres", "redis"} <= disks.keys()
        and all(disks.values())
        and restored.get("disks") == disks
    ):
        reasons.append("disks")
    for field in ("postgres", "redis", "pending"):
        if field not in original or original[field] is None or original[field] != restored.get(field):
            reasons.append(field)
    if not isinstance(original.get("pending"), list):
        reasons.append("missing_queue_evidence")
    for flag in (
        "isolated",
        "egress_denied",
        "diagnostics",
        "source_readonly",
        "production_credentials_blocked",
    ):
        if restored.get(flag) is not True:
            reasons.append(flag)
    prior, blocked = original.get("connections"), restored.get("blocked_connections")
    if not (
        isinstance(prior, list)
        and isinstance(blocked, list)
        and all(isinstance(c, str) and c for c in [*prior, *blocked])
        and set(prior) <= set(blocked)
    ):
        reasons.append("connections")
    observed = original.get("clock_ms")
    fork_clock = restored.get("clock_ms")
    delta = None
    if type(observed) is int and type(fork_clock) is int:
        delta = fork_clock - observed
    else:
        reasons.append("clock")
    ttl = original.get("ttl_ms")
    current = restored.get("ttl_ms")
    ttl_status = (
        "unknown"
        if not isinstance(ttl, dict) or not isinstance(current, dict)
        else ("unchanged" if ttl == current else "changed")
    )
    changes = []
    if original.get("sync_receiver_required") is True:
        if restored.get("sync_receiver_required") is False:
            changes.append("production_sync_disabled_in_copy")
        else:
            reasons.append("production_sync_not_detached")
    pg, cache = original.get("postgres", {}), original.get("redis", {})
    require(isinstance(pg, dict) and isinstance(cache, dict), "Expected keyed order observations")
    orders = {}
    for key in pg.keys() | cache.keys():
        if not isinstance(key, str) or not key.isascii() or not key.isdigit() or len(key) > 16:
            continue

        def state(data):
            value = data.get(key, "missing")
            return value if isinstance(value, str) and value in STATES else "redacted"

        orders[key] = {"postgres": state(pg), "redis": state(cache)}
    return {
        "investigable": not reasons,
        "reasons": reasons,
        "evidence_digest": digest(original),
        "revision_digest": digest(original.get("revision")),
        "clock_delta_ms": delta,
        "ttl": ttl_status,
        "differences": changes,
        "capture_gaps": [seconds(gap) for gap in original.get("gaps", [])],
        "connection_count": len(prior) if isinstance(prior, list) else None,
        "pending_count": len(original["pending"]) if isinstance(original.get("pending"), list) else None,
        "orders": orders if not reasons else {},
    }


def diagnose(evidence, tool, *, order_id=None):
    """Only permit predefined projections of already sanitized, read-only observations."""
    require(evidence.get("investigable") is True, "Unverified fork")
    if tool == "order":
        require(type(order_id) is int and order_id > 0, "Expected order ID")
        row = evidence["orders"].get(str(order_id))
        require(row is not None, "Unknown order")
        return dict(row)
    require(order_id is None, "Unexpected operand")
    if tool == "summary":
        return {
            k: deepcopy(evidence[k])
            for k in (
                "evidence_digest",
                "revision_digest",
                "clock_delta_ms",
                "ttl",
                "differences",
                "capture_gaps",
                "connection_count",
                "pending_count",
            )
        }
    if tool == "queue":
        return {
            "pending": evidence["pending_count"],
            "disagreements": sum(row["postgres"] != row["redis"] for row in evidence["orders"].values()),
        }
    raise IncidentError("Unsupported tool")


def _request(request):
    # Reject unknown semantic fields. Metadata is omitted rather than included in matching or storage.
    require(
        isinstance(request, dict)
        and set(request)
        <= {
            "operation",
            "order_id",
            "format",
            "headers",
            "trace_id",
            "attempt",
            "authorization",
        },
        "Operation outside recording policy",
    )
    require(
        request.get("operation") in ("ship", "lookup")
        and type(request.get("order_id")) is int
        and 0 < request["order_id"] < 10**16
        and type(request.get("format")) is int
        and request["format"] in (1, 2),
        "Invalid operation",
    )
    return {k: request[k] for k in ("operation", "order_id", "format")}


def record(request, response):
    require(
        isinstance(response, dict)
        and type(response.get("status")) is int
        and 100 <= response["status"] <= 599
        and isinstance(response.get("state"), str)
        and response["state"] in STATES,
        "Response outside recording policy",
    )
    return {"request": _request(request), "response": {k: response[k] for k in ("status", "state")}}


def replay(request, records, *, allow_mock=False):
    try:
        query = _request(request)
    except IncidentError:
        return {"mode": "blocked", "reason": "policy"}
    matches = [r for r in records if r.get("request") == query]
    if len(matches) > 1:
        return {"mode": "blocked", "reason": "ambiguous"}
    if not matches:
        if allow_mock is True:
            return {"mode": "mock", "response": {"status": 503, "state": "failed"}}
        return {"mode": "blocked", "reason": "unmatched"}
    try:
        response = record(query, matches[0].get("response"))["response"]
    except IncidentError:
        return {"mode": "blocked", "reason": "invalid recording"}
    return {"mode": "replay", "response": response}


def local_call(evidence, request, records, *, origin, phase, allow_mock=False):
    """No external transport is available. In-flight requests cannot infer successful delivery."""
    if evidence.get("investigable") is not True or origin not in ("new", "retry", "cron"):
        return {"mode": "blocked", "reason": "isolation"}
    if phase not in ("before", "waiting", "after"):
        return {"mode": "blocked", "reason": "phase"}
    return replay(request, records, allow_mock=allow_mock is True and phase == "before")
