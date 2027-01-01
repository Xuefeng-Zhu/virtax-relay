// Use an isolated browser against ./demo --ci --port 8743. Creates synthetic runs.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const { once } = require('node:events')
const { createHash } = require('node:crypto')
const assert = require('node:assert/strict')
const origin = 'http://127.0.0.1:8743'

// A second writer talks directly to ./demo --ci's private Unix socket.
async function advanceHead(id, base) {
  assert.match(id, /^run_[0-9a-f]{32}$/)
  assert.match(base, /^[0-9a-f]{64}$/)
  const folder = path.resolve(__dirname, '../.local/ci/receiver')
  const socketPath = path.join(folder, 'ci.sock')
  const dir = fs.lstatSync(folder)
  const socket = fs.lstatSync(socketPath)
  assert(dir.isDirectory() && dir.uid === process.geteuid() && (dir.mode & 0o777) === 0o700)
  assert(socket.isSocket() && socket.uid === process.geteuid() && !(socket.mode & 0o077))
  const artifact = 'f'.repeat(64)
  const body = JSON.stringify({ base_revision: base, artifact_sha256: artifact })
  const req = http.request({
    socketPath,
    path: '/head/' + id,
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) },
  })
  req.setTimeout(3000, () => req.destroy(new Error('Local CI writer timed out')))
  req.end(body)
  const [res] = await once(req, 'response')
  let data = ''
  for await (const chunk of res) data += chunk
  assert.equal(res.statusCode, 201)
  const revision = createHash('sha256')
    .update(base + artifact)
    .digest('hex')
  assert.deepEqual(JSON.parse(data), { revision })
  return revision
}

async function check() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1080 } })
  const errors = []
  const checks = []
  const button = (name, scope = page) => scope.getByRole('button', { name, exact: true })
  const click = async (name) => button(name).click()
  const dialog = page.getByRole('dialog')
  const confirm = async (name) => button(name, dialog).click()
  const wait = async (text, label) => {
    await page.getByText(text).first().waitFor()
    checks.push(label)
  }
  const layout = async (width, height, name) => {
    await page.setViewportSize({ width, height })
    await page.evaluate(() => document.fonts.ready)
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    if (name === 'recovered') {
      const last = button('Simulated recovery from CP 01 on main')
      await last.waitFor()
      // A viewport change precedes ResizeObserver and the React commit.
      // Wait for the new drawing width, then check the actual node bounds.
      await page.waitForFunction(
        () => {
          const track = document.querySelector('.tracks')
          return (
            track &&
            Math.abs(
              track.firstElementChild.getBoundingClientRect().width -
                track.getBoundingClientRect().width,
            ) < 1
          )
        },
        undefined,
        { timeout: 3000 },
      )
      assert(
        await last.evaluate((button) => {
          const box = button.getBoundingClientRect()
          const track = button.closest('.tracks').getBoundingClientRect()
          return box.left >= track.left && box.right <= track.right
        }),
      )
    }
    checks.push(name + ' fits ' + width + 'px')
    if (process.env.RELAY_CAPTURE_DIR) {
      await page.screenshot({
        path: process.env.RELAY_CAPTURE_DIR + '/' + name + '-' + width + '.png',
        fullPage: true,
      })
    }
  }
  let started
  const start = async () => {
    started = undefined
    await click('New run')
    const created = page.waitForResponse(
      (res) => res.url() === origin + '/api/runs' && res.request().method() === 'POST',
    )
    await confirm('Start run')
    const response = await created
    assert.equal(response.status(), 202)
    const { run_id } = started
    assert.match(run_id, /^run_[0-9a-f]{32}$/)
    await page.waitForURL(origin + '/#' + run_id)
    await button('0 checkpoints').waitFor()
    await button('main 3/8').waitFor()
    return run_id
  }
  const snapshot = async (id) => {
    assert.equal(page.url(), origin + '/#' + id)
    const res = await page.request.get(origin + '/api/runs/' + id, { maxRedirects: 0 })
    assert.equal(res.status(), 200)
    const run = await res.json()
    assert.equal(run.id, id)
    assert.equal(run.provider, 'emulator')
    assert.equal(run.ci.synthetic, true)
    return run
  }
  const inject = async () => {
    await click('Test recovery')
    await click('Stop simulated worker')
  }
  try {
    page.setDefaultTimeout(9000)
    page.on('pageerror', (error) => errors.push(error.message))
    await page.route('**/*', async (route) => {
      const request = route.request()
      if (new URL(request.url()).origin !== origin) return route.abort()
      if (request.url() === origin + '/api/runs' && request.method() === 'POST') {
        // The app navigates as soon as it sees the start acknowledgement.
        // Read the real response before forwarding it to the page.
        const response = await route.fetch({ maxRedirects: 0 })
        started = await response.json()
        return route.fulfill({ response })
      }
      return route.continue()
    })
    await page.goto(origin + '/')
    await wait('Local emulator', 'Local emulator only')
    await wait('Synthetic CI', 'Private HTTP receiver enabled')
    const id = await start()
    await click('Checkpoint')
    await confirm('Capture checkpoint')
    await button('1 checkpoint').waitFor()
    await click('Apply patch')
    await dialog.getByLabel('Parser strategy').selectOption('robust')
    await confirm('Apply patch')
    await button('main 8/8').waitFor()
    await click('Select result')
    await confirm('Select result')
    await click('Approve exact revision')
    await button('Publish to test CI').waitFor()
    const before = await snapshot(id)
    const approval = before.operations.find((op) => op.kind === 'approve')
    assert.equal(approval.status, 'succeeded')
    assert.equal(approval.params.base_revision, before.ci.base_revision)
    const next = await advanceHead(id, before.ci.base_revision)
    await wait(/CI base changed since approval/, 'Independent CI writer invalidated approval')
    assert.equal(await button('Publish to test CI').count(), 0)
    assert.equal((await snapshot(id)).ci.base_revision, next)
    await click('Approve new revision')
    await page.getByLabel('CI response').selectOption('lost_ack')
    await click('Publish to test CI')
    await wait(/Receipt recovered by lookup/, 'HTTP receipt reconciled')
    const after = await snapshot(id)
    const approvals = after.operations.filter((op) => op.kind === 'approve')
    const publications = after.operations.filter((op) => op.kind === 'publish')
    assert.equal(approvals.length, 2)
    assert.equal(approvals[1].params.base_revision, next)
    assert.equal(publications.length, 1)
    const [published] = publications
    assert.equal(published.params.approval_id, approvals[1].id)
    assert.equal(published.params.base_revision, next)
    assert.equal(published.result.lookup, true)
    assert.equal(published.result.revision, after.ci.base_revision)
    assert.deepEqual(
      after.receipts.map((r) => r.operation_id),
      [published.id],
    )
    checks.push('Only the freshly approved HEAD published, with one lookup receipt')
    await inject()
    await wait(/Recovered CP 01/, 'Last verified Point restored')
    await wait(/Replay gap · 1 edit/, 'One later edit lost')
    await wait(/local-01 → .*Gen 2/, 'New placement and generation')
    await page.reload()
    await button('main 3/8').waitFor()
    await wait(/Receipt recovered by lookup/, 'Receipt retained after loss and reload')
    for (const [w, h] of [
      [1440, 1080],
      [390, 844],
      [320, 700],
    ])
      await layout(w, h, 'recovered')
    await start()
    await inject()
    await page.getByRole('button', { name: /View recovery/ }).waitFor()
    await page
      .locator('.proofReport b')
      .filter({ hasText: /no |unavailable|not found|blocked|without/i })
      .waitFor()
    assert.equal(await button('Test recovery').count(), 0)
    checks.push('No valid Point keeps the branch fenced')
    await wait(/Blocked · manual review/, 'Recovery explicitly blocked')
    await button('Dismiss').waitFor()
    const popup = page.locator('.toast[data-removed="false"]')
    await popup.waitFor()
    await page.waitForFunction(() => {
      const el = document.querySelector('.toast[data-removed="false"]')
      if (!el) return false
      const r = el.getBoundingClientRect()
      return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight
    })
    checks.push('Replacement notification is actionable at 320px')
    await click('Dismiss')
    await page.locator('.toast').waitFor({ state: 'hidden' })
    await layout(390, 844, 'blocked')
    const hold = await start()
    await click('Apply patch')
    await dialog.getByLabel('Parser strategy').selectOption('robust')
    await confirm('Apply patch')
    await button('main 8/8').waitFor()
    await click('Select result')
    await confirm('Select result')
    await click('Approve exact revision')
    await page.getByLabel('CI response').selectOption('unknown')
    await click('Publish to test CI')
    await wait(/Unknown outcome · Budget held/, 'Unknown outcome stays held')
    const held = await snapshot(hold)
    const original = held.operations.find((op) => op.kind === 'publish')
    assert.equal(original.status, 'review')
    assert.deepEqual(held.budget, { limit: 2, spent: 0, held: 1 })
    await click('Dismiss')
    await click('Look up receipt')
    await page
      .locator('.toast[data-removed="false"]')
      .filter({ hasText: /CI outcome unknown/ })
      .waitFor()
    await page.waitForTimeout(3900) // A review warning outlives the regular success timeout.
    assert(await button('Dismiss').isVisible())
    assert(await page.locator('.toast[data-type="error"]').isVisible())
    await layout(390, 844, 'held')
    checks.push('Receiver without lookup leaves review open with a persistent warning')
    const checked = await snapshot(hold)
    const lookup = checked.operations.find((op) => op.kind === 'reconcile_ci')
    assert.equal(lookup.status, 'review')
    assert.equal(lookup.params.publication_id, original.id)
    assert.equal(checked.operations.filter((op) => op.kind === 'publish').length, 1)
    assert.deepEqual(checked.budget, held.budget)
    assert.deepEqual(checked.receipts, [])
    assert.equal(await button('Publish to test CI').count(), 0)
    checks.push('Operator lookup targets the original publication without a new send or refund')
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify(
        { provider: 'emulator', time: new Date().toISOString(), checks, errors },
        null,
        2,
      ),
    )
  } catch (e) {
    console.error((await page.locator('body').innerText()).slice(0, 1200))
    throw e
  } finally {
    await browser.close()
  }
}
check().catch((e) => {
  console.error(e.message)
  process.exitCode = 1
})
