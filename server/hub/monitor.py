"""Per-project control loop. Notifications, recovery and captures have independent workers."""

from psycopg.types.json import Jsonb

from ..hub_incidents import inspect_fork, rolling, schedule
from . import capacity, investigation, pressure
from .catalog import environment, record
from .development import note
from .identity import digest, grant, require
from .jobs import enqueue
from .lifecycle import epoch, fork, point
from .retention import pin


def _capabilities(db, access):
    require(grant(db, access.actor_id, access.project_id, "owner") == access)
    return {
        r["feature"]: r["epoch"]
        for r in db.execute(
            "SELECT feature,epoch FROM hub_feature WHERE project_id=%s AND enabled FOR SHARE",
            (access.project_id,),
        )
    }


def _seconds(db):
    return db.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS t").fetchone()["t"]


def _incident_attempt(db, pid, eid, iid, key):
    previous = require(
        db.execute(
            """SELECT operation_id,status FROM hub_outbox WHERE request_key=%s AND project_id=%s
        AND action='capture' AND incident_id=%s AND receipt IS NULL FOR UPDATE""",
            (key, pid, iid),
        ).fetchone()
    )
    if previous["status"] == "dispatched":
        # Older workers left a rejected claim bound to the incident. Only
        # a terminal claim refusal can be repaired without an SDK lookup.
        rejected = require(
            db.execute(
                """SELECT o.* FROM hub_operation o JOIN dw_steps s ON s.run_id=o.id
            WHERE o.id=%s AND o.project_id=%s AND o.environment_id=%s AND o.status='denied'
            AND o.kind='capture' AND o.intent->>'incident_id'=%s
            AND s.name='hub.capture' AND s.status='failed' AND s.attempt=1 AND s.error='Problem' FOR UPDATE OF o""",
                (previous["operation_id"], pid, eid, iid),
            ).fetchone()
        )
        pressure.release_unsent(db, rejected)
    else:
        require(previous["status"] == "queued")
    return key + "/after/" + previous["operation_id"] if previous["operation_id"] else key


def captures(db, access, *, overloaded=False, now=None, health=None):
    """Run independently from response. Use actual capture times for coverage, not dispatch times."""
    pid = access.project_id
    features = _capabilities(db, access)
    if "investigation" not in features:
        return None
    rolling_epoch = features.get("rolling_snapshots")
    env = environment(db, pid, lock=True)
    eid = env["id"]
    if env["status"] != "ready" or not env["revision_id"]:
        return None
    now = _seconds(db) if now is None else now
    last = db.execute("SELECT * FROM hub_monitor WHERE environment_id=%s", (eid,)).fetchone()
    require(not last or last["observed_at"] <= now, 409, "clock", "Collector clock moved backwards")
    # A queued job from an old opt-in cannot pass dispatch. It must not
    # postpone an incident. In-flight and ambiguous cuts still block overlap.
    snapshots = db.execute(
        """SELECT coalesce(p.id,c.operation_id) AS id,c.kind,c.slot,c.incident_id,o.generation,
        coalesce(floor(extract(epoch FROM p.captured_at))::bigint,c.slot) AS at,
        p.status IN ('ready','removing','removed') AS ready,
        o.status='completed' AND o.receipt->>'point_id'=p.id AS verified,
        o.status IN ('running','held') OR (o.status='queued' AND
            (c.kind<>'scheduled' OR o.intent->>'rolling_epoch'=%s::text)) AS pending,
        p.status IN ('removing','removed') OR p.expires_at<=clock_timestamp() AS retired,
        EXISTS(SELECT 1 FROM hub_point_pin WHERE point_id=p.id) AS references
        FROM hub_capture c JOIN hub_operation o ON o.id=c.operation_id LEFT JOIN hub_point p ON c.point_id=p.id
        WHERE c.environment_id=%s AND (c.slot>=%s OR p.status='ready' OR o.status IN ('queued','running','held'))""",
        (rolling_epoch, eid, now - 86400),
    ).fetchall()
    incidents = [
        r["internal"]
        for r in db.execute(
            """SELECT internal FROM hub_incident
        WHERE environment_id=%s AND status<>'closed' AND internal ? 'first_at'""",
            (eid,),
        )
    ]
    # Only count slots from the current opt-in. Retention and incident pins
    # still use the complete Point history, including prior scheduled captures.
    since = now
    if rolling_epoch is not None and last and last["rolling_epoch"] == rolling_epoch:
        since = last["since_at"]
    mode, reason = (
        ("normal", None)
        if health is None
        else pressure.decide(health, env_id=eid, generation=env["generation"], now=now)
    )
    if isinstance(health, dict) and (
        health.get("revision_id", env["revision_id"]) != env["revision_id"]
        or ("feature_epoch" in health and health["feature_epoch"] != epoch(db, pid, "capture"))
    ):
        mode, reason = "pause", "identity_mismatch"
    if overloaded and mode == "normal":
        mode, reason = "slow", "load"
    sampled = health.get("observed_at") if isinstance(health, dict) else None
    if type(sampled) is not int or not 0 <= now - sampled <= 10 or sampled < 0:
        sampled = None
    veto, healthy, phase = pressure.recovery(last, env["generation"], sampled, mode, reason, snapshots)
    if rolling_epoch is not None and phase and mode != "pause":
        # A valid current observation can still admit an incident capture.
        mode, reason = "slow", "latency_recovery" if phase == "quiet" else "latency_probe"
    result = rolling(
        snapshots,
        now,
        since=since,
        incidents=incidents,
        overloaded=mode != "normal",
        writer_generation=env["generation"],
    )
    result.update(capture_mode=mode, pause_reason=reason)
    candidate = result["capture"]
    if mode == "pause" or (
        candidate
        and candidate["kind"] == "scheduled"
        and (
            rolling_epoch is None
            or not pressure.scheduled_allowed(veto, healthy, sampled, candidate["slot"])
        )
    ):
        result["capture"] = None
    if rolling_epoch is None:
        result["interval"] = None
    db.execute(
        """INSERT INTO hub_monitor(environment_id,since_at,observed_at,interval_seconds,gaps,
           capture_mode,pause_reason,generation,sampled_at,planned,latency_veto_at,healthy_since,rolling_epoch)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(environment_id) DO UPDATE SET
           since_at=excluded.since_at,rolling_epoch=excluded.rolling_epoch,
           observed_at=excluded.observed_at,interval_seconds=excluded.interval_seconds,gaps=excluded.gaps,
           capture_mode=excluded.capture_mode,pause_reason=excluded.pause_reason,
           generation=excluded.generation,sampled_at=excluded.sampled_at,planned=excluded.planned,
           latency_veto_at=excluded.latency_veto_at,healthy_since=excluded.healthy_since""",
        (
            eid,
            since,
            now,
            result["interval"] or 0,
            Jsonb(result["gaps"]),
            mode,
            reason,
            env["generation"],
            sampled,
            result["planned"],
            veto,
            healthy,
            rolling_epoch,
        ),
    )
    for iid, pins in result["pins"].items():
        if pins["before"]:
            pin(db, pid, pins["before"], iid, "before")
        for snap in pins["additional"]:
            pin(db, pid, snap, iid, "additional")
    for snap in result["release"]:
        db.execute(
            """UPDATE hub_point SET expires_at=clock_timestamp() WHERE id=%s AND environment_id=%s
            AND expires_at IS NULL AND NOT EXISTS(SELECT 1 FROM hub_point_pin WHERE point_id=%s)""",
            (snap, eid, snap),
        )
    request = result["capture"]
    if not request:
        return result
    iid = request.get("incident_id")
    slot = request.get("slot", now)
    key = iid + ":capture" if iid else f"slot/{eid}/{slot}"
    attempt = _incident_attempt(db, pid, eid, iid, key) if iid else key
    intent = dict(request, revision_id=env["revision_id"], watch_pressure=health is not None)
    if request["kind"] == "scheduled":
        intent["rolling_epoch"] = rolling_epoch
    oid = enqueue(db, access, attempt, "capture", eid, intent)
    db.execute(
        "INSERT INTO hub_capture(operation_id,environment_id,kind,slot,incident_id) VALUES (%s,%s,%s,%s,%s)",
        (oid, eid, request["kind"], slot, iid),
    )
    if iid:
        db.execute(
            "UPDATE hub_outbox SET status='dispatched',operation_id=%s WHERE request_key=%s AND project_id=%s",
            (oid, key, pid),
        )
    return dict(result, operation_id=oid)


def snapshot_status(db, production):
    """Disabled periods have no scheduled denominator or coverage gaps."""
    row = db.execute(
        """SELECT m.*,f.epoch AS active_epoch FROM hub_monitor m
        JOIN hub_feature i ON i.project_id=%s AND i.feature='investigation' AND i.enabled
        LEFT JOIN hub_feature f ON f.project_id=i.project_id AND f.feature='rolling_snapshots' AND f.enabled
        WHERE m.environment_id=%s AND m.planned IS NOT NULL""",
        (production["project_id"], production["id"]),
    ).fetchone()
    if not row or (row["active_epoch"] is not None and row["active_epoch"] != row["rolling_epoch"]):
        return None
    scheduled = row["active_epoch"] is not None
    periods = []
    gaps = row["gaps"] if scheduled else []
    planned = row["planned"] if scheduled else 0
    for slot in gaps:
        if periods and periods[-1]["end"] == slot:
            periods[-1]["end"] += 10
        else:
            periods.append({"start": slot, "end": slot + 10})
    now = _seconds(db)
    stale = (
        row["generation"] != production["version"]
        or not 0 <= now - row["observed_at"] <= 10
        or (row["sampled_at"] is not None and not 0 <= now - row["sampled_at"] <= 10)
    )
    return dict(
        mode=row["capture_mode"] if scheduled else "incident",
        reason=row["pause_reason"],
        interval_seconds=row["interval_seconds"] if scheduled else None,
        observed_at=row["observed_at"],
        stale=stale,
        planned=planned,
        covered=planned - len(gaps),
        gap_count=len(periods),
        gaps=periods[-20:][::-1],
    )


def _investigation(db, access, inc, effect, nodes, now):
    pid, iid = access.project_id, inc["id"]
    # A previously safe node may have been reassigned since observation.
    free = capacity.available(db, nodes, [inc["internal"]["production_host"]], now)
    fresh = schedule(dict(inc["internal"], issued=[]), free, now=now, recovery=inc["recovery"])
    assignment = next((a for a in fresh["actions"] if a["action"] == "investigate"), None)
    if not assignment or not inc["internal"].get("production_host"):
        return None
    node = assignment["node_id"]
    selected = db.execute(
        """SELECT p.id FROM hub_point p JOIN hub_point_pin r ON p.id=r.point_id
        WHERE p.project_id=%s AND p.environment_id=%s AND r.owner_id=%s AND r.kind IN ('before','additional')
        AND p.status='ready' AND p.revision_id=%s AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
        ORDER BY (p.generation=%s) DESC,(r.kind='additional') DESC,p.captured_at DESC,p.id
        LIMIT 1 FOR SHARE OF p""",
        (
            pid,
            inc["environment_id"],
            iid,
            inc["incident_version"],
            inc["internal"].get("production_generation", 1),
        ),
    ).fetchone()
    if not selected:
        return None
    snap = selected["id"]
    with db.transaction() as allocation:
        target = fork(db, pid, "investigation", "Investigation " + iid, snap)
        # Recheck under the host lock against physical capacity, before any external effect.
        if not capacity.reserve(db, nodes, [inc["internal"]["production_host"]], now, node, target):
            from psycopg import Rollback

            raise Rollback(allocation)
    reservation = db.execute(
        "SELECT host_id FROM hub_capacity WHERE environment_id=%s", (target,)
    ).fetchone()
    if not reservation:
        return None
    db.execute(
        "INSERT INTO hub_investigation(incident_id,environment_id,point_id,node_id) VALUES (%s,%s,%s,%s)",
        (iid, target, snap, node),
    )
    return enqueue(
        db,
        access,
        effect["request_key"] + "/" + target,
        "investigate",
        target,
        dict(
            incident_id=iid,
            node_id=node,
            target_host=reservation["host_id"],
            point_id=snap,
            production_host=inc["internal"]["production_host"],
        ),
    )


def _hibernate(db, access, inc, effect, nodes, now):
    from .development import command
    from .models import Action

    # A signal alone is not permission to evict a running editor. The project
    # must own the paused task, and the live inventory must still match.
    intent = effect["intent"]
    victim = intent["task_id"]
    plan = schedule(dict(inc["internal"], issued=[]), nodes, now=now, recovery=inc["recovery"])
    if intent not in plan["actions"]:
        return None
    entry = next(
        (t for n in nodes if n["id"] == intent["node_id"] for t in n["tasks"] if t["id"] == victim), None
    )
    if not entry or entry.get("project_id") != access.project_id:
        return None
    task = db.execute(
        """SELECT t.* FROM hub_task t JOIN hub_environment e ON e.id=t.environment_id
        WHERE t.project_id=%s AND t.id=%s AND t.status='plan_review' AND e.kind='task'
        AND e.id=%s AND e.generation=%s AND e.status='ready' FOR UPDATE OF t,e SKIP LOCKED""",
        (access.project_id, victim, entry.get("environment_id"), entry.get("generation")),
    ).fetchone()
    if not task:
        return None
    command(db, access, task, Action(action="suspend", version=task["version"]), effect["request_key"])
    return record(db, access.project_id, "tasks", victim)["run_id"]


def respond(db, access, iid, *, nodes=(), now=None):
    """One incident per transaction. No dependency on the capture worker or on available dev capacity."""
    features = _capabilities(db, access).keys()
    pid = access.project_id
    inc = record(db, pid, "incidents", iid, lock=True)
    if inc["status"] == "closed":
        return {}
    env = environment(db, pid, inc["environment_id"])
    require(env["kind"] == "production")
    now = _seconds(db) if now is None else now
    internal = inc["internal"]
    protected = {internal.get("production_host"), env["observed"].get("host")}
    nodes = [dict({"tasks": []}, **n) for n in nodes]
    raw_nodes = capacity.eligible(nodes, protected, now)
    nodes = capacity.available(db, raw_nodes, protected, now)
    effects = schedule(
        internal, nodes if internal.get("production_host") else (), now=now, recovery=inc["recovery"]
    )
    for action in effects["actions"]:
        db.execute(
            """INSERT INTO hub_outbox(project_id,incident_id,request_key,action,intent)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (pid, iid, action["key"], action["action"], Jsonb(action)),
        )
    internal["issued"] = sorted(set(internal.get("issued", ())) | {a["key"] for a in effects["actions"]})
    db.execute("UPDATE hub_incident SET internal=%s WHERE id=%s", (Jsonb(internal), iid))
    dispatched = {}
    for effect in db.execute(
        """SELECT * FROM hub_outbox WHERE project_id=%s AND incident_id=%s
        AND status='queued' AND action<>'capture' ORDER BY CASE action WHEN 'page' THEN 0 WHEN 'notify' THEN 1
        WHEN 'recover' THEN 2 ELSE 3 END FOR UPDATE""",
        (pid, iid),
    ).fetchall():
        action, key = effect["action"], effect["request_key"]
        if action in ("notify", "page", "recover") and "recovery" in features:
            if action == "recover":
                if (
                    inc["recovery"] != "pending"
                    or inc["incident_version"] != env["revision_id"]
                    or internal.get("production_generation", 1) != env["generation"]
                ):
                    db.execute("UPDATE hub_outbox SET status='superseded' WHERE request_key=%s", (key,))
                    continue
                if db.execute(
                    "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (env["id"],)
                ).fetchone():
                    continue
            oid = enqueue(
                db,
                access,
                key,
                action,
                env["id"],
                dict(
                    incident_id=iid,
                    severity=inc["severity"],
                    kind=internal["kind"],
                    revision_id=env["revision_id"],
                    **(
                        {"allocation": env["observed"]["allocation"]}
                        if action == "recover" and env["observed"].get("allocation")
                        else {}
                    ),
                ),
            )
            if action == "recover":
                db.execute(
                    "INSERT INTO hub_production_write(environment_id,generation,operation_id) VALUES (%s,%s,%s)",
                    (env["id"], env["generation"], oid),
                )
        elif action == "hibernate" and {"investigation", "tasks"} <= features:
            oid = _hibernate(db, access, inc, effect, nodes, now)
            if not oid:
                continue
        elif action == "investigate" and "investigation" in features:
            oid = _investigation(db, access, inc, effect, raw_nodes, now)
            if not oid:
                continue
        else:
            continue
        db.execute(
            "UPDATE hub_outbox SET operation_id=%s,status='dispatched' WHERE request_key=%s", (oid, key)
        )
        dispatched[action] = oid
    return dispatched


def project(db, op, receipt):
    """No guest-provided raw state enters the public incident timeline."""
    pid, eid, info = op["project_id"], op["environment_id"], op["intent"]
    kind = op["kind"]
    iid = info.get("incident_id")
    if kind == "capture":
        snap = point(db, pid, receipt["point_id"])
        require(
            snap["environment_id"] == eid
            and snap["revision_id"] == info["revision_id"]
            and snap["generation"] == op["generation"]
            and snap["captured_at"] >= op["created_at"]
        )
        require(
            db.execute(
                """UPDATE hub_capture SET point_id=%s WHERE operation_id=%s AND environment_id=%s
            AND point_id IS NULL RETURNING slot""",
                (snap["id"], op["id"], eid),
            ).fetchone()
        )
        if not iid:
            return
        pin(db, pid, snap["id"], iid, "additional")
    inc = record(db, pid, "incidents", iid, lock=True)
    require(inc["status"] != "closed")
    if kind == "investigate":
        require(
            receipt["node_id"] == info["node_id"]
            and receipt["point_id"] == info["point_id"]
            and receipt["host"]
            and receipt["host"] != info["production_host"]
        )
        evidence = receipt["diagnostics"]
        require(
            capacity.activate(db, eid, receipt["node_id"], receipt["host"], _seconds(db)),
            409,
            "capacity",
            "Placement reservation expired or changed",
        )
        require(evidence["investigable"] is True)
        require(
            db.execute(
                """UPDATE hub_investigation SET diagnostics=%s WHERE incident_id=%s
            AND environment_id=%s AND point_id=%s AND node_id=%s RETURNING incident_id""",
                (Jsonb(evidence), iid, eid, info["point_id"], info["node_id"]),
            ).fetchone()
        )
        db.execute("UPDATE hub_environment SET status='ready' WHERE id=%s", (eid,))
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
            VALUES ('vm',%s,%s,%s,%s)""",
            (receipt["external_id"], pid, eid, op["generation"]),
        )
        internal = dict(inc["internal"], investigation_id=eid)
        db.execute(
            "UPDATE hub_incident SET status='investigating',internal=%s WHERE id=%s",
            (Jsonb(internal), iid),
        )
        note(
            db,
            pid,
            iid,
            "Verified isolated investigation. Snapshot and live production remain separate.",
        )
    elif kind == "recover":
        state = receipt["recovery"]
        require(state in ("succeeded", "failed", "intervention"))
        env = environment(db, pid, eid, lock=True)
        require(inc["environment_id"] == eid and env["revision_id"] == info["revision_id"])
        require(
            db.execute(
                """DELETE FROM hub_production_write WHERE operation_id=%s
            AND generation=%s AND environment_id=%s RETURNING operation_id""",
                (op["id"], op["generation"], eid),
            ).fetchone()
        )
        if state == "succeeded":
            from .runtime import _manifest, recover_allocation, recovery_observations

            rid = receipt["revision_id"]
            require(
                rid == env["revision_id"]
                or db.execute(
                    """SELECT 1 FROM hub_deployment WHERE project_id=%s
                AND environment_id=%s AND revision_id=%s AND status='deployed' AND approval IS NOT NULL""",
                    (pid, eid, rid),
                ).fetchone()
            )
            generation = receipt["writer_generation"]
            require(generation in (env["generation"], env["generation"] + 1))
            # Do not show the previous host's service results as fresh evidence.
            observed = {}
            if receipt.get("host_id"):
                observed["host"] = receipt["host_id"]
            if env["observed"].get("allocation"):
                observed["allocation"] = recover_allocation(db, op, env, receipt)
            manifest = _manifest(db, pid, rid)
            if "actual" in receipt:
                observed.update(recovery_observations(db, env, receipt, manifest))
            db.execute(
                "UPDATE hub_environment SET generation=%s,revision_id=%s,observed=%s,updated_at=now() WHERE id=%s",
                (generation, rid, Jsonb(observed), eid),
            )
            # Reconcile future release operations with the recovered version.
            scope = f"hosting/{eid}/{generation}"
            db.execute(
                """INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,%s)
                ON CONFLICT(project_id,scope) DO UPDATE SET
                  state=hub_external_state.state || excluded.state,version=hub_external_state.version+1""",
                (
                    pid,
                    scope,
                    Jsonb(
                        {
                            "scope": [pid, eid, generation],
                            "revision": manifest,
                            **(
                                {"allocation": observed["allocation"]}
                                if "allocation" in observed
                                else {}
                            ),
                        }
                    ),
                ),
            )
            db.execute(
                """UPDATE hub_incident SET production_version=%s,resolved=false,version=version+resolved::int
                WHERE environment_id=%s AND status<>'closed'""",
                (rid, eid),
            )
        db.execute("UPDATE hub_incident SET recovery=%s WHERE id=%s", (state, iid))
        note(db, pid, iid, "Service recovery · " + state)
        if state == "intervention" and receipt.get("alert"):
            # Applications may now be held or partially switched. Discard stale
            # green checks, retaining the placement needed by the next operator.
            prior = env["observed"]
            observed = {k: prior[k] for k in ("allocation", "host") if k in prior}
            for service in db.execute("SELECT id FROM hub_service WHERE project_id=%s", (pid,)):
                observed[service["id"]] = dict(status="degraded", health="unknown")
            db.execute(
                "UPDATE hub_environment SET observed=%s,updated_at=now() WHERE id=%s",
                (Jsonb(observed), eid),
            )
            note(
                db,
                pid,
                iid,
                "Automatic recovery stopped. Verify application compatibility, "
                "active route and write isolation before resuming.",
            )
    elif kind in ("page", "notify"):
        require(receipt["delivered"] is True and receipt["incident_id"] == iid)
        note(
            db, pid, iid, "Urgent notification confirmed" if kind == "page" else "Notification confirmed"
        )
    else:
        require(kind == "capture")
    require(
        db.execute(
            """UPDATE hub_outbox SET status='confirmed',receipt=%s WHERE operation_id=%s
        AND project_id=%s AND incident_id=%s AND action=%s RETURNING action""",
            (Jsonb({"external_id": receipt["external_id"]}), op["id"], pid, iid, kind),
        ).fetchone()
    )


def investigation_receipt(op, source, observed, node):
    """Only use independent control-plane readback. The guest cannot self-attest isolation."""
    require(
        node["id"] == op["intent"]["node_id"]
        and node["pool"] == "development"
        and node["host"] != op["intent"]["production_host"]
        and node["isolated"] is True
        and node["production"] is False
        and observed["point_id"] == op["intent"]["point_id"]
    )
    # Omit raw provider metadata even from the input to the evidence digest.
    original = {k: v for k, v in source.items() if k != "recordings"}
    report = inspect_fork(original, observed)
    require(report["investigable"], 409, "evidence", "Isolation or state evidence is incomplete")
    if "recordings" in source:
        report["recordings"] = investigation.recordings(source, report)
        report["evidence_digest"] = digest(dict(original, recordings=report["recordings"]))
    return dict(
        operation_id=op["id"],
        digest=op["digest"],
        generation=op["generation"],
        external_id=observed["machine_id"],
        point_id=observed["point_id"],
        node_id=node["id"],
        host=node["host"],
        diagnostics=report,
    )
