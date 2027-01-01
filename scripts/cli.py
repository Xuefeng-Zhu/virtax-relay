"""A loopback client for an existing Fleet controller. All decisions stay in Fleet."""

import argparse
import json
import re
import signal
import sys
import time
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path

TITLES = {
    "invoice": "Review supplier variance",
    "fee": "Cap daily parking fees",
    "duration": "Parse composite timeouts",
}
ACTIVE = {"queued", "running", "pausing", "publishing", "cleaning"}
STATES = ACTIVE | {"paused", "blocked", "review", "published", "completed", "expired", "cancelled"}
RUN_ID = re.compile(r"run_[0-9a-f]{32}")
TEMPLATE_ID = re.compile(r"tr_[0-9a-f]{32}")
TEMPLATE_STATES = {"queued", "paused", "running", "completed", "blocked", "cancelled", "expired"}
SHA256 = re.compile(r"[0-9a-f]{64}")
PROFILES = {
    f"{tenant}-{role}": (tenant, role)
    for tenant in ("atlas", "cedar")
    for role in ("owner", "operator", "viewer")
}
POOLS = ("cluster", "linux")
POOL_STATES = {"ready", "stale", "disconnected", "unlinked"}
WAIT_LIMIT = 120
MAX_BYTES = 8 * 1024 * 1024


class Failure(Exception):
    def __init__(self, code, kind, message):
        super().__init__(message)
        self.code, self.kind = code, kind


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv:
            raise Failure(2, "usage", "Invalid arguments. See ./relay --help or ./relay COMMAND --help.")
        super().error(message)


def arguments():
    parser = Parser(
        prog="./relay",
        allow_abbrev=False,
        description="Control synthetic jobs on localhost. Start ./demo --fleet or ./demo --cloud on port 8744.",
        epilog="""Example: ./relay run invoice --key invoice-demo-01 --wait 15
Open the returned URL for approvals and submission. Coding Points are automatic.
Invoice pause waits in a local process. No live model, credentials or native VM access.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--json", action="store_true", help="Emit one JSON object on stdout")
    parser.add_argument("--port", type=int, default=8744, help="Fleet port on 127.0.0.1 (default 8744)")
    profile_help = "Local --cloud demo identity, e.g. atlas-owner or cedar-viewer. No credentials."
    parser.add_argument("--profile", choices=PROFILES, help=profile_help, action="append", default=[])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("workspace", "Check the selected demo workspace, role and operator access"),
        ("pools", "List this workspace's simulated compute pools and node usage"),
        ("templates", "List inventory templates and recent runs in a local --cloud profile"),
        ("template-status", "Read a local --cloud template run, pinned hashes and check result"),
        ("run", "Queue a local fixture with a 15-minute deadline and one synthetic unit"),
        ("status", "Read the job, budget and receipt"),
        ("logs", "Read ordered Fleet events for this job"),
        ("pause", "Pause at an operation boundary"),
        ("resume", "Resume a paused job under current policy"),
        ("verify", "Check all nine saved trials offline, without a controller"),
    ]:
        sub = commands.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)
        sub.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Emit one JSON object on stdout",
        )
        if name == "verify":
            continue
        sub.add_argument(
            "--profile",
            dest="local_profile",
            choices=PROFILES,
            help=profile_help,
            action="append",
            default=[],
        )
        if name in ("workspace", "pools", "templates"):
            continue
        if name == "template-status":
            sub.add_argument("template_id", metavar="RUN_ID", help="Full tr_… ID from Templates")
            continue
        if name == "run":
            sub.add_argument("task", choices=TITLES)
            sub.add_argument(
                "--pool",
                choices=POOLS,
                action="append",
                default=[],
                help="Explicit compute pool, required only with --profile",
            )
            sub.add_argument(
                "--priority",
                choices=("batch", "urgent"),
                help="Opt in to the emulated Intermission duration sweep. No publication.",
            )
        else:
            sub.add_argument("run_id", metavar="RUN_ID", help="Full run_… ID from Fleet")
        if name in ("run", "pause", "resume"):
            sub.add_argument(
                "--key",
                required=True,
                help="Public intent ID (8–128 letters, digits or ._:-). Keep it for identical retries",
            )
        sub.add_argument(
            "--wait",
            type=float,
            metavar="SECONDS",
            help="Poll GETs for review, pause or settlement (up to 120 seconds)",
        )
    args = parser.parse_args()
    profiles = args.profile + getattr(args, "local_profile", [])
    if len(profiles) > 1 or (profiles and args.command == "verify"):
        parser.error("Specify one profile for a local --cloud command")
    args.profile = profiles[0] if profiles else None
    if args.command in ("workspace", "pools", "templates", "template-status") and not args.profile:
        parser.error("The local --cloud demo requires --profile")
    if args.command == "template-status" and not TEMPLATE_ID.fullmatch(args.template_id):
        parser.error("Expected a full template run ID")
    if args.command == "run":
        if len(args.pool) > 1 or bool(args.pool) != bool(args.profile):
            parser.error("Use one --profile and one --pool together for --cloud, omit both for --fleet")
        args.pool = args.pool[0] if args.pool else None
    if getattr(args, "priority", None) and args.task != "duration":
        parser.error("Intermission supports only the duration fixture")
    if not 1 <= args.port <= 65535:
        parser.error("Expected a TCP port between 1 and 65535")
    if hasattr(args, "run_id") and not RUN_ID.fullmatch(args.run_id):
        parser.error("Expected a full Fleet run ID")
    if hasattr(args, "key") and (
        not re.fullmatch(r"[a-zA-Z0-9._:-]{8,128}", args.key) or args.key.startswith("relay.ui1:")
    ):
        parser.error("Use a public intent ID of 8–128 characters outside the reserved relay.ui1: prefix")
    if getattr(args, "wait", None) is not None and not 0 < args.wait <= WAIT_LIMIT:
        parser.error("Wait must be positive and at most 120 seconds")
    return args


def unique_fields(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError
    return values


def expired(*_):
    raise TimeoutError


def request(args, path, timeout, body=None):
    # A literal host and direct connection avoid redirects, proxies and implicit authentication.
    connection = HTTPConnection("127.0.0.1", args.port, timeout=timeout)
    headers = {"X-Relay-Profile": args.profile} if args.profile else {}
    # A socket timeout alone restarts on each chunk of a slow response.
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        if body is None:
            connection.request("GET", path, headers=headers)
        else:
            connection.request(
                "POST",
                path,
                json.dumps(body),
                {**headers, "Content-Type": "application/json", "Idempotency-Key": args.key},
            )
        response = connection.getresponse()
        if 400 <= response.status < 500 and response.status != 408:
            reason = {
                401: "Demo profile unavailable. Check the --cloud launcher and operator access."
                if args.profile
                else "Access required. Use --profile for the local --cloud demo or the scoped UI for authentication.",
                403: "Viewers have read-only access."
                if args.profile and args.profile.endswith("-viewer")
                else "Access denied.",
                404: "Fleet endpoint or run unavailable.",
                409: "Conflicting key or unavailable action. Check the original intent.",
                422: "Invalid Fleet request.",
                429: "Queue full. Check Fleet capacity.",
            }
            raise Failure(
                3,
                "rejected",
                f"HTTP {response.status}. " + reason.get(response.status, "Request refused."),
            )
        if (
            response.status != (202 if body is not None else 200)
            or response.getheader("Content-Type", "").split(";")[0] != "application/json"
        ):
            raise ValueError
        payload = response.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise ValueError
        data = json.loads(payload, object_pairs_hook=unique_fields)
        json.dumps(data, allow_nan=False)
        return data
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        connection.close()


def node_id(value, tenant, pool):
    return re.fullmatch(rf"{tenant}-{pool}-[a-z0-9-]+", value) and len(value) <= 40


def pool_state(item, pool):
    if (
        pool not in POOLS
        or item["status"] not in POOL_STATES
        or type(item["generation"]) is not int
        or item["generation"] < 1
    ):
        raise ValueError


def pool_summary(item, tenant):
    pool = item["id"]
    pool_state(item, pool)
    if (
        datetime.fromisoformat(item["last_seen"]).tzinfo is None
        or not isinstance(item["name"], str)
        or not isinstance(item["nodes"], list)
        or any(type(item[k]) is not int or item[k] < 0 for k in ("capacity", "used", "active_jobs"))
    ):
        raise ValueError
    nodes = []
    for node in item["nodes"]:
        active = node["active_run_id"]
        if (
            not node_id(node["id"], tenant, pool)
            or type(node["capacity"]) is not int
            or node["capacity"] != 1
            or type(node["used"]) is not int
            or node["used"] != int(active is not None)
            or (active is not None and not RUN_ID.fullmatch(active))
        ):
            raise ValueError
        nodes.append({k: node[k] for k in ("id", "capacity", "used", "active_run_id")})
    if (
        item["capacity"] != len(nodes)
        or len({n["id"] for n in nodes}) != len(nodes)
        or item["used"] != sum(n["used"] for n in nodes)
        or item["used"] > item["active_jobs"]
        or item["used"] != len({n["active_run_id"] for n in nodes if n["used"]})
    ):
        raise ValueError
    fields = ("id", "name", "status", "generation", "last_seen", "capacity", "used", "active_jobs")
    return {**{k: item[k] for k in fields}, "nodes": nodes}


def workspace(args, result):
    data = request(args, "/api/workspace", 5)
    if (
        any(data[k] != result[k] for k in ("tenant", "role", "profile"))
        or data["simulated"] is not True
        or type(data["operator_enabled"]) is not bool
        or (data["role"] == "operator" and not data["operator_enabled"])
        or not isinstance(data["pools"], list)
    ):
        raise ValueError
    pools = [pool_summary(p, data["tenant"]) for p in data["pools"]]
    if len({p["id"] for p in pools}) != len(pools):
        raise ValueError
    route = "compute" if args.command == "pools" else "fleet"
    result.update(
        operator_enabled=data["operator_enabled"],
        ready_pools=[p["id"] for p in pools if p["status"] == "ready"],
        url=f"http://127.0.0.1:{args.port}/?profile={args.profile}#/{route}",
    )
    if args.command == "pools":
        result.update(pools=pools)


def template_pin(item):
    if (
        not re.fullmatch(r"[a-z][a-z0-9-]{2,31}", item["name"])
        or type(item["version"]) is not int
        or not 1 <= item["version"] <= 10000
        or not SHA256.fullmatch(item["digest"])
    ):
        raise ValueError
    return {k: item[k] for k in ("name", "version", "digest", "status")}


def template_version(item):
    checks = item["checks"]
    limits = {"max_shortage": 80000, "max_surplus": 80000, "max_mismatches": 8}
    if (
        item["status"] not in {"draft", "active", "retired"}
        or not isinstance(checks, list)
        or not checks
        or len({c["kind"] for c in checks}) != len(checks)
        or any(type(c["limit"]) is not int or not 0 <= c["limit"] <= limits[c["kind"]] for c in checks)
    ):
        raise ValueError
    return dict(**template_pin(item), checks=[{"kind": c["kind"], "limit": c["limit"]} for c in checks])


def template_run(item, base):
    rid, rows, done = item["id"], item["rows"], item["completed"]
    report, artifact = item["report"], item["artifact_hash"]
    if (
        not TEMPLATE_ID.fullmatch(rid)
        or item["status"] not in TEMPLATE_STATES
        or type(item["generation"]) is not int
        or not 1 <= item["generation"] <= 16
        or item["runtime"] != "local-simulation"
        or not SHA256.fullmatch(item["input_hash"])
        or not isinstance(rows, list)
        or not 2 <= len(rows) <= 8
        or type(done) is not int
        or not 0 <= done <= len(rows)
        or (report is not None) != (item["status"] == "completed")
        or (report is None) != (artifact is None)
        or (
            report is not None
            and (
                type(report["passed"]) is not bool or done != len(rows) or not SHA256.fullmatch(artifact)
            )
        )
    ):
        raise ValueError
    # Keep raw inventory, event details and downloads in the scoped UI.
    return dict(
        **template_pin(item),
        run_id=rid,
        url=f"{base}/{rid}",
        generation=item["generation"],
        input_hash=item["input_hash"],
        completed=done,
        total=len(rows),
        passed=report["passed"] if report is not None else None,
        artifact_hash=artifact,
    )


def templates(args, result):
    rid = getattr(args, "template_id", None)
    data = request(args, "/api/templates" + (f"/runs/{rid}" if rid else ""), 5)
    if any(data[k] != result[k] for k in ("tenant", "role")):
        raise ValueError
    base = f"http://127.0.0.1:{args.port}/?profile={args.profile}#/templates"
    if rid:
        if data["id"] != rid:
            raise ValueError
        result.update(template_run(data, base))
    else:
        if not isinstance(data["versions"], list) or not isinstance(data["runs"], list):
            raise ValueError
        if any(run[k] != result[k] for run in data["runs"] for k in ("tenant", "role")):
            raise ValueError
        versions = [template_version(v) for v in data["versions"]]
        runs = [template_run(run, base) for run in data["runs"]]
        result.update(url=base, versions=versions, runs=runs)


def placement(args, job, run):
    tenant, role = PROFILES[args.profile]
    pool, item = job["manifest"]["pool_id"], job["placement"]
    pool_state(item, pool)
    node = item["node_id"]
    if (
        run["tenant"] != tenant
        or item["pool_id"] != pool
        or (args.command == "run" and pool != args.pool)
        or not isinstance(item["pool_name"], str)
        or (node is not None and not node_id(node, tenant, pool))
        or not isinstance(job["actions"], list)
        or (role == "viewer" and job["actions"])
        or not all(re.fullmatch("[a-z_]{1,32}", a) for a in job["actions"])
        or len(set(job["actions"])) != len(job["actions"])
    ):
        raise ValueError
    fields = ("pool_id", "pool_name", "status", "node_id", "generation")
    return dict(pool_id=pool, placement={k: item[k] for k in fields}, actions=job["actions"])


def snapshot(data, rid, args):
    job, run = data["job"], data["run"]
    task, state = job["manifest"]["task"], job["status"]
    if (
        job["id"] != rid
        or run["id"] != rid
        or run["task"] != task
        or task not in TITLES
        or run["provider"] != "emulator"
        or state not in STATES
    ):
        raise ValueError
    receipt, unresolved = job["receipt_id"], job["unresolved"]
    budget = {k: run["budget"][k] for k in ("limit", "spent", "held")}
    if type(unresolved) is not bool or any(type(n) is not int or n < 0 for n in budget.values()):
        raise ValueError
    if budget["spent"] + budget["held"] > budget["limit"] or (unresolved and not budget["held"]):
        raise ValueError
    outcome = "none"
    if receipt is not None:
        effect = "po/exception" if task == "invoice" else "ci/publish"
        if (
            unresolved
            or not re.fullmatch(("po_" if task == "invoice" else "ci_") + r"[0-9a-f]{32}", receipt)
            or budget["spent"] != 1
            or len(run["receipts"]) != 1
            or not any(
                r["id"] == receipt and r["run_id"] == rid and r["effect_key"] == effect
                for r in run["receipts"]
            )
        ):
            raise ValueError
        outcome = "confirmed"
    elif run["receipts"] or budget["spent"]:
        raise ValueError
    elif unresolved or state == "publishing":
        outcome = "pending" if state in ACTIVE else "unknown"
    result = dict(
        task=task,
        status=state,
        stage=job["stage"],
        reason=job["reason"],
        outcome=outcome,
        receipt_id=receipt,
        budget=budget,
        unresolved=unresolved,
        policy={k: run["policy"][k] for k in ("version", "allowed")},
    )
    if args.profile:
        result.update(placement(args, job, run))
    if job.get("intermission"):
        result.update(priority=job["manifest"]["priority"], intermission=job["intermission"])
    if receipt:
        operation_id = run["receipts"][0]["operation_id"]
        result["receipt_operation_id"] = operation_id
        # A receipt can commit just before the controller records how it arrived.
        result["receipt_by_lookup"] = next(
            (
                op["result"]["lookup"]
                for op in run["operations"]
                if op["kind"] in ("publish", "reconcile_ci")
                and op["status"] == "succeeded"
                and (op["result"] or {}).get("receipt_id") == receipt
                and "lookup" in op["result"]
            ),
            None,
        )
    if task == "invoice":
        live = run["invoice"]
        worker = next((b["state"] for b in run["branches"] if b["name"] == "main"), None) or {}
        result["invoice"] = dict(
            worker_revision=worker.get("revision"),
            live_revision=live["revision"],
            worker_version=worker.get("document", {}).get("version"),
            live_version=(live["document"] or {}).get("version"),
            alive=live["alive"],
            variance_cents=worker.get("result", {}).get("variance"),
        )
    if args.command == "logs":
        result["events"] = [{k: e[k] for k in ("at", "kind", "detail")} for e in data["events"]]
    return result


def identify(result, args, rid):
    selector = f"?profile={args.profile}" if args.profile else ""
    result.update(run_id=rid, url=f"http://127.0.0.1:{args.port}/{selector}#/fleet/{rid}")


def fleet(args, result):
    if args.profile:
        tenant, role = PROFILES[args.profile]
        result.update(profile=args.profile, tenant=tenant, role=role, simulated=True)
        if args.command in ("workspace", "pools"):
            return workspace(args, result)
        if args.command in ("templates", "template-status"):
            return templates(args, result)
    rid = getattr(args, "run_id", None)
    if rid:
        identify(result, args, rid)
    if hasattr(args, "key"):
        body = (
            dict(
                task=args.task, title=TITLES[args.task], model="fixture", budget=1, deadline_seconds=900
            )
            if not rid
            else {"action": args.command}
        )
        if getattr(args, "priority", None):
            body.update(priority=args.priority, title=f"Duration sweep · {args.priority}")
        if args.command == "run" and args.profile:
            body["pool_id"] = result["pool_id"] = args.pool
        path = "/api/jobs" + (f"/{rid}/actions" if rid else "")
        result["accepted"] = None
        ack = request(args, path, 5, body)
        if (
            set(ack) != {"id"}
            or not RUN_ID.fullmatch(ack["id"])
            or (rid and ack["id"] != rid)
            or result.get("role") == "viewer"
        ):
            raise ValueError
        rid = ack["id"]
        identify(result, args, rid)
        result.update(accepted=True, status=None, outcome="unobserved")
        if not args.wait:
            if not args.json:
                profile = f" --profile {args.profile}" if args.profile else ""
                port = f" --port {args.port}" if args.port != 8744 else ""
                note(f"Accepted · use ./relay{port}{profile} status", rid, "to check progress")
            return
        note("Accepted", rid, "· waiting for Fleet")

    deadline = time.monotonic() + (args.wait or 5)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        data = request(args, "/api/jobs/" + rid, min(left, 5))
        observed = snapshot(data, rid, args)
        if args.command == "run" and observed["task"] != args.task:
            raise ValueError
        result.update(observed)
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        if not args.wait or result["status"] not in ACTIVE:
            break
        time.sleep(min(0.2, left))

    state = result["status"]
    if result["outcome"] == "unknown":
        raise Failure(
            6,
            "unknown_effect",
            "Unconfirmed delivery. Check the original receipt in Fleet. Budget remains held.",
        )
    if state == "blocked":
        raise Failure(6, "blocked", "Operator review required in Fleet.")
    target = {"pause": "paused", "resume": "review", "run": "review"}.get(args.command)
    if result.get("intermission") and target == "review":
        target = "completed"
    if target and state != target:
        raise Failure(
            6, "state_changed", f"Fleet is {state}. Expected {target}. Check the original intent."
        )


def note(*parts):
    # Never let a local response write terminal control sequences.
    text = " ".join(map(str, parts))
    print("".join(c if c.isprintable() else "?" for c in text), file=sys.stderr)


def show(result):
    if "checks" in result:
        for item in result["checks"]:
            note("PASS" if item["verified"] else "FAIL", item["name"], item["source"])
        note("Offline checks cover saved records only.")
    viewer = result.get("role") == "viewer"
    if result.get("simulated"):
        note(
            "Local simulation ·",
            result["tenant"].capitalize(),
            "·",
            result["role"],
            "· read only" if viewer else "",
        )
    if "url" in result:
        note(result["url"])
    if "versions" in result:
        note(len(result["versions"]), "template versions ·", len(result["runs"]), "recent runs")
        for v in result["versions"]:
            note(f"{v['name']} v{v['version']} · {v['status']} · {len(v['checks'])} checks")
        for run in result["runs"]:
            note(run["run_id"], f"{run['name']} v{run['version']} · {run['status']}")
        return
    if "input_hash" in result:
        note(result["run_id"], f"{result['name']} v{result['version']} · {result['status']}")
        note(f"Generation {result['generation']} · {result['completed']}/{result['total']} items")
        note("Template SHA-256", result["digest"])
        note("Input SHA-256", result["input_hash"])
        if result["passed"] is not None:
            note("Checks passed" if result["passed"] else "Checks failed")
            note("Report SHA-256", result["artifact_hash"])
        return
    if "ready_pools" in result:
        note(
            "Operator access",
            "enabled" if result["operator_enabled"] else "disabled",
            "· ready pools",
            ", ".join(result["ready_pools"]) or "none",
        )
    for pool in result.get("pools", []):
        note(
            f"{pool['id']} · {pool['status']} · generation {pool['generation']} · "
            f"{pool['used']}/{pool['capacity']} dispatch slots in use · {pool['active_jobs']} active jobs"
        )
        for node in pool["nodes"]:
            note(" ", node["id"], "·", node["active_run_id"] or "idle")
    if "placement" in result:
        placement = result["placement"]
        note(
            f"Pool {placement['pool_id']} · {placement['status']} · generation {placement['generation']} ·",
            placement["node_id"] or "no dispatch yet",
        )
    if result.get("status"):
        b = result["budget"]
        note(
            f"{result['task']} · {result['status']} · {result['stage']} · effect {result['outcome']}",
        )
        note(f"Budget {b['spent']} spent · {b['held']} held · {b['limit']} total")
        if "intermission" in result:
            info = result["intermission"]
            note(
                f"Intermission · {result['priority']} · {info['phase']} · {info['completed']}/{info['total']} · {info['reason']}"
            )
        if result["status"] == "review":
            note(
                "Awaiting an operator decision."
                if viewer
                else "Open this run in Fleet for the human decision."
            )
        if "invoice" in result:
            po = result["invoice"]
            note(
                "PO worker R{} · destination R{} · variance {} cents".format(
                    po["worker_version"] or "?",
                    po["live_version"] or "?",
                    po["variance_cents"] if po["variance_cents"] is not None else "?",
                ),
            )
        if result["receipt_id"]:
            note(
                "Receipt",
                result["receipt_id"],
                "· confirmed by lookup" if result["receipt_by_lookup"] else "",
            )
    for e in result.get("events", []):
        note(e["at"], e["kind"], e["detail"])


def main():
    result = {}
    code = 0
    signal.signal(signal.SIGALRM, expired)
    try:
        args = arguments()
        if args.command == "verify":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            try:
                from archive_checks import verify_all
            except ImportError:
                raise Failure(
                    1, "verification_failed", "Missing archive checker. Use a complete checkout."
                ) from None

            result = verify_all()
            if not result["verified"]:
                raise Failure(1, "verification_failed", "One or more saved trials failed verification.")
        else:
            result["source"] = "local_synthetic"
            fleet(args, result)
    except Failure as exc:
        code = exc.code
        result.update(error=exc.kind, message=str(exc))
        if code == 3 and result.get("accepted", False) is None:
            result["accepted"] = False
    except (
        OSError,
        HTTPException,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        ambiguous = "accepted" in result and result["accepted"] is None
        timeout = isinstance(exc, TimeoutError)
        code = 4 if timeout else 5
        result["error"] = "ack_unknown" if ambiguous else "timeout" if timeout else "unavailable"
        result["message"] = (
            "No valid acknowledgement. Check Fleet before retrying the identical request with the same key."
            if ambiguous
            else "Read timed out. Inspect this run in Fleet."
            if timeout
            else "Cannot read this local Fleet run. Check the launcher and port."
        )
    if "--json" in sys.argv:
        print(json.dumps(result, allow_nan=False))
    else:
        show(result)
        if result.get("accepted") and not code:
            print(result["run_id"])
    if code:
        print(result["message"], file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
