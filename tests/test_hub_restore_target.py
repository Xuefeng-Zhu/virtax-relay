from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_hub_virtax import Lab, intent

from server.hub_virtax import check_target
from server.provider import ReviewRequired


def make_worker(architecture="x86-64", controllers=(), **overrides):
    fields = {
        "kind": "worker",
        "name": "dev-1",
        "health": "alive",
        "membership": "serving",
        "placement": "included",
        "held": None,
        "has": SimpleNamespace(architecture=architecture, interrupt_controllers=controllers),
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def make_needs(architecture="x86-64", controller=None):
    return SimpleNamespace(architecture=architecture, interrupt_controller=controller)


def assert_refused(worker, needs):
    with pytest.raises(ReviewRequired):
        check_target(worker, needs, "dev-1")


def test_accepts_ready_x86_worker():
    assert check_target(make_worker(), make_needs(), "dev-1") is None


def test_controller_requirement_depends_on_architecture():
    assert_refused(make_worker("arm64", ("gic-v3",)), make_needs("arm64"))
    assert_refused(make_worker("x86-64", ("gic-v3",)), make_needs("x86-64", "gic-v3"))


@pytest.mark.parametrize(
    "field, value",
    [
        ("kind", "hub"),
        ("name", "dev-2"),
        ("health", "dead"),
        ("membership", "draining"),
        ("placement", "excluded"),
        ("held", "maintenance"),
        ("has", None),
    ],
)
def test_refuses_invalid_worker_field(field, value):
    assert_refused(make_worker(**{field: value}), make_needs())


@pytest.mark.parametrize(
    "worker_arch, needed_arch",
    [
        ("x86-64", "arm64"),
        ("arm64", "x86-64"),
        ("riscv64", "x86-64"),
        ("x86-64", "riscv64"),
        ("riscv64", "riscv64"),
    ],
)
def test_refuses_incompatible_or_unknown_architecture(worker_arch, needed_arch):
    assert_refused(make_worker(worker_arch), make_needs(needed_arch))


@pytest.mark.parametrize("controller", ["gic-v2", "gic-v3"])
def test_accepts_available_arm_controller(controller):
    worker = make_worker("arm64", (controller,))
    needs = make_needs("arm64", controller)

    assert check_target(worker, needs, "dev-1") is None


@pytest.mark.parametrize(
    "available, required",
    [
        ((), "gic-v2"),
        ((), "gic-v3"),
        (("gic-v2",), "gic-v3"),
        (("gic-v3",), "gic-v2"),
    ],
)
def test_refuses_missing_arm_controller(available, required):
    assert_refused(make_worker("arm64", available), make_needs("arm64", required))


@pytest.mark.parametrize("available", [(), ("gic-v99",)])
def test_refuses_unknown_controller(available):
    assert_refused(make_worker("arm64", available), make_needs("arm64", "gic-v99"))


@pytest.mark.parametrize("target", [" HOST-ONE. ", "....", "  ", None])
def test_host_aliases_and_empty_ids_never_allocate(target):
    lab = Lab()
    lab.prepare()
    lab.placement = replace(lab.placement, target_host=target)
    with pytest.raises(ReviewRequired):
        lab.fork("a")
    assert len(lab.client.disk.items) == 6 and not lab.requests


@pytest.mark.parametrize("fail_at", [1, 2])
def test_rechecked_before_copies_and_before_create(fail_at):
    lab = Lab()
    lab.prepare()
    checks = []

    def node(name):
        checks.append(name)
        return make_worker(name=name, membership="draining" if len(checks) == fail_at else "serving")

    lab.client.cluster.node = node
    with pytest.raises(ReviewRequired, match="unavailable"):
        lab.fork("a")
    assert checks == ["dev"] * fail_at and not lab.requests
    if fail_at == 1:
        assert not lab.api.state["environments"]
    else:
        assert len(lab.client.disk.items) == 9
        assert "machine" not in lab.api.state["environments"]["a"]["resources"]
        lab.api.release(intent("a"))
    assert len(lab.client.disk.items) == 6 and not lab.client.network.items
