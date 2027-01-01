import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const vite = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { firstSampleHost, preferredPool, saveCompute, savedCompute } =
  await vite.ssrLoadModule('/src/defaultCompute.ts')

const owner = 'atlas-owner'
const linux = { id: 'linux', generation: 3 }
const cluster = { id: 'cluster', generation: 7 }

function storage(t) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const entries = new Map()
  const store = {
    getItem: (key) => entries.get(key) ?? null,
    setItem: (key, value) => entries.set(key, value),
    removeItem: (key) => entries.delete(key),
  }
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: store })
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous)
    else delete globalThis.localStorage
  })
  return store
}

test('new tasks use the sole ready pool or Linux regardless of catalog order', (t) => {
  storage(t)
  assert.equal(preferredPool(owner, []), undefined)
  assert.equal(preferredPool(owner, [cluster]), cluster)
  assert.equal(preferredPool(owner, [cluster, linux]), linux)
  assert.equal(preferredPool(owner, [linux, cluster]), linux)
  assert.equal(savedCompute(owner), '')
})

test('a saved choice matches the current grant and clearing it restores automatic placement', (t) => {
  storage(t)
  const current = { ...cluster, name: 'Atlas cluster' }
  assert.equal(saveCompute(owner, cluster), true)
  assert.equal(savedCompute(owner), 'cluster:7')
  assert.equal(preferredPool(owner, [linux, current]), current)
  assert.equal(saveCompute(owner), true)
  assert.equal(preferredPool(owner, [linux, current]), linux)
})

test('the same pool identifiers do not share preferences across roles or workspaces', (t) => {
  storage(t)
  saveCompute(owner, cluster)
  for (const profile of ['atlas-operator', 'atlas-viewer', 'cedar-owner']) {
    assert.equal(savedCompute(profile), '', profile)
    assert.equal(preferredPool(profile, [linux, cluster]), linux, profile)
    saveCompute(profile, linux)
  }
  assert.equal(preferredPool(owner, [linux, cluster]), cluster)
})

test('missing or superseded grants never fall back to another pool or a new generation', (t) => {
  storage(t)
  saveCompute(owner, cluster)
  const replacement = { ...cluster, generation: cluster.generation + 1 }
  for (const ready of [[], [linux], [replacement], [replacement, linux]]) {
    assert.equal(preferredPool(owner, ready), undefined)
  }
  assert.equal(preferredPool(owner, [linux, cluster]), cluster)
})

test('blocked storage leaves automatic placement usable and reports failed changes', (t) => {
  const store = storage(t)
  store.getItem = store.setItem = store.removeItem = () => {
    throw new Error('Storage unavailable')
  }
  assert.equal(savedCompute(owner), '')
  assert.equal(preferredPool(owner, [cluster, linux]), linux)
  assert.equal(saveCompute(owner, cluster), false)
  assert.equal(saveCompute(owner), false)
})

const host = {
  id: 'linux',
  kind: 'host',
  name: 'Atlas Linux',
  compatible: true,
  checks: [{ ok: true }, { ok: true }],
  nodes: [{ id: 'atlas-linux-1' }],
}
const sample = {
  profile: owner,
  tenant: 'atlas',
  simulated: true,
  role: 'owner',
  pools: [],
  catalog: [{ ...host, id: 'cluster', kind: 'cluster', name: 'Atlas cluster' }, host],
}

test('the first-use shortcut offers the checked Linux node to the sample owner', () => {
  assert.deepEqual(firstSampleHost(sample), { name: 'Atlas Linux', node: 'atlas-linux-1' })
  assert.equal(firstSampleHost({ ...sample, simulated: false }), undefined)
  for (const role of ['operator', 'viewer']) {
    assert.equal(firstSampleHost({ ...sample, role, profile: 'atlas-' + role }), undefined)
  }
})

test('any pool history, including a revoked link, requires explicit compute management', () => {
  for (const status of ['ready', 'stale', 'disconnected', 'unlinked']) {
    const pools = [{ ...cluster, status }]
    assert.equal(firstSampleHost({ ...sample, pools }), undefined, status)
  }
})

test('one-click consent requires a compatible Linux host, passing checks and exactly one node', () => {
  for (const catalog of [
    [],
    [sample.catalog[0]],
    [{ ...host, compatible: false }],
    [{ ...host, kind: 'cluster' }],
    [{ ...host, checks: [] }],
    [{ ...host, checks: [{ ok: true }, { ok: false }] }],
    [{ ...host, checks: [{ ok: 'true' }] }],
    [{ ...host, nodes: [] }],
    [{ ...host, nodes: [...host.nodes, { id: 'atlas-linux-2' }] }],
  ]) {
    assert.equal(firstSampleHost({ ...sample, catalog }), undefined, JSON.stringify(catalog))
  }
})
