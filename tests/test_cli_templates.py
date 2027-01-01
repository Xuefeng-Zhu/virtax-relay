"""Exercise ./relay against the loopback HTTP test double only."""

import json

import pytest
from test_cli import MARKER, invoke
from test_cli import peer as peer

RID = "tr_" + "1" * 32
PIN = dict(name="stock-check", version=1, digest="a" * 64)
VERSION = dict(**PIN, status="active", checks=[dict(kind="max_shortage", limit=2)])
SCOPE = dict(tenant="atlas", role="viewer")
RUN = dict(
    **PIN,
    **SCOPE,
    runtime="local-simulation",
    id=RID,
    status="paused",
    completed=1,
    generation=1,
    input_hash="b" * 64,
    rows=[{"sku": "PENS"}, {"sku": "PAPER"}],
    report=None,
    artifact_hash=None,
    events=[{"detail": MARKER}],
)


def respond(peer, data):
    peer.reply = (200, json.dumps(SCOPE | data).encode())


def assert_get(peer, path, profile="atlas-viewer"):
    [(method, route, headers, body)] = peer.calls
    assert (method, route, body) == ("GET", path, b"")
    assert headers["X-Relay-Profile"] == profile
    assert "Idempotency-Key" not in headers


def test_templates_scoped_list_and_deep_link(peer):
    respond(peer, dict(versions=[VERSION | {"extra": MARKER}], runs=[RUN]))
    result = invoke(peer, "templates", "--profile", "atlas-viewer")
    assert_get(peer, "/api/templates")
    assert result["simulated"] and result["source"] == "local_synthetic"
    assert result["versions"] == [VERSION]
    [run] = result["runs"]
    assert run["run_id"] == RID and run["passed"] is None and "rows" not in run
    assert (run["completed"], run["total"]) == (1, 2)
    assert result["url"] == f"http://127.0.0.1:{peer.server_port}/?profile=atlas-viewer#/templates"
    assert run["url"] == result["url"] + "/" + RID


@pytest.mark.parametrize(
    "change",
    [
        dict(tenant="cedar"),
        dict(runs=[RUN | {"role": "operator"}]),
        dict(versions=[VERSION | {"checks": [dict(kind=MARKER, limit=1)]}]),
    ],
)
def test_catalog_requires_matching_scope_and_known_checks(peer, change):
    respond(peer, dict(versions=[VERSION], runs=[RUN]) | change)
    data = invoke(peer, "templates", "--profile", "atlas-viewer", code=5)
    assert "runs" not in data and "versions" not in data
    assert_get(peer, "/api/templates")


@pytest.mark.parametrize("role", ["owner", "operator", "viewer"])
@pytest.mark.parametrize("passed", [True, False])
def test_status_preserves_pinned_hashes_and_check_outcome(peer, role, passed):
    respond(
        peer,
        dict(
            RUN,
            role=role,
            status="completed",
            completed=2,
            generation=2,
            report=dict(passed=passed, detail=MARKER),
            artifact_hash="c" * 64,
        ),
    )
    profile = "atlas-" + role
    result = invoke(peer, "--profile", profile, "template-status", RID)
    assert_get(peer, "/api/templates/runs/" + RID, profile)
    assert result["role"] == role and result["run_id"] == RID
    assert result["generation"] == 2 and result["version"] == 1
    assert result["status"] == "completed" and result["passed"] is passed
    assert [result[k] for k in ("digest", "input_hash", "artifact_hash")] == [c * 64 for c in "abc"]
    assert result["url"].endswith(f"/?profile={profile}#/templates/{RID}")


def test_human_paused_run_is_read_only(peer):
    respond(peer, RUN)
    proc = invoke(peer, "template-status", RID, "--profile", "atlas-viewer", machine=False)
    assert_get(peer, "/api/templates/runs/" + RID)
    assert not proc.stdout and "Local simulation" in proc.stderr and "read only" in proc.stderr
    assert "paused" in proc.stderr and "1/2 items" in proc.stderr and "Checks passed" not in proc.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["templates"],
        ["template-status", RID],
        ["--profile", "cedar-owner", "templates", "--profile", "atlas-viewer"],
        ["template-status", RID.upper(), "--profile", "atlas-viewer"],
        ["template-status", RID + "/../actions", "--profile", "atlas-owner"],
        ["template-status", RID, "--profile", "atlas-operator", "--key", "not-a-write"],
        ["resume", RID, "--profile", "atlas-owner", "--key", "not-a-write"],
    ],
)
def test_bad_invocation_cannot_contact_fleet(peer, args):
    assert invoke(peer, *args, code=2)["error"] == "usage"
    assert not peer.calls


@pytest.mark.parametrize(
    "change",
    [
        dict(tenant="cedar"),
        dict(role="owner"),
        dict(id="tr_" + "2" * 32),
        dict(name=MARKER + "\n"),
        dict(input_hash="invalid"),
        dict(completed=True),
        dict(generation=0),
        dict(runtime="native"),
        dict(report={"passed": True}),
        dict(status="completed"),
    ],
)
def test_status_rejects_wrong_scope_or_malformed_output(peer, change):
    respond(peer, RUN | change)
    result = invoke(peer, "template-status", RID, "--profile", "atlas-viewer", code=5)
    assert result["error"] == "unavailable" and "status" not in result
    assert_get(peer, "/api/templates/runs/" + RID)


def test_unknown_run_denial_never_retries(peer):
    peer.reply = (404, MARKER.encode())
    result = invoke(peer, "template-status", RID, "--profile", "cedar-viewer", code=3)
    assert result["error"] == "rejected"
    assert_get(peer, "/api/templates/runs/" + RID, "cedar-viewer")
