import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { Directory, Compute, AddCompute, Checks } = await vite.ssrLoadModule('/src/Cloud.tsx')
const render = (component, props) => renderToStaticMarkup(createElement(component, props))
const worker = {
  id: 'atlas-linux-1',
  name: 'Atlas Linux 1',
  cpu: 4,
  arch: 'x86-64',
  memory_mib: 8192,
}
const candidate = {
  id: 'linux',
  kind: 'host',
  name: 'Atlas Linux',
  version: 'Linux 6.17',
  compatible: true,
  nodes: [worker],
  checks: [{ label: 'Host module', ok: true, detail: 'Loaded' }],
  capabilities: ['Single worker'],
}
const ready = {
  ...candidate,
  status: 'ready',
  generation: 4,
  last_seen: '2026-12-29T13:15:00Z',
  capacity: 1,
  used: 0,
  active_jobs: 0,
}
const workspace = {
  role: 'owner',
  simulated: true,
  profile: 'atlas-owner',
  tenant: 'atlas',
  operator_enabled: true,
  pools: [ready],
  catalog: [candidate],
}
const forbidden = () => assert.fail('render must never grant access or dispatch a job')
function inventory(ws = {}, args = {}) {
  return render(Compute, {
    ws: { ...workspace, ...ws },
    firstJob: forbidden,
    add: forbidden,
    change: forbidden,
    ...args,
  })
}

test('the sample picker keeps both workspaces accessible and never enters a private link', () => {
  for (const compact of [true, false]) {
    const html = render(Directory, { compact, denied: true })
    assert.match(html, /Choose a workspace/)
    assert.match(html, /Local simulation/)
    assert.match(html, /This profile is unavailable/)
    assert.equal((html.match(/href="\/\?profile=/g) || []).length, 6)
    assert.doesNotMatch(html, /href="\/connect|<input/)
    assert.equal(html.includes('Try sample'), !compact)
  }
})

test('unlinked workspace starts at setup, only owners see enrollment', () => {
  const empty = inventory({ pools: [] })
  assert.match(empty, /Prepare compute/)
  assert.match(empty, /Add compute/)
  assert.doesNotMatch(empty, /Run first job|Ready nodes/)
  for (const role of ['operator', 'viewer']) {
    const html = inventory({ role, pools: [] })
    assert.match(html, /Ask the workspace owner/)
    assert.doesNotMatch(html, /Add compute|Run first job/)
    assert.equal(render(AddCompute, { ws: { ...workspace, role } }), '')
  }
})

test('a first job shortcut needs current authority, an idle UI and no previous jobs', () => {
  assert.match(inventory(), /Run first job/)
  assert.match(inventory({ role: 'operator' }), /Run first job/)
  assert.doesNotMatch(inventory({ role: 'viewer' }), /Run first job/)
  assert.doesNotMatch(inventory({ role: 'operator', operator_enabled: false }), /Run first job/)
  assert.doesNotMatch(inventory({}, { busy: true }), /Run first job/)
  assert.doesNotMatch(inventory({}, { jobs: [{ status: 'cancelled' }] }), /Run first job/)
  assert.match(inventory({ pools: [{ ...ready, used: 1 }] }), /Busy · no idle slots/)
  for (const status of ['stale', 'disconnected', 'unlinked']) {
    const html = inventory({ pools: [{ ...ready, status }] })
    assert.doesNotMatch(html, /Run first job/)
    if (status !== 'unlinked') assert.match(html, />Reconnect</)
  }
})

test('a failed or incomplete report cannot grant. Valid reports still require both decisions', () => {
  const check = (patch) =>
    render(Checks, {
      candidate: { ...candidate, ...patch },
      readAt: Date.parse(ready.last_seen),
      refresh: forbidden,
    })
  for (const patch of [
    { nodes: [] },
    { checks: [] },
    { checks: [{ label: 'KVM', ok: null }] },
    { compatible: false },
  ]) {
    const html = check(patch)
    assert.match(html, /Incompatible host/)
    assert.match(html, /Refresh report/)
    assert.doesNotMatch(html, /checkbox/)
  }
  const html = check({})
  assert.match(html, /Read at/)
  assert.match(html, /4 vCPU · 8 GiB/)
  assert.match(html, /Allow simulated dispatch/)
  assert.doesNotMatch(html, /checked=""/)
  assert.match(html, /class="dark" disabled/)
})

test('native Compute discloses cost, retains the run after unlink and never offers another trial', () => {
  const native = inventory({ simulated: false })
  assert.match(native, /Cloud charges may apply/)
  assert.doesNotMatch(native, /Simulate missed|operator access|AWS/)
  const released = inventory(
    { simulated: false, pools: [{ ...ready, status: 'unlinked' }] },
    { jobs: [{ status: 'cancelled' }] },
  )
  assert.match(released, /retained in Fleet/)
  assert.doesNotMatch(released, /Add compute|Run first job/)
})
