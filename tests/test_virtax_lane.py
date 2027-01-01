from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from server import native, virtax_lane as m, virtax_target as t

IMAGE = 'f' * 64
SLOTS = {'a': 'A1', 'b': 'B1', 'c': 'B2'}
OWNER = SimpleNamespace(tenant='atlas', role='owner')


class _Machines:

    def __init__(self, vms):
        self._vms = vms

    def get(self, mid):
        return self._vms.get(mid)


class _Inside:

    def __init__(self):
        self.calls = []

    def exec(self, mid, argv, user=None, timeout=None):
        self.calls.append((mid, argv, user))
        return SimpleNamespace(ok=True)


def _client(image=IMAGE, disks=None, ons=None, drop=None, absent=()):
    disks = disks or {'a': 'da', 'b': 'db', 'c': 'dc'}
    ons = ons or {}
    vms = {}
    for mid, slot in SLOTS.items():
        if mid in absent: continue
        labels = {
            "relay-pool": "p",
            "relay-slot": slot,
            "relay-image": image,
            "relay-grant": "g",
            "relay-tenant": "atlas",
            "relay-generation": "1",
        }

        labels.pop(drop, None)
        vms[mid] = SimpleNamespace(id=mid, on=ons.get(mid, 'w'), labels=labels, disk=disks[mid])
    return SimpleNamespace(machine=_Machines(vms), inside=_Inside())


def _lane(client, **kw):
    args = dict(client=client, tenant='atlas', pool='p', worker='w', generation=1,
                grant='g', image=IMAGE, machines={'A1': 'a', 'B1': 'b', 'B2': 'c'},
                authorize=lambda: 'ready')
    args.update(kw)
    return m.Lane(**args)


def _svc(lane, local=False):
    return SimpleNamespace(task_lane=lane, local_development=local, app_gate=True)


def _v(): return {'field_id': 'nextTask', 'factory': {'mode': 'browser'}}


@pytest.fixture
def patched(monkeypatch):
    monkeypatch.setattr(native, '_running', lambda vm: vm)
    monkeypatch.setattr(native, '_boot', lambda vm: vm.disk)


@pytest.fixture
def lane(patched): return _lane(_client())


def test_open_ready(lane):
    assert lane.status() == 'ready'
    lane.open(lane.pin(), 'A1')
    assert lane._client.inside.calls == [('a', ['/opt/relay/bin/static-check'], 'relay')]


@pytest.mark.parametrize('case', ['stale', 'slot', 'label', 'disk', 'absent', 'disconnected', 'busy', 'revoked', 'kind'])
def test_fail_closed(patched, case):
    c = _client(drop='relay-image' if case == 'label' else None, absent=('a',) if case == 'absent' else (),
                disks={'a': 'd', 'b': 'd', 'c': 'dc'} if case == 'disk' else None,
                ons={'a': 'w2'} if case == 'disconnected' else None)
    ln = _lane(c, authorize=(lambda: case) if case in ('busy', 'revoked') else (lambda: 'ready'))
    with pytest.raises(HTTPException):
        if case == 'stale': _lane(c, generation=2).open(ln.pin(), 'A1')
        elif case == 'kind': ln.open({'kind': 'local'}, 'A1')
        else: ln.open(ln.pin(), 'Z9' if case == 'slot' else 'A1')
    assert c.inside.calls == []


def test_offer(lane):
    assert t.offer(_svc(lane), OWNER)['pin'] == lane.pin()
    assert t.offer(_svc(None, local=True), OWNER)['pin'] == {'kind': 'local'}
    assert t.offer(_svc(None), OWNER)['pin'] is None
    for actor in (SimpleNamespace(tenant='other', role='owner'),
                  SimpleNamespace(tenant='atlas', role='viewer')):
        assert t.offer(_svc(lane), actor)['pin'] is None


def test_bind_guard(lane):
    v = _v()
    t.bind(_svc(lane), OWNER, v, SimpleNamespace(target=t.Choice(**lane.pin())), None)
    assert v['target'] == lane.pin()
    t.guard(_svc(lane), OWNER, v)
    v['target'] = {'kind': 'local'}
    with pytest.raises(HTTPException): t.guard(_svc(lane), OWNER, v)


def test_bind_revoked(lane, patched):
    c, v = _client(), _v()
    with pytest.raises(HTTPException):
        t.bind(_svc(_lane(c, authorize=lambda: 'revoked')), OWNER, v,
               SimpleNamespace(target=t.Choice(**lane.pin())), None)
    assert c.inside.calls == []


def test_choice_local_extra_worker():
    with pytest.raises(ValidationError): t.Choice(kind='local', worker='w')


@pytest.mark.parametrize('bad', [{'image': 'bad'}, {'generation': 0}, {'bogus': 1}])
def test_choice_bad_pin(lane, bad):
    pin = dict(lane.pin()); pin.update(bad)
    with pytest.raises(ValidationError): t.Choice(**pin)


def test_bind_target_and_local_rules(lane):
    with pytest.raises(HTTPException):
        t.bind(_svc(lane), OWNER, _v(), SimpleNamespace(target=None), None)
    t.bind(_svc(None, local=True), OWNER, _v(), SimpleNamespace(target=t.Choice(kind='local')), None)
    v = _v(); v['github'] = {'mode':'app'}
    with pytest.raises(HTTPException):
        t.bind(_svc(None, local=True), OWNER, v, SimpleNamespace(target=t.Choice(kind="local")), None)


def test_bind_owner_only_and_grant_invalidation(lane):
    svc = _svc(lane); v = _v()
    t.bind(svc, OWNER, v, SimpleNamespace(target=t.Choice(**lane.pin())), None)
    t.guard(svc, OWNER, v)
    with pytest.raises(HTTPException):
        t.guard(svc, SimpleNamespace(tenant='atlas', role='member'), v)
    lane.grant = 'revoked'
    with pytest.raises(HTTPException):
        t.guard(svc, OWNER, v)


def test_revision_inherits_pin_cannot_retarget(lane):
    svc = _svc(lane); v = _v(); pin = lane.pin()
    t.bind(svc, OWNER, v, SimpleNamespace(target=t.Choice(**pin)), None)
    previous = dict(v)
    t.bind(svc, OWNER, v, SimpleNamespace(target=None), previous)
    with pytest.raises(HTTPException):
        t.bind(svc, OWNER, v, SimpleNamespace(target=t.Choice(**{**pin, 'grant': 'other'})), previous)


def test_bind_rejects_tailwind_and_native_without_factory(lane):
    with pytest.raises(HTTPException):
        t.bind(_svc(lane), OWNER, {**_v(), "snapshot":{"files":{"a.css":'@import "tailwindcss"'}}}, SimpleNamespace(target=t.Choice(**lane.pin())), None)
    v = _v(); v.pop('factory')
    with pytest.raises(HTTPException):
        t.bind(_svc(lane), OWNER, v, SimpleNamespace(target=t.Choice(**lane.pin())), None)


def _intent(lane):
    return {'step': 'A1', 'nonce': 'a' * 64, 'target': lane.pin()}


def _verified(lane):
    return {**_intent(lane), 'build': {}, 'screens': ['f' * 64]}


def _primed(lane):
    v = _v()
    v['target'] = lane.pin()
    t.record(v, 'guest_intent', _intent(lane))
    v.setdefault('events', []).append({'kind':'guest_intent',**_intent(lane)})
    return v


def test_guest_invalid_completions(lane):
    with pytest.raises(ValueError):
        t.record({**_v(),'target':lane.pin()}, 'guest_verified', _verified(lane))
    v = _primed(lane)
    t.record(v, 'guest_verified', _verified(lane)); v['events'].append({'kind':'guest_verified',**_verified(lane)})
    with pytest.raises(ValueError):
        t.record(v, 'guest_verified', _verified(lane))
    for mutate in (lambda d: d.update(nonce='b' * 64),
                   lambda d: d.update(target={**lane.pin(), 'grant': 'other'})):
        bad = _verified(lane); mutate(bad)
        with pytest.raises(ValueError):
            t.record(_primed(lane), 'guest_verified', bad)
    v = _primed(lane); v['field_id'] = 'wrong'
    with pytest.raises(ValueError):
        t.record(v, 'guest_verified', _verified(lane))


def test_configure_rejections(lane):
    svc = _svc(None); m.configure(svc, lane)
    other = _svc(None)
    started = _svc(None); started._started = True
    for bad in (svc, other, started):
        with pytest.raises(HTTPException):
            m.configure(bad, _lane(_client(),tenant='other') if bad is other else lane)
