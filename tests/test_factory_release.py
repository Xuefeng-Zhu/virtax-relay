import concurrent.futures
from copy import deepcopy

import pytest

from test_verify_workstream import run_cli
from test_workstreams import directory, cloud, line, post, evaluate, SPEC, binding, token, get
from scripts import verify_workstream
from server.github_demo import DemoWire
from server import repo_patch, workstreams


@pytest.fixture
def sample(line, tmp_path):
    q = line
    q.query("TRUNCATE factory_versions,github_grants,github_issue_claims")
    wire = DemoWire(tmp_path / 'mock.db', workstreams.BASE_PIN, repo_patch.base())
    q.client.app.state.workstreams.github_wires['atlas'] = wire
    return q, wire


def request(q, path, data=None, role='owner', status=200):
    headers = q.auth[role] | {'Idempotency-Key': token(q, role), 'Origin': 'http://testserver'}
    if data is None:
        r = q.client.get(path, headers=headers)
    else:
        r = q.client.post(path, json=data, headers=headers)
    assert r.status_code == status, r.text
    return r.json()


def ref(x):
    return {k: x[k] for k in ('code', 'version', 'digest')}


def start(q, *, linked=True):
    response = request(q, '/api/factory')
    c = response['connection']
    first = response['blueprints'][0]
    spec = request(q, '/api/factory/versions', {
        'base': ref(first), 'mode': 'replay', 'pool': 'cluster', 'repairs': 1, 'minutes': 10,
    })
    if not linked:
        return post(q, '', SPEC | {'factory': ref(spec), 'request': 'Parse the ftn alias.'})
    return post(q, '', SPEC | {
        'factory': ref(spec),
        'github': {
            'base': c['default_branch'],
            'issue_number': 1,
            'repo_id': c['repo_id'],
            'installation': c['installation'],
            'revision': c['revision'],
            'epoch': c['epoch'],
        },
    })


def selected(q, *, linked=True):
    task = start(q, linked=linked)
    path = '/' + task['id']
    k = binding(task)
    post(q, path + '/approve', k)
    v = evaluate(q, path, k)['versions'][-1]
    sha = v['report']['branches'][1]['attempts'][-1]['sha256']
    post(q, path + '/select', k | {'branch': 'B', 'sha256': sha})
    return '/api/factory/tasks/' + task['id'] + '/publication'


@pytest.mark.parametrize("linked", [False, True], ids=["request", "github-issue"])
def test_blueprint_draft_replays_offline(sample, tmp_path, linked):
    q, wire = sample
    task = selected(q, linked=linked).split("/")[-2]
    draft = tmp_path / "draft.zip"
    draft.write_bytes(get(q, f"/{task}/draft?version=1").content)
    result = run_cli(draft)
    assert result.returncode == 0, result.stderr
    assert "3 Git replays" in result.stdout
    assert wire.count() == 0

    _, row = verify_workstream.read_record(draft)
    version = row["version"]
    assert version["factory"]["minutes"] == 10
    if linked:
        version["github"]["issue"]["title"] += "!"
    else:
        version["request"] += "!"
    with pytest.raises(ValueError, match="Reviewed specification changed"):
        verify_workstream.check_ledger(row)


def test_blueprint_rejects_inconsistent_bindings(sample):
    q, _ = sample
    task = selected(q).split("/")[-2]
    _, record = verify_workstream.decode_record(get(q, f"/{task}/draft?version=1").content)
    for field, change in (
        ("factory", {"digest": "0" * 64}),
        ("factory", {"budget": 4}),
        ("github", {"mode": "app"}),
        ("github", {"revision": "a" * 40}),
        ("github", {"revoked": True}),
        ("github", {"issue": {"number": 1}}),
    ):
        row = deepcopy(record)
        version = row["version"]
        version[field].update(change)
        version["digest"] = workstreams.digest(version)
        with pytest.raises(ValueError):
            verify_workstream.check_ledger(row)


def test_create_ready_pr_is_idempotent(sample):
    q, wire = sample
    path = selected(q)
    get = request(q, path)
    assert wire.count() == 0
    body = {'approval': get['approval'], 'confirm': 'create-ready-pr'}
    receipt = request(q, path, body)
    assert receipt['receipt']['status'] == 'succeeded'
    request(q, path, body)
    assert wire.count() == 1
    assert len(q.query("SELECT id FROM operations WHERE kind='github_pr'")) == 1


def test_reconcile_recovers_lost_reply(sample):
    q, wire = sample
    path = selected(q)
    wire.lose_reply = True
    request(q, path, {"approval": request(q, path)["approval"], "confirm": "create-ready-pr"})
    receipt = request(q, path + '/reconcile', {})
    assert receipt['receipt']['status'] == 'succeeded'
    assert wire.count() == 1


def test_stale_or_wrong_approval_rejected(sample):
    q, wire = sample
    path = selected(q)
    get = request(q, path)
    request(q, path, {'approval': '0' * 64, 'confirm': 'create-ready-pr'}, status=409)
    wire.change_base('a' * 40)
    request(q, path, {'approval': get['approval'], 'confirm': 'create-ready-pr'}, status=409)
    assert wire.count() == 0


def test_publication_forbidden_for_read_role(sample):
    q, wire = sample
    path = selected(q)
    request(q, path, role='read', status=403)
    assert wire.count() == 0


def test_factory_create_duplicate_conflict(sample):
    q, wire = sample
    task = start(q)
    spec = task['versions'][-1]['factory']
    c = wire.inspect()
    conn = request(q,'/api/factory')['connection']
    post(q, '', SPEC | {'factory': ref(spec), 'github': {
        'repo_id': c['repo_id'], 'installation': c['installation'],
        'base': c['default_branch'], 'revision': conn['revision'],
        'epoch': conn['epoch'], 'issue_number': 1}}, expect=(409,))


def test_factory_version_pin_replay_guards(sample):
    q, wire = sample
    task = start(q)
    factory = task['versions'][-1]['factory']
    body = {'base': ref(factory), 'mode': 'replay', 'pool': 'cluster',
            'repairs': 0, 'minutes': 5}
    request(q, '/api/factory/versions', body)
    pinned = get(q, '/' + task['id']).json()['versions'][-1]['factory']
    assert pinned['digest'] == factory['digest']
    assert pinned['version'] == factory['version']
    request(q, '/api/factory/versions', body, role='red', status=403)
    request(q, '/api/factory/versions',
         dict(body, base=ref(dict(factory, digest='0' * 64))), status=409)


def test_lost_create_request_reconciles_to_review(sample):
    q, wire = sample
    path = selected(q)
    publication = request(q, path)
    body = {'approval': publication['approval'], 'confirm': 'create-ready-pr'}
    dispatches = []

    def lost(payload, source):
        dispatches.append(payload)
        raise TimeoutError('simulated lost request')

    wire.write = lost
    receipts = [request(q, path, body), request(q, path + '/reconcile', {}),
                request(q, path, body)]
    for receipt in receipts:
        status = receipt['receipt']['status']
        assert status == 'review'
    assert len(dispatches) == 1
    assert wire.count() == 0


def test_factory_webhook_installation_deleted(sample):
    q, wire = sample
    import hashlib
    import hmac
    import json
    import uuid

    from fastapi import HTTPException
    from server import factory_link

    path = selected(q)
    current = request(q,path)
    secret = b'x' * 32
    raw = json.dumps({'action': 'deleted',
                      'installation': {'id': wire.inspect()['installation']}}).encode()
    delivery = str(uuid.uuid4())

    def headers(sig):
        return {'x-hub-signature-256': sig, 'x-github-event': 'installation',
                'x-github-delivery': delivery}

    good = 'sha256=' + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    db = q.client.app.state.workstreams.database.connect()
    with db, db.transaction():
        with pytest.raises(HTTPException) as denied:
            factory_link.webhook(db, wire, secret, headers('sha256=' + '0' * 64), raw)
        assert denied.value.status_code in (401, 403)
        factory_link.webhook(db, wire, secret, headers(good), raw)
        second = factory_link.webhook(db, wire, secret, headers(good), raw)
        assert second['duplicate'] is True
    assert request(q,'/api/factory')['connection']['revoked'] is True
    request(q, path, {'approval': current['approval'],
                   'confirm': 'create-ready-pr'}, status=409)


def test_switch_rule_requires_new_approval(sample):
    q, wire = sample
    task = start(q)
    path = "/" + task["id"]
    v = task["versions"][-1]
    k = binding(task)
    post(q, path + "/approve", k)

    saved = request(q, "/api/factory/versions", {
        "base": ref(v["factory"]),
        "mode": "replay",
        "pool": "cluster",
        "minutes": 5,
        "repairs": 1,
    })
    revised = post(q, path + "/revise", SPEC | k | {"factory": ref(saved)})

    revised = revised["versions"][-1]
    assert revised["stage"] == "review"
    assert not revised.get("approved_by")
    assert revised["digest"] != k["digest"]
    assert revised["github"] == v["github"]

    request(q, "/api/workstreams" + path + "/approve", k, status=409)


def test_parallel_single_write(sample):
    q, wire = sample
    url = selected(q)
    approve = request(q, url)["approval"]
    body = {"approval": approve, "confirm": "create-ready-pr"}

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: request(q, url, body), range(2)))

    for receipt in receipts:
        assert receipt["receipt"]["status"] in ("review", "succeeded")

    reconciled = request(q, url + "/reconcile", {})
    assert reconciled["receipt"]["status"] == "succeeded"
    assert reconciled["receipt"]["attempts"] == 1
    assert wire.count() == 1
