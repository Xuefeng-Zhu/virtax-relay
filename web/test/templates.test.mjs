// Optional local browser checks for races and bad responses that are difficult
// to inject via the normal user flow. All HTTP is intercepted in Playwright.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import { build } from 'vite'

const skip = process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome'
const id = 'tr_' + 'a'.repeat(32)
const inventory = {
  name: 'stock-check',
  version: 1,
  digest: 'd'.repeat(64),
  status: 'active',
  checks: [
    { kind: 'max_shortage', limit: 2 },
    { kind: 'max_mismatches', limit: 1 },
  ],
}
const pool = {
  id: 'cluster',
  name: 'Atlas',
  status: 'ready',
  generation: 4,
  nodes: [{ id: 'atlas-1' }],
}
const ws = {
  profile: 'atlas-owner',
  role: 'owner',
  tenant: 'atlas',
  operator_enabled: true,
  simulated: true,
  pools: [pool],
}
const data = { role: 'owner', tenant: 'atlas', versions: [inventory], runs: [] }
const rows = [
  { sku: 'PAPER', ordered: 20, received: 18 },
  { sku: 'PENS', ordered: 12, received: 12 },
]
const report = {
  passed: true,
  checks: inventory.checks.map((c) => ({ ...c, actual: c.limit, passed: true })),
  rows: rows.map((row) => ({ ...row, shortage: row.ordered - row.received, surplus: 0 })),
}
const run = {
  ...inventory,
  id,
  role: 'owner',
  tenant: 'atlas',
  status: 'completed',
  generation: 1,
  rows,
  completed: 2,
  input_hash: 'e'.repeat(64),
  artifact_hash: createHash('sha256').update(JSON.stringify(report)).digest('hex'),
  checkpoint: { completed: 1, digest: 'c'.repeat(64) },
  pool_id: 'cluster',
  pool_generation: 4,
  node_id: 'atlas-1',
  events: [],
  report,
  created_at: new Date().toISOString(),
  deadline_at: new Date(Date.now() + 900000).toISOString(),
}

test(
  'local template UI gates stale grants, unknown outcomes and unverified downloads',
  { skip },
  async (t) => {
    const { chromium } = await import('playwright')
    const entry = process.cwd() + '/test/template-entry.js'
    const [{ output }] = await build({
      configFile: false,
      logLevel: 'error',
      define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry, name: 'TemplateTest', formats: ['iife'] } },
      plugins: [
        {
          name: 'template-test',
          resolveId: (id) => (id === entry ? entry : null),
          load(id) {
            if (id === entry)
              return `
        import {createElement} from 'react'
        import {flushSync} from 'react-dom'
        import {createRoot} from 'react-dom/client'
        import '/src/style.css'
        import '/src/fleet.css'
        import '/src/overview.css'
        import '/src/cloud.css'
        import Templates from '/src/Templates.tsx'
        const root = createRoot(document.querySelector('main'))
        window.show=props=>flushSync(()=>root.render(createElement(Templates, {token:'',offline:false,lock:()=>window.locked=true,...props})))
      `
          },
        },
      ],
    })
    const browser = await chromium.launch({ channel: 'chrome' })
    t.after(() => browser.close())
    const page = await browser.newPage({ viewport: { width: 320, height: 740 } })
    page.setDefaultTimeout(5000)
    const errors = [],
      writes = []
    page.on('pageerror', (e) => errors.push(e.message))
    let version = data,
      result = run,
      corrupt = true,
      unauthorized = false,
      reads = 0
    const origin = 'http://127.0.0.1:18425'
    await page.route('**/*', (route) => {
      const req = route.request()
      if (req.url() === origin + '/')
        return route.fulfill({
          contentType: 'text/html',
          body: '<div class="fleet clApp"><main class="flWrap"></main></div>',
        })
      const url = origin + '/api/templates'
      if (!req.url().startsWith(url)) {
        errors.push('unexpected path')
        return route.abort()
      }
      const headers = req.headers()
      if (headers.authorization || !headers['x-relay-profile']) errors.push('unexpected auth')
      if (req.method() === 'POST') {
        writes.push({
          path: req.url().slice(url.length),
          key: headers['idempotency-key'],
          body: req.postDataJSON(),
        })
        return route.abort()
      }
      reads++
      if (unauthorized) return route.fulfill({ status: 401, json: {} })
      if (req.url() === url) return route.fulfill({ json: version })
      if (req.url() === url + '/runs/' + id) return route.fulfill({ json: result })
      if (req.url() === url + '/runs/' + id + '/artifact')
        return route.fulfill({ json: corrupt ? {} : report })
      errors.push('unknown API')
      return route.abort()
    })
    await page.goto(origin)
    await page.addStyleTag({
      content: output.find((file) => file.fileName.endsWith('.css')).source,
    })
    await page.addScriptTag({ content: output.find((file) => file.type === 'chunk').code })
    const show = (workspace, props = {}) =>
      page.evaluate((props) => window.show(props), { ws: workspace, ...props })
    const button = (name) => page.getByRole('button', { name, exact: true })
    const fits = () =>
      page.evaluate(() =>
        [
          document.documentElement,
          ...document.querySelectorAll('[role=dialog],.tm .box,.tm form'),
        ].every((el) => el.scrollWidth <= el.clientWidth + 1),
      )
    await show({ ...ws, simulated: false })
    await page.getByText('Open Templates from', { exact: false }).waitFor()
    await show(ws, { runId: '../jobs' })
    assert.equal(reads, 0)
    await show(ws)
    await button('New template').click()
    await page.getByLabel('Template name').fill('Name!')
    assert(await button('Save draft').isDisabled())
    await page.getByLabel('Template name').fill('store-inspection')
    await page.getByLabel('Mismatched items limit').fill('9')
    assert(await button('Save draft').isDisabled())
    await page.getByLabel('Mismatched items limit').fill('3')
    assert(await button('Save draft').isEnabled())
    assert(await fits())
    await page.keyboard.press('Escape')
    await button('Run template').click()
    const start = button('Start run')
    assert(await start.isEnabled())
    assert(await fits())
    await show({ ...ws, pools: [{ ...pool, generation: 5 }] })
    assert(await start.isDisabled())
    await page.getByLabel('Compute pool').selectOption('cluster')
    await page.getByLabel('Received 1').fill('10001')
    assert(await start.isDisabled())
    await page.getByLabel('Received 1').fill('19')
    await button('Add item').click()
    assert(await fits())
    await button('Remove FOLDERS').click()
    await start.click()
    await page.getByText('Outcome unknown.', { exact: false }).waitFor()
    assert(await button('Run template').isDisabled())
    assert.equal(writes.length, 1)
    assert.match(writes[0].key, /^relay\.ui1:atlas:owner:[a-f0-9-]{36}$/)
    assert.deepEqual(writes[0].body, {
      name: 'stock-check',
      version: 1,
      digest: inventory.digest,
      pool_id: 'cluster',
      pool_generation: 5,
      rows: [{ ...rows[0], received: 19 }, rows[1]],
    })
    await show(ws, { runId: id })
    const download = button('Download report')
    await download.click()
    await page.getByText(/SHA-256 mismatch/).waitFor()
    assert(await fits())
    assert(
      await page
        .getByRole('columnheader', { name: 'Received' })
        .evaluate((el) => el.scrollWidth <= el.clientWidth),
    )
    corrupt = false
    const [file] = await Promise.all([page.waitForEvent('download'), download.click()])
    assert.equal(file.suggestedFilename(), 'inventory-report.json')
    await button('Restore checkpoint').click()
    await show({ ...ws, pools: [{ ...pool, generation: 6 }] }, { runId: id })
    await page.getByText(/Run or grant changed/).waitFor()
    assert.equal(await button('Confirm restore').count(), 0)
    assert.equal(writes.length, 1)
    version = { ...data, role: 'viewer' }
    const viewer = { ...ws, profile: 'atlas-viewer', role: 'viewer' }
    await show(viewer)
    await page.getByText('stock-check').waitFor()
    assert.equal(await button('New template').count(), 0)
    assert.equal(await button('Run template').count(), 0)
    result = { ...run, tenant: 'cedar', role: 'viewer' }
    await show(viewer, { runId: id })
    await page.getByText(/Workspace changed/).waitFor()
    assert.equal(await page.getByText('stock-check').count(), 0)
    unauthorized = true
    await show(ws)
    await page.waitForFunction(() => window.locked)
    assert.deepEqual(errors, [])
  },
)
