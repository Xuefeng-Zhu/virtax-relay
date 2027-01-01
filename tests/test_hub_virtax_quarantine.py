"""The isolated hardware path cannot authorize a legacy, unsealed incident."""

from dataclasses import replace

import pytest
import virtax
from test_hub_virtax import Lab, intent

from scripts import hub_virtax_quarantine as q
from server.provider import Pending, ReviewRequired


@pytest.mark.parametrize("fault", [None, "missing", "source", "nic", "health", "unavailable"])
def test_only_scoped_checks_with_stopped_original(monkeypatch, fault):
    lab = Lab()
    lab.placement = replace(lab.placement, nics=frozenset({"lan"}))
    lab.source.shape.devices = [d for d in lab.source.shape.devices if isinstance(d, virtax.BlockDevice)]
    lab.source.shape.devices.append(virtax.NetDevice(name="lan", network="original-net", egress=False))
    lab.prepare()
    (cut,) = lab.api.state["points"].values()
    cut.pop("challenge")
    if fault != "source":
        lab.source.phase = lab.source.wanted = "stopped"
        lab.source.on = None
    monkeypatch.setattr(q, "read", lambda _: "wrong" if fault == "nic" else "original-net")
    calls = []

    def observe(key, action, arg):
        assert key != "src"
        calls.append(action)
        if action == "status":
            return dict(stage="ready", state="active", daemon="active")
        if action == "health":
            if fault == "unavailable":
                raise Pending("Fixture unavailable")
            return dict(orders=1, ok=fault != "health", services=list(q.SERVICES))
        assert action == "read"
        if fault == "missing":
            raise Pending("Fixture unavailable")
        return lab.guest(key, action, arg)

    adapter = q.Quarantine(
        lab.client, state=lab.api.state, guard=lab.guard, journal=lab.journal, guest=observe
    )
    op = intent("incident")
    try:
        if fault in ("nic", "source", "health"):
            with pytest.raises(ReviewRequired):
                adapter.observe(op, "point", lab.expires)
            if fault != "health":
                assert not lab.requests
            return
        result = adapter.observe(op, "point", lab.expires)
        assert calls == ["status", "health", "read"]
        assert (result["health"] == "unavailable") == (fault == "unavailable")
        assert (result["orders"] is None) == (fault == "unavailable")
        assert not any(result[k] for k in ("investigable", "verified_memory", "detached"))
        assert result["sample"] == ("unavailable" if fault == "missing" else "returned")
        assert adapter.state["environments"]["incident"]["status"] != "active"
        assert lab.guests[result["machine_id"]]["sync"]
    finally:
        if "incident" in adapter.state["environments"]:
            adapter.release(op)
        assert list(lab.client.machine.items) == ["src"]
        assert list(lab.client.point.items) == ["point"]
        assert not lab.client.network.items
        assert not {"fork-verified", "before:detach-sync"}.intersection(e for _, e, _ in lab.events)
