// Run against a fresh ./demo --fleet --port 8744. Only ./relay and Chrome may write.
const assert = require('node:assert/strict')
const { execFile } = require('node:child_process')
const { randomUUID } = require('node:crypto')
const path = require('node:path')
const { existsSync } = require('node:fs')
const { promisify } = require('node:util')
const { chromium } = require('../web/node_modules/playwright')

const port = process.env.RELAY_TEST_PORT || '8744'
const origin = 'http://127.0.0.1:' + port
const shots = process.env.RELAY_CAPTURE_DIR
const report = { checks: [], errors: [] }
const check = (name) => report.checks.push(name)
const evidence = ({ run_id, status, invoice, budget, receipt_id, outcome }) => ({
  run_id,
  status,
  invoice,
  budget,
  receipt_id,
  outcome,
})

async function cli(...args) {
  const { stdout } = await promisify(execFile)('./relay', ['--port', port, ...args, '--json'], {
    cwd: path.resolve(__dirname, '..'),
    env: { PATH: process.env.PATH, PYTHONDONTWRITEBYTECODE: '1' },
    timeout: 25000,
  })
  return JSON.parse(stdout)
}

// Test-only independent observation. The CLI only sees the public Fleet response.
async function receiverRows(id) {
  const root = path.resolve(__dirname, '..')
  const python = existsSync(path.join(root, '.venv-sqlite/bin/python'))
    ? '.venv-sqlite/bin/python'
    : '.venv/bin/python'
  const probe = `
import json, sqlite3, sys
from pathlib import Path
db = sqlite3.connect(Path('.local/fleet/receiver/ci.sqlite').absolute().as_uri()+'?mode=ro', uri=True)
rid = (sys.argv[1],)
rev = db.execute("SELECT document FROM po_changes WHERE run_id=?", rid).fetchone()
rows = db.execute("SELECT receipt FROM effects WHERE run_id=?", rid)
print(json.dumps(dict(
    revision=json.loads(rev[0])['version'],
    receipts=[json.loads(item[0])['receipt_id'] for item in rows],
    exceptions=db.execute("SELECT count(*) FROM po_exceptions WHERE run_id=?",rid).fetchone()[0])))
db.close()
`
  const { stdout } = await promisify(execFile)(
    path.join(root, python),
    ['-I', '-S', '-c', probe, id],
    { cwd: root, timeout: 5000, env: { PATH: process.env.PATH } },
  )
  return JSON.parse(stdout)
}

async function test(page) {
  const button = (name, root = page) => root.getByRole('button', { name, exact: true })
  const see = (text) => page.getByText(text).first().waitFor()
  const read = async (endpoint) => {
    const response = await page.request.get(origin + '/api/' + endpoint, { maxRedirects: 0 })
    assert.equal(response.status(), 200)
    return response.json()
  }
  page.setDefaultTimeout(15000)
  page.on('pageerror', (e) => report.errors.push(e.message))
  page.on('response', (r) => {
    if (r.status() >= 400) report.errors.push(r.status() + ' ' + r.url())
  })
  await page.route('**/*', (route) => {
    if (new URL(route.request().url()).origin === origin) return route.continue()
    report.errors.push('Off-origin request blocked')
    return route.abort()
  })

  const listing = await read('runs')
  assert.equal(listing.provider, 'emulator')
  assert.equal(listing.fleet, true)
  assert.equal(listing.tenant, 'local')
  assert.equal(listing.role, 'operator')
  assert.deepEqual(listing.runs, [], 'Requires an empty disposable local ledger')
  assert.deepEqual((await read('jobs')).jobs, [])
  check('Empty loopback Fleet with no credentials')

  const run = ['run', 'invoice', '--key', randomUUID(), '--wait', '15']
  const first = await cli(...run)
  const id = first.run_id
  assert.match(id, /^run_[a-f0-9]{32}$/)
  report.run_id = id
  const detail = () => read('jobs/' + id)
  const control = async (action, expected) => {
    const result = await cli(action, id, '--key', randomUUID(), '--wait', '15')
    assert.equal(result.run_id, id)
    assert.equal(result.status, expected)
  }
  assert.equal(first.status, 'review')
  assert.equal(first.task, 'invoice')
  assert.equal((await cli(...run)).run_id, id)
  assert.deepEqual(
    (await read('jobs')).jobs.map((j) => j.id),
    [id],
  )
  assert.equal(new URL(first.url).href, origin + '/#/fleet/' + id)
  await page.goto(first.url)
  await button('Approve R1').waitFor()
  assert.equal(page.url(), new URL(first.url).href)
  check('Identical CLI request returns one job and opens that job in Chrome')

  await button('Approve R1').click()
  await button('Record exception').waitFor()
  await control('pause', 'paused')
  await button('Change PO to R2').click()
  await see('Current PO · R2')
  await button('Resume').waitFor()
  const paused = await detail()
  const pending = await cli('status', id)
  assert.equal(pending.run_id, id)
  assert.equal(pending.status, 'paused')
  assert.equal(pending.invoice.worker_version, 1)
  assert.equal(pending.invoice.live_version, 2)
  assert.equal(pending.invoice.worker_revision, paused.run.branches[0].state.revision)
  assert.equal(pending.invoice.live_revision, paused.run.invoice.revision)
  assert.notEqual(pending.invoice.worker_revision, pending.invoice.live_revision)
  report.cli = { url: first.url, paused: evidence(pending) }
  check('Browser approval and receiver revision change span a CLI pause')

  await control('resume', 'review')
  await button('Approve R2').waitFor()
  await see('R1 approval is stale')
  assert.equal(await button('Record exception').count(), 0)
  const review = await cli('status', id)
  const after = await detail()
  assert.equal(review.run_id, id)
  assert.equal(review.status, 'review')
  assert.equal(review.invoice.worker_version, 2)
  assert.equal(review.invoice.live_version, 2)
  assert.equal(review.invoice.worker_revision, pending.invoice.live_revision)
  assert.equal(review.invoice.live_revision, review.invoice.worker_revision)
  assert.equal(review.invoice.variance_cents, 600)
  report.cli.resumed = evidence(review)
  assert.equal(review.receipt_id, null)
  assert.deepEqual(review.budget, { limit: 1, spent: 0, held: 0 })
  assert.deepEqual(after.run.reservations, [])
  assert.deepEqual(after.run.receipts, [])
  assert(after.events.some((e) => e.kind === 'stale_approval'))
  check('CLI resume invalidates R1 approval with no reservation or receipt')
  report.receiver = { beforeReapproval: await receiverRows(id) }
  assert.deepEqual(report.receiver.beforeReapproval, { revision: 2, receipts: [], exceptions: 0 })
  check('Read-only receiver audit finds the independent R2 edit and no accepted exception')

  await button('Approve R2').click()
  await page.getByLabel('Receiver response').selectOption('lost_ack')
  await button('Record exception').click()
  await see('Receipt recovered by lookup')
  await button('Clean up').waitFor()
  const done = await detail()
  const writes = done.run.operations.filter((o) => o.kind === 'publish')
  assert.equal(writes.length, 1)
  const [write] = writes
  assert.equal(write.status, 'succeeded')
  assert.equal(write.params.simulate, 'lost_ack')
  assert.equal(write.params.base_revision, after.run.invoice.revision)
  assert.equal(write.params.artifact_sha256, after.run.branches[0].state.sha256)
  assert.equal(write.result.lookup, true)
  assert.equal(done.run.receipts.length, 1)
  const [receipt] = done.run.receipts
  assert.equal(receipt.effect_key, 'po/exception')
  assert.equal(receipt.operation_id, write.id)
  assert.equal(receipt.id, write.result.receipt_id)
  report.receipt_id = receipt.id
  check('R2 recorded once and its lost response recovered by lookup')
  await page.locator('#receipt summary').click()
  await see('Receipt ' + receipt.id)
  if (shots) {
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: path.join(shots, 'cli-receipt.png'), animations: 'disabled' })
  }

  await button('Clean up').click()
  await button('Clean up', page.getByRole('dialog')).click()
  await page.locator('.flLead .completed').waitFor()
  const final = await detail()
  assert.equal(final.run.invoice.alive, false)
  assert(final.run.resources.every((r) => r.destroyed))
  assert.deepEqual(final.run.receipts, [receipt])
  assert.equal(final.run.reservations.length, 1)
  assert.equal(final.run.reservations[0].status, 'spent')
  assert.equal(final.run.reservations[0].operation_id, write.id)
  const status = await cli('status', id)
  assert.equal(status.run_id, id)
  assert.equal(status.status, 'completed')
  assert.equal(status.outcome, 'confirmed')
  assert.equal(status.receipt_id, receipt.id)
  assert.equal(status.receipt_operation_id, write.id)
  assert.equal(status.receipt_by_lookup, true)
  report.receiver.afterCleanup = await receiverRows(id)
  assert.deepEqual(report.receiver.afterCleanup, {
    revision: 2,
    receipts: [receipt.id],
    exceptions: 1,
  })
  check('Receiver, Fleet and CLI identify the same single receipt after cleanup')
  assert.deepEqual(status.budget, { limit: 1, spent: 1, held: 0 })
  assert.deepEqual(final.run.budget, status.budget)
  const logs = await cli('logs', id)
  assert.equal(logs.run_id, id)
  assert.deepEqual(logs.events, final.events)
  assert(logs.events.some((e) => e.kind === 'stale_approval'))
  assert(logs.events.some((e) => e.kind === 'published' && e.detail.includes('lookup')))
  report.cli.cleaned = evidence(status)
  report.cli.events = logs.events.filter((e) =>
    ['stale_approval', 'published', 'completed'].includes(e.kind),
  )
  report.lookup = {
    operation_id: write.id,
    receipt_id: write.result.receipt_id,
    lookup: write.result.lookup,
  }
  report.event_count = logs.events.length
  check('Worker stopped and CLI retained the same receipt, one spent unit and all events')
}

async function main() {
  assert(/^[1-9]\d{0,4}$/.test(port) && Number(port) <= 65535)
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    await test(await browser.newPage({ viewport: { width: 1440, height: 1024 } }))
  } finally {
    await browser.close()
  }
}

main()
  .catch((e) => report.errors.push(e.message))
  .finally(() => {
    console.log(JSON.stringify(report, null, 2))
    if (report.errors.length) process.exitCode = 1
  })
