import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { route, reviewLink, link, query, api } = await vite.ssrLoadModule('/src/hubApi.ts')

test('Historical task versions keep their original scope', () => {
  const old = 'ws_' + 'a'.repeat(32)
  for (const prefix of ['#/tasks/', '#/projects/workstreams/']) {
    const target = route(prefix + old + '?v=3')
    assert.equal(target.legacy, old)
    assert.equal(target.pid, undefined)
    assert.deepEqual([...target.params], [['v', '3']])
    assert.equal(route(prefix + old + '?v=3&candidate=build4'), undefined)
    assert.equal(route(prefix + old + '?v=3&v=4'), undefined)
  }
  assert.equal(route('#/p/acme/tasks/' + old + '?v=3'), undefined)
})

test('Environment and candidate links stay scoped to their collections', () => {
  const path = query(link('acme', 'services', 'api'), { env: 'base', view: 'list', detail: 'full' })
  assert.equal(route(path).params.get('env'), 'base')
  assert.equal(api({ id: 'acme' }, 'services', 'base'), '/projects/acme/services?environment_id=base')
  assert.equal(route('#/p/acme/tasks/t?candidate=build2').params.get('candidate'), 'build2')
  for (const suffix of ['tasks/t?env=prod', 'incidents/i?candidate=c', 'deployments/d?candidate=c',
    'services/s?env=a&env=b', 'tasks/t?version=0', 'tasks/t?review=bad/path', 'tasks/../services',
    'services?detail=full', 'settings?env=prod', 'tasks/t?candidate=c?candidate=d']) {
    assert.equal(route('#/p/acme/' + suffix), undefined, suffix)
  }
})

test('Only pending review links for the same project, target, decision and version can open', () => {
  for (const [kind, section] of [['task', 'tasks'], ['deployment', 'deployments'], ['compensation', 'incidents']]) {
    const href = link('acme', section, 'record')
    const review = { kind, href, project_id: 'acme', target_id: 'record', id: 'r', version: 3, status: 'pending' }
    const valid = route(reviewLink(review))
    assert.equal(valid.params.get('version'), '3')
    assert.equal(valid.params.get('review'), 'r')
    for (const change of [{ project_id: 'other' }, { target_id: 'other' }, { status: 'approved' },
      { version: -1 }, { href: href + '?version=2' }, { href: href + '?review=other' },
      { href: '#/p/acme/services/record' }, { href: 'https://other.invalid/' }]) {
      assert.equal(reviewLink({ ...review, ...change }), undefined)
    }
  }
})
