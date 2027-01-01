// A fresh, local ./demo --fleet --port 8767 with Chrome installed. All writes use the UI.
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('../web/node_modules/playwright')

const port = process.env.RELAY_TEST_PORT || '8767'
const base = 'http://127.0.0.1:' + port
const shots = process.env.RELAY_CAPTURE_DIR
const report = { source: 'local emulator', checks: [], errors: [] }
const check = (label) => report.checks.push(label)

function verify(job, total) {
  const { run, events } = job
  const s = job.job.intermission
  assert.equal(job.job.status, 'completed')
  assert.equal(s.phase, 'released')
  assert.equal(s.completed, total)
  assert.equal(s.total, total)
  assert.equal(run.branches.length, 1)
  assert.equal(run.branches[0].state.passed, 8)
  assert.equal(run.checkpoints.length, 0)
  assert.equal(run.receipts.length, 0)
  assert.equal(run.reservations.length, 0)
  assert(run.resources.length > 0 && run.resources.every((r) => r.destroyed))
  const checks = events.filter((e) => e.kind === 'intermission_check')
  assert.equal(checks.length, total)
  let digest = ''
  for (let i = 0; i < total; i++) {
    const hash = createHash('sha256').update(digest)
    for (let n = i * 256; n < (i + 1) * 256; n++)
      hash.update(n + ':' + (n * 60000 + (n % 60) * 1000 + (n % 1000)) + '\n')
    digest = hash.digest('hex')
    assert(checks[i].detail.includes(digest.slice(0, 12)))
  }
  assert.equal(s.digest, digest)
  return { run_id: run.id, ...s, events: events.filter((e) => e.kind.startsWith('intermission_')) }
}

async function test(page) {
  page.setDefaultTimeout(32000)
  page.on('pageerror', (e) => report.errors.push(e.message))
  page.on('response', (r) => {
    if (r.status() >= 400) report.errors.push(r.status() + ' ' + r.url())
  })
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).origin === base) return route.continue()
    report.errors.push('Off-origin request blocked')
    return route.abort()
  })
  const dialog = page.getByRole('dialog')
  const button = (name, root = page) => root.getByRole('button', { name, exact: true })
  const text = (name) => page.getByText(name, { exact: true }).first().waitFor()
  const read = async (url) => {
    const result = await page.request.get(base + '/api/' + url, { maxRedirects: 0 })
    assert.equal(result.status(), 200)
    return result.json()
  }
  const take = async (name, width = 1440) => {
    await page.setViewportSize({ width, height: width === 1440 ? 1000 : 844 })
    await page.evaluate(() => document.fonts.ready)
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    if (shots)
      await page.screenshot({ path: path.join(shots, name + '.png'), animations: 'disabled' })
  }
  const queue = async (priority, title) => {
    await dialog.getByLabel('Title').fill(title)
    const response = page.waitForResponse(
      (r) => r.url() === base + '/api/jobs' && r.request().method() === 'POST',
    )
    await button('Queue job', dialog).click()
    const res = await response
    assert.equal(res.status(), 202)
    assert.equal(res.request().postDataJSON().priority, priority)
    const { id } = await res.json()
    assert.match(id, /^run_[a-f0-9]{32}$/)
    await page.getByRole('heading', { name: title, exact: true }).waitFor()
    assert.equal(page.url(), base + '/#/fleet/' + id)
    return id
  }

  const listing = await read('runs')
  assert.equal(listing.fleet, true)
  assert.equal(listing.provider, 'emulator')
  assert.equal(listing.role, 'operator')
  assert.equal(listing.tenant, 'local')
  assert.deepEqual(listing.runs, [], 'Use a disposable empty local Fleet')
  await page.goto(base + '/#/fleet')
  await button('New job').click()
  assert(await dialog.getByRole('radio', { name: 'Standard' }).isChecked())
  await dialog.getByRole('radio', { name: 'Batch' }).check()
  await take('schedule')
  const batch = await queue('batch', 'Verify compound durations')
  await button('Queue urgent job').waitFor()
  const before = await read('jobs/' + batch)
  assert(before.job.intermission.completed >= 1)
  assert.equal(before.job.intermission.phase, 'allocated')
  await button('Queue urgent job').click()
  assert(await dialog.getByRole('radio', { name: 'Urgent' }).isChecked())
  const urgent = await queue('urgent', 'Check the urgent parser fix')
  check('Operator opts in, then requests urgent work after at least one batch')
  await page.locator('.imProgress a[href="#/fleet/' + batch + '"]').waitFor()
  await take('urgent')
  await page.locator('.flLead .completed').waitFor()
  const priority = await read('jobs/' + urgent)
  report.urgent = verify(priority, 2)
  assert.equal(priority.job.intermission.peer_id, batch)
  await page.locator('.imProgress a[href="#/fleet/' + batch + '"]').click()
  await text('Resumed automatically')
  assert.equal(await button('Resume').count(), 0)
  await take('resumed')
  await button('Inspect wake').click()
  await dialog.getByText('Memory marker').waitFor()
  await button('Close', dialog).click()
  await page.locator('.flLead .completed').waitFor()
  const owner = await read('jobs/' + batch)
  report.batch = verify(owner, 16)
  assert.equal(owner.job.intermission.peer_id, urgent)
  assert.equal(report.batch.interruptions, 1)
  assert.equal(report.urgent.interruptions, 0)
  const handoff = [
    [owner, 'preempt'],
    [owner, 'suspended'],
    [priority, 'reserved'],
    [priority, 'release'],
    [owner, 'wake'],
    [owner, 'resumed'],
  ]
  let last = 0
  for (const [item, kind] of handoff) {
    const steps = item.events.filter((e) => e.kind === 'intermission_' + kind)
    assert.equal(steps.length, 1, kind)
    const at = Date.parse(steps[0].at)
    assert(at >= last, kind)
    last = at
  }
  const ops = owner.run.operations
  const paused = ops.findIndex((o) => o.kind === 'hibernate')
  const wake = ops.find((o) => o.kind === 'wake')
  assert(paused > 0 && wake)
  assert.equal(ops[paused].result.machine_id, wake.result.machine_id)
  assert.equal(wake.status, 'succeeded')
  assert.equal(ops[paused].params.generation, wake.params.generation)
  assert.deepEqual(ops[paused - 1].result.state, wake.result.state)
  report.wake = {
    machine_id: wake.result.machine_id,
    generation: wake.params.generation,
    marker: wake.result.state.marker,
    sha256: wake.result.state.sha256,
  }
  check(
    'Hibernation confirmed before urgent allocation, release before automatic wake, emulated state intact',
  )
  check(
    '16 + 2 cumulative test digests reproduced, resources released without any external effects',
  )
  await page.getByText('Cumulative test digest', { exact: true }).click()
  await text(report.batch.digest)
  await page.locator('.flSplit').evaluate((el) => el.scrollIntoView({ block: 'center' }))
  await take('proof')
  await page.evaluate(() => window.scrollTo(0, 0))
  await take('completed')
  await take('mobile', 390)
  await take('narrow', 320)
  await page.getByRole('tab', { name: 'History', exact: true }).click()
  await page.getByText('intermission suspended', { exact: true }).waitFor()
  await page.getByRole('link', { name: 'Back to fleet' }).click()
  await button('Open Verify compound durations').waitFor()
  await take('queue-mobile', 390)
  await take('queue')
  check('Peer navigation, historical wake and digest, no page overflow at 1440/390/320 px')

  // A separate run proves that an operator hold still needs an explicit resume.
  await button('New job').click()
  await dialog.getByRole('radio', { name: 'Batch' }).check()
  const manual = await queue('batch', 'Wait for an operator')
  await button('Queue urgent job').waitFor()
  await button('Pause').click()
  await button('Resume').waitFor()
  const held = await read('jobs/' + manual)
  assert.equal(held.job.status, 'paused')
  assert.equal(held.job.intermission.interruptions, 0)
  await text('Paused by operator')
  await button('Resume').click()
  await text('Resumed by operator')
  assert.equal(await page.getByText('Resumed automatically').count(), 0)
  await button('Cancel job').click()
  await button('Cancel job', dialog).click()
  await page.locator('.flLead .cancelled').waitFor()
  const stopped = await read('jobs/' + manual)
  assert.equal(stopped.job.intermission.phase, 'released')
  assert(stopped.run.resources.every((r) => r.destroyed))
  report.manual = {
    run_id: manual,
    status: stopped.job.status,
    interruptions: stopped.job.intermission.interruptions,
  }
  check('Manual pause waits for the operator and does not count as scheduler preemption')
}

async function main() {
  assert(/^[1-9]\d{0,4}$/.test(port) && Number(port) <= 65535)
  if (shots) {
    fs.mkdirSync(shots, { recursive: true })
    assert(
      !fs.readdirSync(shots).some((f) => f.endsWith('.png')),
      'Use a fresh screenshot directory',
    )
  }
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  try {
    await test(page)
  } catch (e) {
    if (shots) await page.screenshot({ path: path.join(shots, 'debug.png') }).catch(() => {})
    throw e
  } finally {
    await browser.close()
  }
}
main()
  .catch((e) => report.errors.push(e.stack))
  .finally(() => {
    console.log(JSON.stringify(report, null, 2))
    if (report.errors.length) process.exitCode = 1
  })
