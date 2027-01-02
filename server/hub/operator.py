"""Offline trusted-operator CLI for Hub history import and project activation."""

import argparse
import hashlib
import hmac
import json
import os
import re
import sys

from ..db import DB
from ..hub_build import BuildError, revision
from .catalog import environment, record
from .history import import_line
from .identity import audit, digest, grant
from .lifecycle import FEATURES, enable, save_revision
from .manage import connect
from .store import migrate

MAX_BYTES = 4 * 1024 * 1024
PRODUCTION = ("failover", "sync", "isolation", "latency", "joint_drill")
REQUIREMENTS = {
    "tasks": ("development_base", {"isolation", "fork", "qa"}),
    "previews": ("development_base", {"isolation", "member_access"}),
    "pr": ("development_base", {"github_app", "enforced_check", "integration"}),
    **{
        name: ("production", {*PRODUCTION, name})
        for name in ("recovery", "investigation", "compensation", "release", "rolling_snapshots")
    },
}


class OperatorError(Exception):
    """A rejection whose message is safe to print."""


def _require(condition, message):
    if not condition:
        raise OperatorError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON key")
    return result


def _load_json(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise OperatorError("invalid JSON") from None


def _read(path):
    with open(path, "rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, "input file too large")
    return raw


def validate_inventory(raw):
    items = _load_json(raw)
    _require(isinstance(items, list), "inventory must be a list")
    seen = set()
    for item in items:
        _require(
            isinstance(item, dict) and set(item) == {"tenant", "line_id", "digest"},
            "invalid inventory entry shape",
        )
        _require(
            _text(item["tenant"]) and _text(item["line_id"]) and _hex(item["digest"]),
            "invalid inventory entry value",
        )
        key = (item["tenant"], item["line_id"])
        _require(key not in seen, "duplicate inventory line")
        seen.add(key)
    return items


def _verified(raw, expected_sha256):
    _require(_hex(expected_sha256), "invalid input digest")
    _require(
        hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_sha256), "input digest mismatch"
    )
    return _load_json(raw)


def validate_manifest(raw, expected_sha256, project_id):
    body = _verified(raw, expected_sha256)
    fields = {"project_id", "environment_id", "service_id", "generation", "from_version", "services"}
    _require(isinstance(body, dict) and set(body) == fields, "invalid release manifest")
    _require(
        body["project_id"] == project_id and _text(body["environment_id"]) and _text(body["service_id"]),
        "invalid release scope",
    )
    _require(
        type(body["generation"]) is int
        and body["generation"] > 0
        and (body["from_version"] is None or _text(body["from_version"])),
        "invalid release baseline",
    )
    try:
        body["manifest"] = revision(body.pop("services"))
        return body
    except (BuildError, TypeError):
        raise OperatorError("invalid service manifest") from None


def validate_receipt(raw, expected_sha256, project_id, feature):
    _require(feature in FEATURES and feature in REQUIREMENTS, "unsupported feature")
    receipt = _verified(raw, expected_sha256)
    fields = {"project_id", "feature", "environment_id", "generation", "revision_id", "passed", "checks"}
    if feature == "release" and isinstance(receipt, dict) and "launch_digest" in receipt:
        _require(_hex(receipt["launch_digest"]), "invalid launch binding")
        fields.add("launch_digest")
    _require(isinstance(receipt, dict) and set(receipt) == fields, "invalid receipt shape")
    _require(receipt["project_id"] == project_id, "receipt project mismatch")
    _require(receipt["feature"] == feature, "receipt feature mismatch")
    _require(
        _text(receipt["environment_id"]) and _text(receipt["revision_id"]), "invalid receipt identifiers"
    )
    generation = receipt["generation"]
    _require(type(generation) is int and generation > 0, "invalid receipt generation")
    _require(receipt["passed"] is True, "receipt did not pass")
    checks = receipt["checks"]
    _require(
        isinstance(checks, dict) and set(checks) == REQUIREMENTS[feature][1], "receipt checks mismatch"
    )
    _require(all(_text(value) for value in checks.values()), "invalid evidence id")
    return receipt


def _activate(db, access, project_id, feature, receipt, evidence):
    live = db.execute(
        "SELECT id FROM hub_environment WHERE id=%s AND project_id=%s AND kind=%s "
        "AND generation=%s AND revision_id=%s AND status='ready' FOR SHARE",
        (
            receipt["environment_id"],
            project_id,
            REQUIREMENTS[feature][0],
            receipt["generation"],
            receipt["revision_id"],
        ),
    ).fetchone()
    if feature == "release" and "launch_digest" in receipt:
        from .operations import release_binding

        _require(not live, "first launch requires an empty target")
        eid, rid = receipt["environment_id"], receipt["revision_id"]
        pending = db.execute(
            """SELECT d.* FROM hub_deployment d JOIN hub_review r ON r.project_id=d.project_id
            AND r.kind='deployment' AND r.target_id=d.id AND r.version=d.version
            WHERE d.project_id=%s AND d.environment_id=%s AND d.revision_id=%s AND d.from_version IS NULL
            AND d.status='review' AND r.status='pending' FOR SHARE""",
            (project_id, eid, rid),
        ).fetchall()
        match = next(
            (row for row in pending if digest(row["binding"]) == receipt["launch_digest"]), None
        )
        _require(
            match
            and match["binding"]["generation"] == receipt["generation"]
            and match["binding"] == release_binding(db, project_id, match["service_id"], eid, rid),
            "stale or mismatched launch evidence",
        )
        evidence += "/launch/" + receipt["launch_digest"]
    else:
        _require(live is not None, "stale or mismatched environment evidence")
    if REQUIREMENTS[feature][0] == "development_base":
        _require(
            db.execute(
                """SELECT 1 FROM hub_base b JOIN hub_point p ON p.id=b.point_id AND p.project_id=b.project_id
            WHERE b.project_id=%s AND p.environment_id=%s AND p.generation=%s AND p.revision_id=%s
              AND p.status='ready' AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
            FOR SHARE""",
                (project_id, receipt["environment_id"], receipt["generation"], receipt["revision_id"]),
            ).fetchone(),
            "evidence does not match the recommended Development Base",
        )
    current = db.execute(
        "SELECT evidence,epoch,enabled FROM hub_feature WHERE project_id=%s AND feature=%s",
        (project_id, feature),
    ).fetchone()
    if current and current["enabled"] and current["evidence"] == evidence:
        return {"feature": feature, "enabled": True, "epoch": current["epoch"], "replay": True}
    epoch = enable(db, access, feature, True, evidence)
    audit(db, access.actor_id, project_id, "operator.activate", feature, evidence=evidence)
    return {"feature": feature, "enabled": True, "epoch": epoch, "replay": False}


def _execute(db, args, payload):
    project = db.execute("SELECT id FROM hub_project WHERE id=%s FOR UPDATE", (args.project,)).fetchone()
    _require(project is not None, "project not found")
    access = grant(db, args.actor, args.project, "owner")
    if args.command in ("incident-pins", "release-incident-pins"):
        from .retention import incident_pins

        approved = args.sha256 if args.command == "release-incident-pins" else None
        return incident_pins(db, access, args.incident, release_digest=approved)
    if args.command == "ingest-telemetry":
        from .telemetry import ingest

        ingest(db, access, payload)
        return {"processed": len(payload)}
    if args.command == "stage-release":
        from .operations import deployment

        pid, eid = args.project, payload["environment_id"]
        target = environment(db, pid, eid, lock=True)
        _require(
            target["kind"] == "production"
            and target["generation"] == payload["generation"]
            and target["revision_id"] == payload["from_version"],
            "stale release baseline",
        )
        rid = save_revision(db, pid, payload["manifest"])
        did = deployment(db, pid, payload["service_id"], eid, rid)
        row = record(db, pid, "deployments", did)
        audit(db, access.actor_id, pid, "operator.stage_release", did, manifest=args.sha256)
        result = dict(deployment_id=did, revision_id=rid, status=row["status"])
        if "launch" in row["binding"]:
            result["launch_digest"] = digest(row["binding"])
        return result
    if args.command == "build-merge":
        from .merge_build import request

        oid = request(db, access, args.task, retry_failed=args.retry_failed)
        return db.execute(
            """SELECT id AS operation_id,status,intent->>'commit_sha' AS commit_sha
               FROM hub_operation WHERE project_id=%s AND id=%s""",
            (args.project, oid),
        ).fetchone()
    if args.command == "init-base":
        from .base import initialize

        oid = initialize(db, access, args.service, args.commit)
        return db.execute(
            """SELECT o.id AS operation_id,r.status,o.status AS operation_status,
            o.environment_id,e.revision_id,e.generation FROM hub_operation o
            JOIN hub_base_refresh r ON r.operation_id=o.id JOIN hub_environment e ON e.id=o.environment_id
            WHERE o.project_id=%s AND o.id=%s""",
            (args.project, oid),
        ).fetchone()
    if args.command == "status":
        rows = db.execute(
            "SELECT feature,enabled,epoch FROM hub_feature WHERE project_id=%s", (args.project,)
        ).fetchall()
        states = {row["feature"]: row for row in rows}
        return [
            {
                "feature": name,
                "enabled": bool(states.get(name, {}).get("enabled", False)),
                "epoch": states.get(name, {}).get("epoch", 0),
            }
            for name in sorted(FEATURES)
        ]
    if args.command == "import-history":
        results = [
            {
                "tenant": item["tenant"],
                "line_id": item["line_id"],
                "statuses": import_line(
                    db, args.project, item["tenant"], item["line_id"], item["digest"]
                ),
            }
            for item in payload
        ]
        audit(
            db,
            access.actor_id,
            args.project,
            "operator.import_history",
            args.project,
            inventory=digest(payload),
        )
        return results
    if args.command == "disable":
        epoch = enable(db, access, args.feature, False, "operator-disable")
        return {"feature": args.feature, "enabled": False, "epoch": epoch}
    return _activate(db, access, args.project, args.feature, payload, "sha256:" + args.sha256)


def _parser():
    parser = argparse.ArgumentParser(prog="python -m server.hub.operator")
    parser.add_argument("--project", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--attach-cloud-ledger", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("incident-pins").add_argument("--incident", required=True)
    release = commands.add_parser("release-incident-pins")
    release.add_argument("--incident", required=True)
    release.add_argument("--sha256", required=True)
    init = commands.add_parser("init-base")
    init.add_argument("--service", required=True)
    init.add_argument("--commit", required=True)
    merged = commands.add_parser("build-merge")
    merged.add_argument("--task", required=True)
    merged.add_argument("--retry-failed", metavar="OPERATION")
    stage = commands.add_parser("stage-release")
    stage.add_argument("--manifest", required=True)
    stage.add_argument("--sha256", required=True)
    commands.add_parser("import-history").add_argument("--inventory", required=True)
    commands.add_parser("ingest-telemetry").add_argument("--batch", required=True)
    commands.add_parser("disable").add_argument("--feature", required=True, choices=sorted(FEATURES))
    activate = commands.add_parser("activate")
    activate.add_argument("--feature", required=True, choices=sorted(FEATURES))
    activate.add_argument("--receipt", required=True)
    activate.add_argument("--sha256", required=True)
    commands.add_parser("status")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        attached = args.attach_cloud_ledger
        _require(
            not attached or os.environ.get("RELAY_DATABASE_URL", "").strip(),
            "attached mode requires explicit RELAY_DATABASE_URL",
        )
        payload = None
        if args.command == "import-history":
            _require(attached, "history import requires --attach-cloud-ledger")
            payload = validate_inventory(_read(args.inventory))
        elif args.command == "activate":
            payload = validate_receipt(_read(args.receipt), args.sha256, args.project, args.feature)
        elif args.command == "ingest-telemetry":
            payload = _load_json(_read(args.batch))
        elif args.command == "stage-release":
            payload = validate_manifest(_read(args.manifest), args.sha256, args.project)
        with connect() as url:
            database = DB(url)
            migrate(database, attached=attached)
            with database.connect() as db, db.transaction():
                result = _execute(db, args, payload)
        print(json.dumps(result, sort_keys=True))
        return 0
    except OperatorError as error:
        print(f"error: {error}", file=sys.stderr)
    except Exception as error:  # Driver messages can contain connection secrets.
        print(f"error: operation failed ({type(error).__name__})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
