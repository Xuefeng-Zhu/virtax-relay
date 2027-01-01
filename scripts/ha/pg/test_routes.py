"""In-memory route selection for an alias-first boot. Never invoke the host's ip tool."""

import pytest

from scripts.ha.pg import routes

NODES = ["172.31.2.10", "172.31.2.11", "172.31.2.12"]
PRIMARY = NODES[1]
WORKER = "172.31.2.21"
LAYOUT = {"local": 1, "nodes": NODES}
GATEWAY = "172.31.0.1"
REMOTE = ["172.31.16.10", "172.31.32.12"]
CROSS_AZ = {"local": 1, "nodes": [REMOTE[0], PRIMARY, REMOTE[1]]}


class Network:
    def __init__(self):
        self.addresses = [
            dict(ifname="ens5", addr_info=[dict(local=addr, prefixlen=20) for addr in (WORKER, PRIMARY)])
        ]
        self.routes = {addr: dict(dev="ens5", prefsrc=WORKER) for addr in NODES}
        self.routes[PRIMARY].update(type="local", dev="lo", uid=1000, flags=[])
        self.local = dict(
            type="local", table="local", protocol="kernel", scope="host", dev="ens5", prefsrc=WORKER
        )
        self.link = dict(dst="172.31.0.0/20", dev="ens5", protocol="kernel", scope="link")
        self.fib = {}
        self.defaults = []
        self.exact = {PRIMARY: [self.local]}
        self.writes = []

    def ip(self, *args):
        if args == ("address", "show"):
            return self.addresses
        if args[:-1] == ("route", "get"):
            return [self.routes[args[-1]]]
        if args[:-1] == ("route", "get", "fibmatch"):
            return [self.fib.get(args[-1], self.link)]
        if args == ("route", "show", "table", "all", "exact", "0.0.0.0/0"):
            return self.defaults
        if args[:-1] == ("route", "show", "table", "all", "exact"):
            return self.exact.get(args[-1].removesuffix("/32"), [])
        assert args[:2] in (("route", "add"), ("route", "replace"))
        self.writes.append(" ".join(args))
        dest = args[2] if args[1] == "add" else args[3]
        self.routes[dest.removesuffix("/32")]["prefsrc"] = args[-1]
        return []


@pytest.fixture
def net(monkeypatch):
    network = Network()
    monkeypatch.setattr(routes, "ip", network.ip)
    return network


@pytest.fixture
def zones(net):
    net.addresses[0]["addr_info"].append(dict(local=WORKER, prefixlen=32))
    default = dict(dst="default", dev="ens5", gateway=GATEWAY, protocol="dhcp", metric=100)
    net.defaults = [dict(default, table="main", prefsrc=WORKER)]
    for dest in REMOTE:
        net.routes[dest] = dict(dst=dest, dev="ens5", gateway=GATEWAY, prefsrc=WORKER, uid=0)
        # A FIB match may omit the preferred source shown by the resolved lookup.
        net.fib[dest] = default.copy()
    return net


@pytest.mark.parametrize("explicit_gateway_link", [False, True])
def test_cross_az_preserves_dhcp_gateway_and_repairs_only_alias_sources(zones, explicit_gateway_link):
    if explicit_gateway_link:
        zones.fib[GATEWAY] = dict(dst=GATEWAY, protocol="dhcp", scope="link", dev="ens5")
    zones.routes[PRIMARY]["prefsrc"] = PRIMARY
    routes.correct(CROSS_AZ, WORKER)
    routes.correct(CROSS_AZ, WORKER)
    assert zones.writes == [
        f"route add {addr}/32 via {GATEWAY} dev ens5 src {PRIMARY}" for addr in REMOTE
    ]


@pytest.mark.parametrize(
    "unsafe",
    [
        lambda n: n.defaults.clear(),
        lambda n: n.defaults.append(dict(n.defaults[0], metric=200)),
        lambda n: n.defaults[0].update(protocol="static"),
        lambda n: n.defaults[0].update(nexthops=[dict(dev="ens5"), dict(dev="ens6")]),
        lambda n: n.fib[REMOTE[1]].update(table="custom"),
        lambda n: n.fib[REMOTE[1]].update(dst="172.31.32.0/20"),
        lambda n: n.fib[REMOTE[1]].update(gateway="172.31.0.2"),
        lambda n: n.routes[REMOTE[1]].update(gateway="172.31.32.1"),
        lambda n: n.routes[REMOTE[1]].update(nhid=2),
        lambda n: n.exact.update({REMOTE[1]: [dict(protocol="static")]}),
        lambda n: n.link.update(dev="ens6"),
        lambda n: n.link.update(gateway="172.31.0.2"),
    ],
)
def test_reject_unverified_routed_peer_before_any_change(zones, unsafe):
    unsafe(zones)
    with pytest.raises(RuntimeError):
        routes.correct(CROSS_AZ, WORKER)
    assert not zones.writes


@pytest.mark.parametrize("duplicate_alias", [False, True])
def test_alias_first_boot_repairs_only_three_host_routes_once(net, duplicate_alias):
    if duplicate_alias:
        net.addresses[0]["addr_info"].append(dict(local=WORKER, prefixlen=32))
        del net.routes[PRIMARY]["type"]
    routes.correct(LAYOUT, WORKER)
    routes.correct(LAYOUT, WORKER)
    assert net.writes == [
        f"route add {NODES[0]}/32 dev ens5 scope link src {PRIMARY}",
        f"route replace local {PRIMARY}/32 table local dev ens5 proto kernel scope host src {PRIMARY}",
        f"route add {NODES[2]}/32 dev ens5 scope link src {PRIMARY}",
    ]


def test_correct_sources_leave_routed_subnets_untouched(net):
    remote = "10.22.44.11"
    net.routes[remote] = dict(dev="ens5", gateway="172.31.0.1", prefsrc=PRIMARY)
    net.routes[PRIMARY]["prefsrc"] = net.routes[NODES[0]]["prefsrc"] = PRIMARY
    routes.correct(dict(local=1, nodes=[*NODES[:2], remote]), WORKER)
    assert not net.writes


@pytest.mark.parametrize(
    "unsafe",
    [
        lambda n: n.routes[NODES[2]].update(gateway="172.31.0.1"),
        lambda n: n.routes[NODES[2]].update(prefsrc="172.31.2.99"),
        lambda n: n.routes[NODES[2]].update(dev="ens6"),
        lambda n: n.exact.update({NODES[2]: [dict(protocol="static")]}),
        lambda n: n.link.update(nexthops=[dict(dev="ens5"), dict(dev="ens6")]),
        lambda n: n.local.update(protocol="static"),
        lambda n: n.local.update(dev="ens6"),
        lambda n: n.exact[PRIMARY].append(dict(protocol="static")),
        lambda n: n.addresses.append(dict(ifname="ens6", addr_info=[dict(local=WORKER)])),
        lambda n: n.addresses[0]["addr_info"].pop(0),
    ],
)
def test_unsafe_selection_never_partially_changes_routes(net, unsafe):
    unsafe(net)
    with pytest.raises(RuntimeError):
        routes.correct(LAYOUT, WORKER)
    assert not net.writes
