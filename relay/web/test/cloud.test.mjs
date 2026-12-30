import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { Directory, Compute, Checks, PlacementBanner, PoolSummary } =
  await vite.ssrLoadModule('/src/Cloud.tsx')
const { readProfile, matchesProfile } = await vite.ssrLoadModule('/src/workspace.ts')
const { jobsAPI, pulse, QueueForm, route } = await vite.ssrLoadModule('/src/Fleet.tsx')
const { nextStep, Overview } = await vite.ssrLoadModule('/src/Overview.tsx')
const { Unauthorized } = await vite.ssrLoadModule('/src/model.ts')
const draw = (component, props) => renderToStaticMarkup(createElement(component, props))
const node = {
  id: 'atlas-cluster-1',
  name: 'Atlas cluster 1',
  cpu: 4,
  memory_mib: 8192,
  arch: 'x86-64',
}
const pool = {
  id: 'cluster',
  name: 'Atlas cluster',
  generation: 1,
  nodes: [node],
  status: 'ready',
  used: 0,
  capacity: 1,
  active_jobs: 1,
  last_seen: '2026-12-28T00:00:00Z',
}
const ws = {
  tenant: 'atlas',
  role: 'owner',
  profile: 'atlas-owner',
  simulated: true,
  operator_enabled: true,
  pools: [pool],
}

test('only the six demo profiles enter cloud mode and responses must match the active role and tenant', () => {
  const html = draw(Directory)
  assert.doesNotMatch(html, /<input|password/i)
  for (const tenant of ['atlas', 'cedar']) {
    for (const role of ['owner', 'operator', 'viewer']) {
      const profile = tenant + '-' + role
      assert.ok(html.includes('/?profile=' + profile + '#/fleet'))
      assert.equal(readProfile('?profile=' + profile), profile)
    }
  }
  for (const value of ['', 'atlas-admin', 'atlas-owner&profile=atlas-owner', 'atlas-owner%0A'])
    assert.equal(readProfile('?profile=' + value), undefined)
  assert.equal(matchesProfile('atlas-owner', ws), true)
  for (const change of [{ tenant: 'cedar' }, { role: 'operator' }, { simulated: false }])
    assert.equal(matchesProfile('atlas-owner', { ...ws, ...change }), false)
  assert.equal(route('#/compute', true).page, 'compute')
  assert.equal(route('#/compute').page, 'fleet')
})

test('inspection is read-only until explicit node selection and consent, and fails closed on failed checks', () => {
  const candidate = {
    ...pool,
    compatible: true,
    capabilities: ['Pause and resume'],
    checks: [{ label: 'Storage', detail: 'Space available', ok: true }],
  }
  const inspect = (patch) => draw(Checks, { candidate: { ...candidate, ...patch } })
  const compatible = inspect({})
  assert.match(compatible, /Select atlas-cluster-1/)
  assert.match(compatible, /Allow simulated dispatch/)
  assert.doesNotMatch(compatible, /checked=""/)
  assert.match(compatible, /<button class="dark" disabled/)
  const rejected = inspect({
    checks: [{ label: 'Kernel', detail: 'Requires Linux 6.17', ok: false }],
  })
  assert.match(rejected, /Requires Linux 6.17/)
  assert.match(rejected, /Incompatible host/)
  assert.doesNotMatch(rejected, /checkbox/)
  assert.match(rejected, /<button class="dark" disabled/)
  assert.match(draw(Checks, { candidate, pool }), /Already linked/)
})

test('owners manage pools and operator access, other profiles inspect only', () => {
  const inventory = (status, role = 'owner', active_jobs = 1) =>
    draw(Compute, { ws: { ...ws, role, pools: [{ ...pool, status, active_jobs }] } })
  assert.match(draw(PoolSummary, { ws: { ...ws, pools: [] } }), /Add compute/)
  assert.match(inventory('ready'), /Revoke operator access/)
  assert.match(inventory('ready'), /Simulate missed heartbeat/)
  assert.doesNotMatch(inventory('ready'), /Reconnect|Unlink/)
  assert.match(inventory('stale'), /Missed heartbeat/)
  assert.match(inventory('stale'), /Reconnect/)
  assert.match(inventory('disconnected'), /disabled="">Unlink/)
  assert.doesNotMatch(inventory('disconnected', 'owner', 0), /disabled="">Unlink/)
  for (const role of ['viewer', 'operator']) {
    const html = inventory('ready', role)
    assert.match(html, /atlas-cluster-1/)
    assert.doesNotMatch(html, /<button/)
  }
})

test('cloud jobs prefer a sole ready pool and existing jobs surface offline placement', () => {
  const pools = [pool, { ...pool, id: 'linux', status: 'stale' }]
  const form = draw(QueueForm, { role: 'owner', pools })
  assert.match(form, /aria-label="Compute pool" required/)
  assert.match(form, /value="linux" disabled/)
  assert.match(form, /value="cluster" selected/)
  assert.doesNotMatch(form, /<button class="dark" disabled/)
  for (const alternatives of [[pools[1]], [pool, { ...pool, id: 'linux' }], []]) {
    assert.match(
      draw(QueueForm, { role: 'owner', pools: alternatives }),
      /<button class="dark" disabled/,
    )
  }
  assert.doesNotMatch(draw(QueueForm, { role: 'operator' }), /Compute pool/)
  const placement = {
    pool_name: pool.name,
    node_id: node.id,
    generation: 1,
    status: 'disconnected',
  }
  assert.match(draw(PlacementBanner, { placement }), /Last dispatch <code>atlas-cluster-1/)
  const job = { manifest: { task: 'duration' }, status: 'review', placement }
  assert.equal(nextStep(job).title, 'Waiting for compute')
  assert.equal(nextStep({ ...job, unresolved: true }).kind, 'hold')
})

test('workspace changes keep the original intent, use only the profile header and surface revocation', async (t) => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push({ path, options })
    return calls.length === 4 ? Response.json({}, { status: 401 }) : Response.json(ws)
  })
  const body = { pool_id: 'cluster', action: 'link', generation: 0, nodes: [node.id] }
  const intent = { resource: 'compute', key: 'test-key', body, path: '' }
  for (let i = 0; i < 2; i++) await jobsAPI('', '', intent, undefined, ws.profile)
  assert.deepEqual(calls[0], calls[1])
  const { path, options } = calls[0]
  assert.equal(path, '/api/workspace/compute')
  assert.equal(options.headers['Idempotency-Key'], intent.key)
  assert.equal(options.headers['X-Relay-Profile'], ws.profile)
  assert.equal(options.headers.Authorization, undefined)
  assert.equal(options.credentials, 'omit')
  assert.deepEqual(JSON.parse(options.body), body)
  await jobsAPI(
    '',
    '',
    { ...intent, resource: 'members', body: { operator_enabled: false } },
    undefined,
    ws.profile,
  )
  assert.equal(calls[2].path, '/api/workspace/members')
  await assert.rejects(jobsAPI('', '', undefined, undefined, 'atlas-operator'), Unauthorized)
  await jobsAPI('', '')
  assert.equal(calls[4].options.headers['X-Relay-Profile'], undefined)
})

const worker = { ...node, id: 'worker-0', name: 'worker-0' }
const nativePool = { ...pool, id: 'linux', name: 'Virtax single server', nodes: [worker] }
const live = { ...ws, simulated: false, pools: [nativePool] }

test('native profile is isolated from the local simulator and unrelated pages', () => {
  assert.equal(matchesProfile('atlas-owner', live, true), true)
  assert.equal(matchesProfile('atlas-owner', live), false)
  assert.equal(matchesProfile('atlas-owner', ws, true), false)
  for (const [tenant, role] of [
    ['atlas', 'operator'],
    ['cedar', 'owner'],
  ]) {
    const profile = tenant + '-' + role
    assert.equal(matchesProfile(profile, { ...live, tenant, role, profile }, true), false)
  }
  assert.equal(route('#/compute', true, true).page, 'compute')
  assert.equal(route('#/approvals', true, true).page, 'fleet')
  assert.equal(route('#/evidence', true, true).page, 'fleet')
})

test('native consent is explicit and the job form only offers the fixed synthetic task', () => {
  const candidate = {
    ...nativePool,
    compatible: true,
    capabilities: ['Single worker'],
    checks: [{ label: 'Storage', ok: true, detail: 'Above reserve' }],
  }
  const checks = draw(Checks, { native: true, candidate })
  assert.match(checks, /Select worker-0/)
  assert.match(checks, /Allow native dispatch/)
  assert.match(checks, /Cloud charges may apply/)
  assert.doesNotMatch(checks, /checked=""|simulat|no host changes/i)
  assert.match(checks, /<button class="dark" disabled/)
  const form = draw(QueueForm, { native: true, role: 'owner', pools: [nativePool] })
  assert.match(form, /readOnly="" value="Duration parser"/i)
  assert.match(form, /value="linux"/)
  assert.match(form, /<button class="dark" disabled/)
  assert.doesNotMatch(form, /invoice|priority|recorded|local fixture|parking fee/i)
})

test('native Fleet shows live provenance and one task without emulator or archive links', () => {
  const html = draw(Overview, {
    queue: {
      ...live,
      workspace: live,
      jobs: [],
      capacity: { used: 0, slots: 1, active: 0, queued: 0 },
    },
    observations: {},
    view: { key: 'all', query: '' },
  })
  assert.match(html, /Duration parser/)
  assert.match(html, /Private Virtax/)
  assert.match(html, /Check heartbeat/)
  assert.doesNotMatch(html, /invoice|unavailable|parking fee|#\/evidence|#\/approvals|simulation/i)
})

test('the native inventory offers reconnect on stale telemetry without simulated failures or access changes', () => {
  const inventory = (status) =>
    draw(Compute, { ws: { ...live, pools: [{ ...nativePool, status }] } })
  assert.match(inventory('ready'), /Private Virtax/)
  assert.match(inventory('ready'), /Last heartbeat/)
  assert.doesNotMatch(inventory('ready'), /[Ss]imulat|Revoke|Workspace access|operator/)
  assert.match(inventory('stale'), /Missed heartbeat/)
  assert.match(inventory('stale'), />Reconnect</)
  assert.match(inventory('disconnected'), />Unlink</)
})

test('heartbeat is an explicit same-origin POST independent of reads and mutation retries', async (t) => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push({ path, options })
    return path === '/api/link/pulse'
      ? Response.json({ detail: 'Worker link offline' }, { status: 503 })
      : Response.json(live)
  })
  const signal = new AbortController().signal
  await jobsAPI('', '', undefined, signal, ws.profile, true)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].options.method, 'GET')
  await assert.rejects(pulse(signal), /Worker link offline/)
  const { path, options } = calls[1]
  assert.equal(path, '/api/link/pulse')
  assert.equal(options.method, 'POST')
  assert.equal(options.body, '{}')
  assert.equal(options.signal, signal)
  assert.equal(options.credentials, 'omit')
  assert.equal(options.mode, 'same-origin')
  assert.equal(options.redirect, 'error')
  assert.equal(options.referrerPolicy, 'same-origin')
  assert.deepEqual(options.headers, {
    'Content-Type': 'application/json',
    'X-Relay-Profile': 'atlas-owner',
  })
  const body = { pool_id: 'linux', action: 'link', generation: 0, nodes: ['worker-0'] }
  const intent = { resource: 'compute', key: 'fixed-key', body, path: '' }
  await jobsAPI('', '', intent, signal, ws.profile, true)
  assert.equal(calls[2].options.referrerPolicy, 'same-origin')
  assert.equal(calls[2].options.headers['Idempotency-Key'], intent.key)
})

const { nativeView } = await vite.ssrLoadModule('/src/nativeGrant.ts')
const binding = {
  pool_id: 'linux',
  pool_name: nativePool.name,
  node_id: worker.id,
  generation: 1,
  status: 'ready',
}
const id = 'run_' + '7'.repeat(32)
const bound = {
  workspace: live,
  jobs: [{ id, manifest: { title: 'Duration parser' }, placement: binding }],
}

test('the offline snapshot preserves history but cannot advertise a ready native worker', () => {
  const view = nativeView(bound, true, 1)
  const placement = view.jobs[0].placement
  const banner = draw(PlacementBanner, { placement, native: true })
  assert.match(banner, /data-state="offline"/)
  assert.match(banner, /Last dispatch <code>worker-0/)
  assert.match(banner, /Pool generation 1 at binding/)
  assert.match(banner, /Check connection/)
  for (const html of [
    banner,
    draw(PoolSummary, { ws: view.workspace }),
    draw(Compute, {
      ws: view.workspace,
      jobs: view.jobs,
      busy: true,
    }),
  ])
    assert.doesNotMatch(html, /data-state="ready"/)
  assert.equal(bound.jobs[0].placement.status, 'ready')
  assert.equal(live.pools[0].status, 'ready')
  const sample = { ...bound, workspace: ws }
  assert.equal(nativeView(sample, true, 1), sample)
})

test('only a newer current grant on the original pool can make a cached ready binding green', () => {
  const state = (patch, offline = false) => {
    const workspace = { ...live, pools: [{ ...nativePool, ...patch }] }
    return nativeView({ ...bound, workspace }, offline, 1).jobs[0].placement
  }
  assert.equal(state({}).status, 'interrupted')
  assert.equal(state({ generation: 0 }).status, 'interrupted')
  assert.equal(state({ generation: 2 }, true).status, 'offline')
  assert.equal(state({ generation: 2, nodes: [{ id: 'worker-1' }] }).status, 'interrupted')
  assert.equal(state({ generation: undefined }).status, 'interrupted')
  assert.equal(state({ id: 'cluster', generation: 2 }).status, 'offline')
  for (const status of ['stale', 'disconnected', 'unlinked']) {
    assert.equal(state({ status, generation: 2 }).status, status)
  }
  const fresh = state({ generation: 2 })
  assert.equal(fresh.status, 'ready')
  assert.equal(fresh.generation, 1) // Last dispatch may predate the renewal.
  const staleDetail = { ...bound, jobs: [{ placement: { ...binding, status: 'stale' } }] }
  assert.equal(nativeView(staleDetail, false, 0).jobs[0].placement.status, 'stale')
})

test('the worker lock can delay a pulse without renewing the grant or masking identity errors', async (t) => {
  let detail = 'Browser heartbeat expired while waiting'
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status: 409 }))
  const signal = new AbortController().signal
  assert.equal(await pulse(signal), 'busy')
  assert.equal(nativeView(bound, false, 0, true).jobs[0].placement.status, 'checking')
  assert.equal(nativeView(bound, true, 1, true).jobs[0].placement.status, 'offline')
  detail = 'Worker changed'
  await assert.rejects(pulse(signal), /Worker link offline/)
})
