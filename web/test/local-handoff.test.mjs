import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { JobView } = await vite.ssrLoadModule('/src/JobDetail.tsx')
const { handoffBinding, readApproval } = await vite.ssrLoadModule('/src/LocalHandoff.tsx')
const { selected: run } = JSON.parse(
  readFileSync(new URL('../../results/byoc-web/web.json', import.meta.url), 'utf8'),
)
const job = {
  id: run.id,
  created_at: run.created_at,
  deadline_at: run.deadline_at,
  status: 'review',
  stage: 'Review artifacts',
  actions: [],
  unresolved: false,
  manifest: { task: 'duration', title: 'Duration parser', artifact: 'duration.py', model: 'fixture' },
  placement: { pool_id: 'linux', node_id: 'worker-0', status: 'ready', generation: 3 },
}
// The detail endpoint adds the single-server flag to the snapshot.
const data = { run: { ...run, single_server: true }, job, events: [] }
const approval = {
  actor: 'atlas-owner',
  approved_at: '2026-12-30T23:30:00+00:00',
  id: 'handoff_' + 'a'.repeat(32),
}
const binding = handoffBinding(data, 3)

test('the private owner review accompanies the original file only under the single gateway', (t) => {
  globalThis.document = { documentElement: { dataset: { links: 'single' } } }
  globalThis.location = { pathname: '/connect/single/' }
  t.after(() => {
    delete globalThis.document
    delete globalThis.location
  })
  const draw = (native, handoffGeneration) =>
    renderToStaticMarkup(createElement(JobView, { data, native, handoffGeneration }))
  const html = draw(true, 3)
  assert.match(html, /Download duration.py.*Local handoff.*No CI or external publication/)
  assert.ok(html.includes(run.selected.sha256))
  assert.match(html, /candidate-b · Gen 1.*Policy v2 · Pool grant 3/)
  assert.doesNotMatch(html, /Handoff approved|Download review ZIP|Approve local handoff/)
  assert.doesNotMatch(draw(false, 3), /Local handoff/)
  assert.doesNotMatch(draw(true, 0), /Local handoff/)
  globalThis.location.pathname = '/'
  assert.doesNotMatch(draw(true, 3), /Local handoff/)
  globalThis.location.pathname = '/connect/single/'
  globalThis.document.documentElement.dataset.links = 'pair,priority'
  assert.doesNotMatch(draw(true, 3), /Local handoff/)
})

test('a selection is bound to the current authorized pool and exact verified native branch', () => {
  assert.deepEqual(binding, {
    run_id: run.id,
    branch_id: run.selected.branch_id,
    generation: run.selected.generation,
    artifact_sha256: run.selected.sha256,
    policy_version: run.policy.version,
    pool_generation: 3,
  })
  for (const mutate of [
    (d) => (d.job.status = 'running'),
    (d) => (d.job.unresolved = true),
    (d) => (d.job.manifest.artifact = 'other.py'),
    (d) => (d.job.manifest.model = 'recorded'),
    (d) => (d.job.placement.status = 'interrupted'),
    (d) => (d.job.placement.status = 'stale'),
    (d) => (d.job.placement.node_id = 'worker-1'),
    (d) => (d.job.placement.generation = 2),
    (d) => (d.run.single_server = false),
    (d) => (d.run.provider = 'emulator'),
    (d) => (d.run.policy.allowed = false),
    (d) => (d.run.selected = null),
    (d) => (d.run.selected.sha256 = 'a'.repeat(64)),
    (d) => d.run.selected.generation++,
    (d) => (d.run.branches[2].state.passed = 6),
    (d) => (d.run.branches[2].phase = 'uncertain'),
    (d) => (d.run.branches[2].worker_id = 'worker-1'),
  ]) {
    const copy = structuredClone(data)
    mutate(copy)
    assert.equal(handoffBinding(copy, 3), undefined)
  }
  assert.equal(handoffBinding(data, 0), undefined)
})

test('an approval cannot cross a run, revision, policy, branch generation, grant or identity', () => {
  assert.equal(readApproval(binding, { binding, approval }), approval)
  assert.equal(readApproval(binding, { binding, approval: null }), null)
  for (const key of Object.keys(binding))
    assert.throws(() => readApproval(binding, { binding: { ...binding, [key]: 'old' }, approval }))
  for (const value of [
    undefined,
    { ...approval, actor: 'atlas-operator' },
    { ...approval, id: 'unknown' },
    { ...approval, approved_at: 'unknown' },
  ])
    assert.throws(() => readApproval(binding, { binding, approval: value }))
})

// Intercept every request, including the private worker pulse. The selected
// snapshot above exercises the real Fleet entry without opening any listener.
const skip = process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome'
test('a lost approval reply offers a read only, then exports against the confirmed ID', { skip }, async (t) => {
  const { chromium } = await import('playwright')
  const { build } = await import('vite')
  const { output } = await build({ build: { write: false }, logLevel: 'error' })
  const browser = await chromium.launch({ channel: 'chrome' })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
  page.setDefaultTimeout(6000)
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  const origin = 'http://127.0.0.1:8744'
  const base = '/connect/single/'
  const endpoint = base + 'api/jobs/' + run.id
  const pool = { id: 'linux', generation: 3, status: 'ready', nodes: [{ id: 'worker-0' }] }
  const workspace = {
    profile: 'atlas-owner', role: 'owner', tenant: 'atlas', simulated: false, pools: [pool],
  }
  const queue = { workspace, tenant: 'atlas', role: 'owner', jobs: [job] }
  const calls = []
  let record = null
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    const path = url.pathname
    if (path === base) {
      const html = output.find((o) => o.fileName === 'index.html').source
      const attrs = 'data-cloud="true" data-native-pool="true" data-fleet="true" data-links="single"'
      return route.fulfill({ contentType: 'text/html', body: html.replace('<html ', '<html ' + attrs + ' ') })
    }
    const asset = output.find((o) => path === '/' + o.fileName)
    if (asset) {
      const type = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : 'font/woff2'
      return route.fulfill({ contentType: type, body: asset.code ?? Buffer.from(asset.source) })
    }
    if (path === base + 'api/link/pulse') return route.fulfill({ status: 204 })
    if (path === base + 'api/jobs') return route.fulfill({ json: queue })
    if (path === endpoint) return route.fulfill({ json: data })
    if (!path.startsWith(endpoint + '/handoff')) return route.abort()
    calls.push(request)
    if (path === endpoint + '/handoff/export')
      return route.fulfill({ contentType: 'application/zip', body: 'synthetic payload' })
    if (request.method() === 'POST') {
      record = approval
      return route.fulfill({ status: 503 })
    }
    return route.fulfill({ json: { binding, approval: record } })
  })
  const button = (name) => page.getByRole('button', { name, exact: true })
  await page.goto(origin + base + '#/fleet/' + run.id)
  await button('Outputs').click()
  const approve = button('Approve local handoff')
  await approve.waitFor()
  const box = await approve.boundingBox()
  assert(box.y > 0 && box.y + box.height <= 960)
  assert(await button('Download duration.py').isVisible())
  await approve.click()
  await button('Check handoff status').waitFor()
  assert.equal(await button('Download review ZIP').count(), 0)
  assert.equal(await approve.count(), 0)
  assert.deepEqual(calls.map((r) => r.method()), ['GET', 'POST'])
  assert.deepEqual(calls[1].postDataJSON(), binding)
  assert.match(calls[1].headers()['idempotency-key'], /^relay\.ui1:atlas:owner:[a-f0-9-]{36}$/)
  await button('Check handoff status').click()
  await page.getByRole('heading', { name: 'Handoff approved' }).waitFor()
  await page.setViewportSize({ width: 390, height: 844 })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    button('Download review ZIP').click(),
  ])
  assert.equal(download.suggestedFilename(), 'relay-handoff.zip')
  assert.equal(await download.failure(), null)
  assert.equal(calls.at(-1).headers()['x-relay-approval'], approval.id)
  assert.deepEqual(calls.map((r) => r.method()), ['GET', 'POST', 'GET', 'GET'])
  assert(calls.every((r) => r.headers()['x-relay-profile'] === 'atlas-owner'))
  assert.deepEqual(errors, [])
  await page.close()
})
