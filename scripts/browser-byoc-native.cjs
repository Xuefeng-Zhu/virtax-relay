// Real clicks through the dedicated loopback bridge. A separate operator controls
// the SSH process using the request/done files below. No cloud or SSH access here.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const origin = 'http://127.0.0.1:8759'
const out = path.resolve(process.argv[2])
const file = (name) => path.join(out, name)
const previous = fs.existsSync(file('browser.json'))
const record = previous
  ? JSON.parse(fs.readFileSync(file('browser.json')))
  : { trail: [], checks: [], errors: [] }
const save = () => fs.writeFileSync(file('browser.json'), JSON.stringify(record, null, 2) + '\n')
const has = (kind) => record.trail.some((e) => e.kind === kind)
const event = (kind, fields = {}) => {
  assert(!has(kind))
  record.trail.push({ kind, ns: Number(process.hrtime.bigint()), ...fields })
  save()
  console.log(kind)
}
const check = (message, ok) => {
  assert(ok, message)
  record.checks.push(message)
}
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
async function until(fn, seconds = 25) {
  const end = performance.now() + 1000 * seconds
  do {
    const data = await fn()
    if (data) return data
    await delay(250)
  } while (performance.now() < end)
  throw new Error('Timeout: ' + fn.toString().slice(0, 150))
}
async function trial(page) {
  page.setDefaultTimeout(16000)
  page.on('pageerror', (e) => record.errors.push(e.message))
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url())
    if (url.origin === origin) return route.continue()
    record.errors.push('Unexpected external request')
    return route.abort()
  })
  const btn = (name, scope = page) => scope.getByRole('button', { name, exact: true })
  const press = (name, scope) => btn(name, scope).click()
  const nav = (name) => page.getByRole('link', { name, exact: true }).click()
  const box = (name) => page.getByLabel(name, { exact: true }).check()
  const dialog = page.getByRole('dialog')
  const capture = async (name) => {
    await page.evaluate(() => document.fonts.ready)
    await delay(180)
    check(
      name + ' fits viewport',
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    )
    await page.screenshot({ path: file(name + '.png'), animations: 'disabled' })
  }
  const request = (suffix = '') =>
    page.request.get(origin + '/api/jobs' + suffix, {
      headers: { 'X-Relay-Profile': 'atlas-owner' },
      maxRedirects: 0,
      timeout: 10000,
    })
  async function get(suffix = '') {
    const r = await request(suffix)
    assert.equal(r.status(), 200)
    return r.json()
  }
  const list = await get()
  check(
    'Dedicated owner workspace',
    list.workspace.simulated === false &&
      list.workspace.profile === 'atlas-owner' &&
      list.jobs.length <= 1,
  )
  const pool = async () => (await get()).workspace.pools[0]
  await page.goto(origin)
  if (!list.workspace.pools.length) {
    await btn('Add compute').waitFor()
    check('Admission waits for consent', await btn('New job').isDisabled())
    await press('Add compute')
    await press('Inspect Virtax single server')
    await box('Select worker-0')
    check('Selection alone cannot grant dispatch', await btn('Link compute').isDisabled())
    await box('Allow native dispatch')
    await capture('01-consent')
    await press('Link compute')
    await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
    const p = await pool()
    check(
      'Explicit worker enrolled',
      p.generation === 1 && p.nodes.length === 1 && p.nodes[0].id === 'worker-0',
    )
    await capture('02-enrolled')
  }
  if (!list.jobs.length) {
    await press('New job')
    check('Explicit job confirmation required', await btn('Queue job', dialog).isDisabled())
    assert.equal(await dialog.getByLabel('Compute pool').inputValue(), 'linux')
    await box('Confirm native job')
    await capture('03-submit')
    await press('Queue job', dialog)
  }
  const job = await until(async () => (await get()).jobs[0])
  if (record.run_id) assert.equal(job.id, record.run_id)
  record.run_id = job.id
  const read = () => get('/' + job.id)
  if (!has('running')) {
    const current = await until(async () => {
      const d = await read()
      return d.run.branches.length && d
    }, 75)
    check(
      'One native guest on selected worker',
      current.run.provider === 'virtax' &&
        current.job.placement.node_id === 'worker-0' &&
        current.run.branches.length === 1 &&
        !current.run.checkpoints.length,
    )
    const first = current.run.branches[0]
    record.first = {
      machine_id: first.machine_id,
      marker: first.state.marker,
      sha256: first.state.sha256,
    }
    await page.waitForURL('**/#/fleet/' + job.id)
    await page
      .getByText(/Private Virtax placement/)
      .first()
      .waitFor()
    // See both the guest and a successful pulse before cutting transport.
    await Promise.all([
      page.waitForResponse((r) => r.url() === origin + '/api/link/pulse' && r.status() === 200, {
        timeout: 7500,
      }),
      page.getByText('3/8', { exact: true }).first().waitFor({ timeout: 7500 }),
    ])
    await capture('04-running')
    event('running', record.first)
  }
  if (!has('offline')) {
    fs.writeFileSync(file('cut.request'), '')
    await until(() => fs.existsSync(file('cut.done')))
    const failed = await request()
    check(
      'Bridge reports lost tunnel',
      failed.status() === 503 && (await failed.json()).detail === 'Worker link offline',
    )
    await page
      .getByText(/Worker link offline/)
      .first()
      .waitFor()
    event('offline', { status: failed.status() })
    await capture('05-offline')
    await page.setViewportSize({ width: 390, height: 844 })
    await capture('05-offline-mobile')
    await page.setViewportSize({ width: 1440, height: 940 })
    await delay(50000)
    check('Still unavailable after lease expiry', (await request()).status() === 503)
    fs.writeFileSync(file('restore.request'), '')
    await until(() => fs.existsSync(file('restore.done')))
  }
  if (!has('restored')) {
    const d = await read()
    const p = await pool()
    check('Transport alone cannot restore authority', p.status === 'stale' && p.generation === 1)
    const b = d.run.branches[0]
    check(
      'Same run, no further dispatch',
      d.run.id === job.id &&
        d.events.filter((e) => e.kind === 'dispatch').length === 1 &&
        !d.run.checkpoints.length &&
        b.machine_id === record.first.machine_id &&
        b.state.marker === record.first.marker &&
        b.state.sha256 === record.first.sha256,
    )
    event('restored', { status: p.status })
  }
  if (!has('reconnected')) {
    await nav('Compute')
    if ((await pool()).status === 'stale') {
      await page.locator('.clHealth[data-state=stale]').first().waitFor()
      await btn('Reconnect').waitFor()
      await until(async () => await btn('Reconnect').isEnabled())
      await capture('06-stale')
      await press('Reconnect')
    }
    const p = await until(async () => {
      const p = await pool()
      return p.status === 'ready' && p
    })
    check('New grant for same worker', p.generation === 2 && p.nodes[0].id === 'worker-0')
    event('reconnected', { generation: p.generation })
    await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
    await capture('07-reconnected')
  }
  if (job.status !== 'cancelled' && job.status !== 'cleaning') {
    await nav('Fleet')
    await press('Open Duration parser')
    await page.waitForURL('**/#/fleet/' + job.id)
    if (!has('selected')) {
      const d = await until(async () => {
        const d = await read()
        return d.job.status === 'review' && d
      }, 150)
      const b = d.run.branches.find((b) => b.name === 'candidate-b')
      check(
        'Same job tested two forks',
        d.run.id === job.id &&
          d.run.branches.length === 3 &&
          d.run.checkpoints.length === 3 &&
          b.state.total === 8 &&
          b.state.passed === 8,
      )
      if (!d.run.selected) {
        await btn('Select result').waitFor()
        await press('Inspect candidate-b')
        await capture('08-comparison')
        await press('Select result')
      }
      const download = btn('Download duration.py')
      await download.waitFor()
      const selected = await until(async () => {
        const item = await read()
        return item.job.status === 'review' && item.run.selected
      })
      const [artifact] = await Promise.all([page.waitForEvent('download'), download.click()])
      const digest = createHash('sha256')
        .update(fs.readFileSync(await artifact.path()))
        .digest('hex')
      check(
        'Downloaded bytes match verified selection',
        digest === selected.sha256 && digest === b.state.sha256 && selected.branch_id === b.id,
      )
      record.artifact_sha256 = digest
      await capture('09-download')
      event('selected', { sha256: digest })
    }
    await press('Cancel job')
    await press('Cancel job', dialog)
  }
  await until(async () => (await read()).job.status === 'cancelled', 120)
  await nav('Compute')
  if ((await pool()).status === 'ready') await press('Disconnect')
  if ((await pool()).status !== 'unlinked') await press('Unlink')
  await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
  check(
    'Grant removed, same job retained',
    (await pool()).status === 'unlinked' && (await read()).job.status === 'cancelled',
  )
  await capture('10-unlinked')
  assert.deepEqual(record.errors, [])
  event('unlinked')
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({
    viewport: { width: 1440, height: 940 },
    acceptDownloads: true,
  })
  try {
    await trial(page)
  } catch (error) {
    save()
    await page.screenshot({ path: file('failure.png') })
    fs.writeFileSync(file('failure.txt'), await page.locator('body').innerText())
    throw error
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
