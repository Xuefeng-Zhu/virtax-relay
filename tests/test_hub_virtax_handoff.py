"""One live Hub database, a private Git checkout and two disconnected SDK inventories."""

from copy import copy
from dataclasses import replace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_live_workspace import archive_fixture
from test_hub_repair_policy import original
from test_hub_virtax_diagnosis import _trial

from scripts import hub_virtax_development as dev
from scripts import hub_virtax_repair as repair
from scripts.hub_orders import PROJECT
from scripts.hub_repair_policy import CASE, CASE_TREES, PLAN
from scripts.hub_virtax_diagnosis import run
from scripts.hub_virtax_handoff import handoff
from server.hub.identity import digest
from server.hub.qa import QA_CHECKS
from server.provider import ReviewRequired


def _setup(h, root, monkeypatch, fault=None):
    incident = _trial(h, monkeypatch, None)
    diagnosis = run(h, incident)
    (capture,) = [e for e in incident.state["events"] if e["event"] == "capture-dispatch"]
    incident.t.stop(incident.source.id, True)

    def workspace(backend, state, _commit):
        # Keep the observer on its original inventory. The child uses independent
        # SDK-generated identities for every allocation and a separate namespace.
        parent = copy(incident)
        parent.t = backend
        backend.layout["subjects"] = incident.t.layout["subjects"]
        parent.state = dict(
            incident.state,
            subjects=backend.layout["subjects"],
            trial=backend.trial,
            retired_writer=incident.source.id,
            development=state,
        )
        state.update(
            batch=incident.state["batch"] + "-workspace",
            project=h.pid,
            trial=backend.trial,
            subjects=backend.layout["subjects"],
            inventory=incident.inventory(),
            repair_trial=True,
        )
        return repair.Workspace(parent)

    lab = archive_fixture(monkeypatch, factory=workspace)
    original_bind = lab.bind

    def bind(oid):
        original_bind(oid)
        lab.t.guests[lab.source.id].update(orders=[], memory="clean-base")
        # The disconnected inventory already generates UUIDs for VMs, Points
        # and clones. Only the initial disk and network names are constant.
        for i, device in enumerate(lab.source.shape.devices):
            attr = "disk" if device.name != "lan" else "network"
            items = getattr(lab.client, attr).items
            item = items.pop(getattr(device, attr))
            item.id = "clean-" + item.id
            items[item.id] = item
            lab.source.shape.devices[i] = replace(device, **{attr: item.id})

    def console(client, mid, action, arg):
        assert client is lab.client
        role = lab._archive_scope(mid, "test")[0]
        if action == "case-read":
            data = lab.t.guest(mid, "read", arg)
            data.pop("cache")
            data["markers"] = {name: digest(["clean", name]) for name in data["markers"]}
            if fault == "dirty" and role == "base":
                data["orders"] = [1105]
            return data
        assert arg == ("original" if role == "reproduction" else "fixed")
        build = dict(tree=CASE_TREES[arg], image="sha256:" + digest(arg))
        if fault == "build" and role == "qa":
            build["image"] = "sha256:" + digest("different")
        if action == "case-build":
            return build
        assert action == "case-exercise" and role in ("reproduction", "qa", "preview")
        report = original() | build
        if arg == "fixed":
            report.update(
                postgres=[[7101, 1, "shipped"], [7102, 1, "shipped"]],
                redis={"7101": "shipped", "7102": "shipped"},
                dead=[],
                carrier={"7101": [503, 200], "7102": [503, 200]},
            )
        if fault == "dispatch" and role == "reproduction":
            report["carrier"]["7101"] = [503, 200]
        if fault == "duplicate" and role == "preview":
            report["carrier"]["7101"].append(200)
        return report

    def stop(mid, force, wait):
        assert force and wait and mid != lab.source.id
        lab.t.stop(mid, force)

    lab.bind = bind
    lab.client.machine.stop = stop
    monkeypatch.setattr(dev, "guest", console)
    monkeypatch.setattr(repair, "console", console)
    args = dict(
        incident_id=capture["incident_id"],
        diagnosis=diagnosis,
        root=root,
        fixture=PROJECT / "api",
        proposal=b"(order, 1),\n",
    )
    return lab, args


def test_bound_case_uses_a_clean_workspace_and_stops_at_review(hub, tmp_path, monkeypatch):
    h = hub
    lab, args = _setup(h, tmp_path, monkeypatch)
    result = handoff(h, lab, **args)
    iid = args["incident_id"]
    tid = result["task_id"]
    assert result["case"] == CASE
    assert h.get(h.path + "/incidents/" + iid)["linked_task"] == tid
    assert [row["id"] for row in h.get(h.path + "/tasks")["items"]] == [tid]
    task = h.get(h.path + "/tasks/" + tid)
    assert task["status"] == "review" and task["plan"] == PLAN
    assert task["description"] == f"Regression case {CASE} for {iid}"
    (item,) = task["candidates"]
    assert item["id"] == result["candidate_id"] and item["shared"]
    assert item["qa"]["state"] == "passed"
    assert item["qa"]["checks"] == dict.fromkeys(QA_CHECKS, True)
    (review,) = h.get("")["reviews"]
    assert review["kind"] == "task" and review["target_id"] == tid
    base, before = task["base_point"], task["before_point"]
    assert {base, before} == lab.t.cuts.keys()
    assert args["diagnosis"]["point_id"] not in lab.t.cuts
    assert [r.start.point.point for r in lab.t.requests] == [base, base, before, before]
    assert all(not data["orders"] for data in lab.t.cuts.values())
    assert lab.observers() == {args["diagnosis"]["external_id"]}
    for kind, keys in lab.inventory().items():
        assert set(keys).isdisjoint(lab.state["inventory"][kind])
    assert [row["role"] for row in lab.state["commands"] if row["action"] == "exercise"] == [
        "reproduction",
        "qa",
        "preview",
    ]
    with h.database.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM hub_operation WHERE project_id=%s AND kind IN ('deliver','deploy','compensate')",
            (h.pid,),
        ).fetchone()


@pytest.mark.parametrize("fault", ["source", "dirty", "dispatch", "build", "duplicate"])
def test_no_review_after_contamination_or_changed_receipts(hub, tmp_path, monkeypatch, fault):
    lab, args = _setup(hub, tmp_path, monkeypatch, fault)
    if fault == "source":
        args["fixture"] = tmp_path / "missing"
    with pytest.raises(ReviewRequired):
        handoff(hub, lab, **args)
    assert not hub.get("")["reviews"]
    assert not hub.get(hub.path + "/deployments")["items"]
    tasks = hub.get(hub.path + "/tasks")["items"]
    assert len(tasks) == int(fault in ("build", "duplicate"))
    assert all(t["status"] != "review" for t in tasks)


@pytest.mark.parametrize("fault", ["audit", "base", "evidence", "observation"])
def test_policy_cannot_reuse_changed_reproduction(hub, tmp_path, monkeypatch, fault):
    lab, args = _setup(hub, tmp_path, monkeypatch)
    stop = lab.stop_guest

    def change(mid, oid):
        stop(mid, oid)
        with hub.database.connect() as db, db.transaction():
            queries = {
                "audit": "DELETE FROM hub_audit WHERE event='completed' AND object_id=%s",
                "base": "UPDATE hub_base SET version=version+1 WHERE project_id=%s",
                "evidence": "DELETE FROM hub_point_pin WHERE owner_id=%s",
                "observation": """UPDATE hub_operation SET receipt=jsonb_set(receipt,
                    '{report,observed}', to_jsonb(repeat('f',64))) WHERE id=%s""",
            }
            target = {"base": hub.pid, "evidence": args["incident_id"]}.get(fault, oid)
            assert db.execute(queries[fault], (target,)).rowcount == 1

    lab.stop_guest = change
    from server.hub.identity import Problem

    with pytest.raises((ReviewRequired, Problem)):
        handoff(hub, lab, **args)
    assert not hub.get(hub.path + "/tasks")["items"]
    assert not hub.get("")["reviews"]
    assert len(lab.t.requests) == 1


def test_stopped_investigation_allows_only_owned_workspace_cleanup(hub, tmp_path, monkeypatch):
    lab, args = _setup(hub, tmp_path, monkeypatch)
    observer = lab.parent.owned_vm(args["diagnosis"]["external_id"])
    observer.phase = observer.wanted = "stopped"
    observer.on = None
    with pytest.raises(ReviewRequired):
        lab.observers()
    checked = []
    # Simulate reconciliation with only the builder remaining to release.
    monkeypatch.setattr(lab, "retire_children", lambda: None)
    monkeypatch.setattr(lab, "release", lambda: checked.append(lab.observers()))
    monkeypatch.setattr(lab.t, "inventory", lambda: lab.state["inventory"])
    lab.finish()
    assert checked == [set()] and lab.state["closed"]
    with pytest.raises(ReviewRequired):
        lab.observers()
    observer.labels["hub-op"] = lab.parent.state["owner"]
    with pytest.raises(ReviewRequired):
        lab.finish()
    assert checked == [set()]
