"""RELAY_HUB_TEST_BROWSER=1 python -m pytest -q tests/hub_browser_oci.py

Build web/dist first. Requires Chrome and the local Git/Docker journey prerequisites.
Real browser, Hub, PostgreSQL and containers. Scripted edits, GitHub and VM receipts.
"""

import json
import os
import selectors
import subprocess
from contextlib import ExitStack, contextmanager

import pytest
from hub_browser_preview import preview_hub
from hub_journey_oci import Journey
from hub_merge_oci import api as api
from hub_merge_oci import database as database
from hub_merge_oci import drill
from hub_merge_oci import hub as hub
from hub_merge_oci import invoke as invoke

from scripts.hub_ui_baseline import ROOT
from server.hub.identity import digest

pytestmark = pytest.mark.skipif(
    os.getenv("RELAY_HUB_TEST_BROWSER") != "1", reason="Opt in with RELAY_HUB_TEST_BROWSER=1"
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    mode = os.getenv("RELAY_HUB_DEMO_MODE")
    assert (ROOT / "web/dist/index.html").is_file(), "Build web/dist before the browser journey"
    for key in list(os.environ):
        if key.startswith(("RELAY_", "VIRTAX_")) or key == "DURABLE_DATABASE_URL":
            monkeypatch.delenv(key)
    monkeypatch.setenv("RELAY_HUB_TEST_JOURNEY", "1")
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    assert endpoint.startswith("unix:///"), "Use a local Docker socket"
    assert os.getenv("DOCKER_HOST", endpoint).startswith("unix:///"), "Use a local Docker host"
    return mode


@contextmanager
def browser(h, work, *, watch):
    # Both disposable credentials travel only on the private pipe. No Playwright traces.
    keys = ("PATH", "HOME", "TMPDIR", "LANG", "USER")
    if watch:
        keys += ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    with (
        preview_hub(h, work) as (settings, pin, open_preview),
        subprocess.Popen(
            ["node", ROOT / "scripts/browser-hub-orders.cjs", pin, *(["--watch"] if watch else [])],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as child,
        selectors.DefaultSelector() as replies,
    ):
        replies.register(child.stdout, selectors.EVENT_READ)

        def call(step, **payload):
            child.stdin.write(json.dumps(dict(step=step, **payload)) + "\n")
            child.stdin.flush()
            if not replies.select(60):
                raise TimeoutError(f"Browser did not complete {step}")
            line = child.stdout.readline()
            if not line or not (reply := json.loads(line))["ok"]:
                raise RuntimeError(f"Browser failed at {step}")
            return reply.get("result")

        try:
            call(
                "start",
                origin=settings.control_origin,
                domain=settings.preview_domain,
                pid=h.pid,
                owner=h.token,
                developer=h.dev,
            )
            yield call, lambda *args: open_preview(call, *args)
            call("end")
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=12)
            except subprocess.TimeoutExpired:
                child.kill()
        assert child.returncode == 0


def test_browser_orders(hub, api, invoke, tmp_path, monkeypatch, capsys, isolated):
    post = hub.post
    emit = Journey.emit
    writes = []
    if isolated:
        with capsys.disabled():
            print("Building six services and preparing the development base...", flush=True)

    def interact(path, body, token=None, *, key=None, status=200):
        # Keep the lab's negative checks (including developer deployment denial) intact.
        if status != 200 or not (path == hub.path + "/tasks" or path.endswith("/actions")):
            return post(path, body, token, key=key, status=status)
        assert key is None and token == (hub.dev if path.endswith("/tasks") else None)
        action = body.get("action", "new_task")
        result = call(action, path="/api/hub" + path, body=body)
        writes.append(action)
        return result

    def observe(self, event, **fields):
        emit(self, event, **fields)
        if isolated:
            with capsys.disabled():
                print(f"{len(self.events):02d}  {event}", flush=True)
        if event in (
            "pr.merged",
            "launch.deployed",
            "repair.authorized",
            "release.deployed",
            "incident.closed",
        ):
            call(event, image=fields.get("image"))

    monkeypatch.setattr(hub, "post", interact)
    monkeypatch.setattr(Journey, "emit", observe)
    with (
        browser(hub, tmp_path, watch=isolated == "watch") as (call, open_preview),
        ExitStack() as cleanup,
    ):
        result = drill(hub, api, tmp_path.resolve(), cleanup, invoke, open_preview=open_preview)
    assert result["business"]["closed"] and result["journey"]["project"] == hub.pid
    events = result["journey"]["events"]
    opened = [e for e in events if e["event"] == "preview.opened"]
    checked = [e for e in events if e["event"] == "preview.checked"]
    accepted = [e for e in events if e["event"] == "task.accepted"]
    assert len({e["environment"] for e in opened}) == len({e["candidate"] for e in opened}) == 2
    for probe, window, decision in zip(checked, opened, accepted, strict=True):
        assert probe["sequence"] < window["sequence"] < decision["sequence"]
        assert probe["commit"] == window["commit"] == decision["commit"]
        assert probe["task"] == window["task"] == decision["task"]
        for key in ("environment", "orders", "shipped_count"):
            assert probe[key] == window[key]
    (missed,) = [e for e in events if e["event"] == "orders.missed"]
    (detected,) = [e for e in events if e["event"] == "incident.detected"]
    (investigated,) = [e for e in events if e["event"] == "incident.investigated"]
    (compensation,) = [e for e in events if e["event"] == "compensation.approved"]
    (replay,) = [e for e in events if e["event"] == "incident.reproduced"]
    (decision,) = [e for e in events if e["event"] == "repair.authorized"]
    (launched,) = [e for e in events if e["event"] == "launch.deployed"]
    (base,) = [e for e in events if e["event"] == "base.verified" and e["version"] == 42]
    fault = result["checks"]["fault"]
    assert launched["sequence"] < missed["sequence"] < detected["sequence"]
    assert detected["sequence"] < investigated["sequence"] < replay["sequence"]
    assert (
        missed["revision"] == launched["revision"] and missed["environment"] == launched["environment"]
    )
    assert missed["dead"] == len(missed["objects"]) == detected["signals"] == 15
    assert detected["severity"] == "P1" and detected["point"] == investigated["point"]
    assert (
        detected["incident"]
        == investigated["incident"]
        == replay["incident"]
        == compensation["incident"]
    )
    assert investigated["evidence"] == replay["evidence"]
    assert investigated["recovery"] == "intervention" and investigated["recovery_operation"]
    assert investigated["captured_disagreements"] == 15 and investigated["added"] == 1
    assert investigated["disagreements"] == compensation["affected"] == 16
    assert investigated["probe_digest"] != missed["probe_digest"]
    assert investigated["compensation_review"] == compensation["review"]
    assert investigated["earlier_review_rejected"] != compensation["review"]
    assert replay["sequence"] < decision["sequence"] and replay["point"] == base["point"]
    assert replay["observation_digest"] == digest(fault)
    assert replay["revision"] == launched["revision"]
    assert fault["commit"] == launched["commit"] == base["commit"]
    assert fault["image"] == launched["image"] == base["image"]
    assert fault["docker_id"] == launched["docker_id"]
    assert fault["container"] != launched["api_container"]
    for label in ("candidate", "candidate_head", "main", "merged"):
        assert result["checks"][label]["inputs"] == fault["inputs"]
        assert result["checks"][label]["case"] == replay["case"]
    for key in ("incident", "case", "reproduction_id", "observation_digest"):
        assert replay[key] == decision[key] == result["business"]["reproduction"][key]
    assert writes == [
        "new_task",
        "plan",
        "approve_plan",
        "share_preview",
        "accept",
        "open_pr",
        "check_pr",
        "approve_deployment",
        "accept",
        "open_pr",
        "check_pr",
        "approve_deployment",
        "approve_compensation",
        "close",
    ]
    with capsys.disabled():
        if isolated:
            data = result["business"]
            print(f"Incident closed. {data['requeued']} requeued, {data['shipped']} shipped.")
        else:
            print(json.dumps({"browser_actions": writes, **result}, sort_keys=True))
