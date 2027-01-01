"""Read-only incident inventory with two distinct provider deadlines."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj

import pytest

from scripts import hub_virtax_resume as resume
from tests.test_hub_virtax import Inventory, disk

START = datetime(2027, 1, 1, 10, 5, 13, 298225, tzinfo=timezone.utc)
GAP = timedelta(minutes=9, seconds=14, microseconds=361013)
FIRST_END = START + timedelta(days=7)


@pytest.fixture
def pair():
    points = Inventory()
    disks = Inventory()
    client = Obj(
        point=Obj(get=points.get, list=lambda: points.list({})),
        disk=Obj(get=disks.get),
        port=Obj(list=lambda: []),
    )
    trial = Obj(verify=lambda: None, trial="lab", source_id="source")
    shared = {name: disks.add(**disk(name)).id for name in resume.DISKS}
    journals = []
    for key, made in (("a", START), ("b", START + GAP)):
        frozen = {name: disks.add(**disk(key + name, frozen=True)).id for name in shared}
        labels = {"relay-hub": trial.trial, "key": key}
        points.add(
            id=key,
            made=made,
            of=trial.source_id,
            labels=labels.copy(),
            disks=[Obj(name=name, disk=value) for name, value in frozen.items()],
            ready=True,
            doubtful=False,
            failed=False,
        )
        record = dict(
            status="ready",
            point_id=key,
            machine_id=trial.source_id,
            disks=shared,
            frozen=frozen,
            resources={"point": {"labels": labels}},
        )
        journals.append({"points": {key: record}})
    return client, trial, *journals


@pytest.mark.parametrize(
    "offset,expected",
    [
        (-timedelta(microseconds=1), ["retained", "retained"]),
        (timedelta(0), ["expired", "retained"]),
        (GAP - timedelta(microseconds=1), ["expired", "retained"]),
        (GAP, ["expired", "expired"]),
    ],
)
def test_independent_incident_deadlines(pair, offset, expected, monkeypatch, capsys):
    now = FIRST_END + offset
    monkeypatch.setattr(resume, "time", Obj(time=now.timestamp))
    if "expired" in expected:
        with pytest.raises(RuntimeError, match="guard"):
            resume.incident_points(*pair)
    else:
        resume.incident_points(*pair)
    rows = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in rows] == ["original", "incident"]
    assert [line.split()[-1] for line in rows] == expected
    assert all(f"observed {now.isoformat()} disks=3" in line for line in rows)


@pytest.mark.parametrize("fault", ["duplicate", "clock", "lost", "identity"])
def test_inventory_must_be_verified_before_reporting_deadlines(pair, fault, monkeypatch, capsys):
    client, _, _, rolling = pair
    point = client.point.get("b")
    if fault == "duplicate":
        point.disks[0].disk = client.point.get("a").disks[0].disk
        rolling["points"]["b"]["frozen"][point.disks[0].name] = point.disks[0].disk
    elif fault == "clock":
        point.made = point.made.replace(tzinfo=None)
    elif fault == "lost":
        client.disk.get(point.disks[0].disk).lost = True
    else:
        point.id = "other"
    monkeypatch.setattr(resume, "time", Obj(time=FIRST_END.timestamp))
    with pytest.raises(RuntimeError, match="guard"):
        resume.incident_points(*pair)
    assert not capsys.readouterr().out
