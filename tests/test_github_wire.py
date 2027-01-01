import base64, hashlib, pytest
from fastapi import HTTPException
from server.github_wire import AppWire

REV, TREE, NEW_COMMIT, NEW_TREE = 'a'*40, 'c'*40, 'b'*40, 'd'*40
HEAD, BASE, REPO, REPO_ID, INSTALL, PATH = 'relay/job', 'main', 'demo/lib', 41, 87, 'a.js'

def plan_for(source):
    return {'repo_id': REPO_ID, 'repo': REPO, 'installation': INSTALL, 'base': BASE,
            'revision': REV, 'head': HEAD, 'path': PATH,
            'sha256': hashlib.sha256(source.encode('utf-8')).hexdigest(),
            'title': 'title', 'message': 'message', 'body': 'body'}

class Stub:
    def __init__(self):
        self.posts, self.branch, self.pr = [], False, None
        self.pr_obj = {'number': 7, 'title': 'title', 'body': 'body', 'draft': False,
                       'html_url': 'https://github.com/demo/lib/pull/7', 'state': 'open',
                       'head': {'sha': NEW_COMMIT, 'ref': HEAD, 'repo': {'id': REPO_ID, 'full_name': REPO}},
                       'base': {'sha': REV, 'ref': BASE, 'repo': {'id': REPO_ID, 'full_name': REPO}}}

    def __call__(self, method, path, *, params=None, body=None):
        if method == 'GET':
            if path == '/installation/repositories':
                return {'total_count': 1, 'repositories': [{'id': REPO_ID, 'private': False, 'default_branch': BASE, 'full_name': REPO}]}
            if path == f'/repos/{REPO}/git/ref/heads/{HEAD}':
                return {'object': {'sha': NEW_COMMIT}} if self.branch else None
            if path == f'/repos/{REPO}/git/ref/heads/{BASE}':
                return {'object': {'sha': REV}}
            if path == f'/repos/{REPO}/git/commits/{REV}':
                return {'sha': REV, 'tree': {'sha': TREE}}
            if path == f'/repos/{REPO}/pulls':
                return [self.pr_obj] if self.pr else []
            if path.startswith(f'/repos/{REPO}/commits/'):
                return {'sha': path.rsplit('/', 1)[-1], 'commit': {'message': 'message'}, 'parents': [{'sha': REV}], 'files': [{'filename': PATH}]}
            if path == f'/repos/{REPO}/contents/{PATH}':
                b64 = base64.b64encode(b'synthetic edited text\n').decode()
                return {'type': 'file', 'size': 22, 'encoding': 'base64', 'content': '\n'.join(b64[i:i+12] for i in range(0, len(b64), 12))}
        else:
            self.posts.append((path, body))
            if path == f'/repos/{REPO}/git/trees': return {'sha': NEW_TREE}
            if path == f'/repos/{REPO}/git/commits': return {'sha': NEW_COMMIT}
            if path == f'/repos/{REPO}/git/refs':
                self.branch = True
                return {'ref': body['ref'], 'object': {'sha': body['sha']}}
            if path == f'/repos/{REPO}/pulls':
                self.pr = self.pr_obj
                return self.pr_obj
        raise AssertionError(f'unexpected {method} {path}')

def test_appwire(monkeypatch):
    source = 'synthetic edited text\n'
    plan = plan_for(source)
    wire = AppWire(REPO_ID, REPO, INSTALL, lambda: 'synthetic', check=lambda p: True)
    stub = Stub()
    monkeypatch.setattr(wire, '_req', stub)
    try:
        assert wire.inspect()['repo_id'] == REPO_ID
        result = wire.write(plan, source)
        assert result == {'url': 'https://github.com/demo/lib/pull/7', 'number': 7, 'commit': NEW_COMMIT, 'state': 'open'}
        posts = dict(stub.posts)
        assert posts[f'/repos/{REPO}/git/trees']['base_tree'] == TREE
        assert posts[f'/repos/{REPO}/git/refs'] == {'ref': f'refs/heads/{HEAD}', 'sha': NEW_COMMIT}
        assert posts[f'/repos/{REPO}/pulls']['draft'] is False
        assert stub.pr_obj['head']['repo']['id'] == REPO_ID
        n = len(stub.posts)
        with pytest.raises(HTTPException): wire.write(plan, source)
        assert len(stub.posts) == n
        with pytest.raises(HTTPException): wire.write(dict(plan, repo_id=999), source)
        with pytest.raises(HTTPException): wire.write(dict(plan, sha256='0'*64), source)
        wire2 = AppWire(REPO_ID, REPO, INSTALL, lambda: 'synthetic', check=lambda p: False)
        monkeypatch.setattr(wire2, '_req', stub)
        with pytest.raises(HTTPException): wire2.write(plan, source)
        wire2.close()
        def overbroad(method, path, *, params=None, body=None):
            if path == '/installation/repositories':
                return {'total_count': 2, 'repositories': [{'id': REPO_ID, 'private': False, 'default_branch': BASE, 'full_name': REPO}, {'id': 42, 'private': False, 'default_branch': BASE, 'full_name': 'other/repo'}]}
            return stub(method, path, params=params, body=body)
        monkeypatch.setattr(wire, '_req', overbroad)
        with pytest.raises(HTTPException): wire.inspect()
    finally:
        wire.close()
