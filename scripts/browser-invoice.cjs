// Run against ./demo --fleet --port 8744 with local Chrome. Synthetic records only.
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { chromium } = require('../web/node_modules/playwright')
const origin = 'http://127.0.0.1:8744'
const shots = process.env.RELAY_CAPTURE_DIR
async function check() {
  const browser = await chromium.launch({ channel: 'chrome' })
  const desktop = { width: 1440, height: 900 }
  const page = await browser.newPage({ viewport: desktop })
  page.setDefaultTimeout(12000)
  const checks = [],
    errors = []
  const dialog = page.getByRole('dialog')
  const button = (name, scope = page) => scope.getByRole('button', { name, exact: true })
  const click = (name, scope) => button(name, scope).click()
  const text = async (name, why) => {
    await page.getByText(name).first().waitFor()
    checks.push(why)
  }
  const take = async (name, width = 1440, selector = '.flLead') => {
    await page.setViewportSize(width === 1440 ? desktop : { width, height: 844 })
    await page.evaluate(() => document.fonts.ready)
    await page
      .locator(selector)
      .first()
      .evaluate((el) => el.scrollIntoView({ block: 'start' }))
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    checks.push(name + ' fits ' + width + 'px')
    if (shots) await page.screenshot({ path: shots + '/' + name + '.png', animations: 'disabled' })
  }
  const read = async (id) => {
    const r = await page.request.get(origin + '/api/jobs/' + id, { maxRedirects: 0 })
    assert.equal(r.status(), 200)
    return r.json()
  }
  const create = async (title) => {
    await click('New job')
    await dialog.getByLabel('Task').selectOption('invoice')
    await dialog.getByLabel('Title').fill(title)
    await dialog.getByLabel('Effect budget').selectOption('1')
    const posted = page.waitForResponse(
      (r) => r.url() === origin + '/api/jobs' && r.request().method() === 'POST',
    )
    await click('Queue job', dialog)
    const response = await posted
    assert.equal(response.status(), 202)
    const { id } = await response.json()
    assert.match(id, /^run_[a-f0-9]{32}$/)
    await page.getByRole('heading', { name: title, exact: true }).waitFor()
    await button('Approve R1').waitFor()
    assert.equal((await read(id)).run.task, 'invoice')
    return id
  }
  const cleanup = async (id, name, status) => {
    await click(name)
    await click(name, dialog)
    await page.locator('.flLead .flStatus.' + status).waitFor()
    const final = await read(id)
    assert.equal(final.run.invoice.alive, false)
    assert(final.run.resources.every((r) => r.destroyed))
    checks.push('worker stopped · ' + status)
  }
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push([r.status(), r.url()])
  })
  try {
    await page.goto(origin)
    const id = await create('Review supplier variance')
    await text('Local simulation · no payments', 'no payment label')
    await text('+$25.00', 'R1 quantity exception')
    await click('Approve R1')
    await button('Record exception').waitFor()
    const first = await read(id)
    await click('Pause')
    await button('Change PO to R2').waitFor()
    await click('Change PO to R2')
    await text('Current PO · R2', 'independent destination changed')
    await text('R1 approval is stale', 'old approval unavailable while paused')
    await button('Resume').waitFor()
    const paused = await read(id)
    assert.equal(paused.job.status, 'paused')
    assert.equal(paused.run.branches[0].state.document.version, 1)
    assert.equal(paused.run.invoice.document.version, 2)
    assert.equal(await button('Record exception').count(), 0)
    await take('paused')
    await click('Resume')
    await button('Approve R2').waitFor()
    await text('+$6.00', 'R2 unit price exception')
    await text('Sequence 1 → 3', 'process witness advanced twice')
    const after = await read(id)
    const states = [first, paused, after].map((d) => d.run.branches[0].state)
    for (const [i, s] of states.entries()) {
      assert.equal(s.witness.seq, i + 1)
      assert.equal(s.witness.pid, states[0].witness.pid)
      assert.equal(s.witness.context_sha256, states[0].witness.context_sha256)
      const digest = createHash('sha256').update(Buffer.from(s.witness.proof, 'hex')).digest('hex')
      assert.equal(digest, s.witness.previous)
      if (i) assert.equal(digest, states[i - 1].witness.proof)
    }
    assert(after.events.some((e) => e.kind === 'stale_approval'))
    assert.equal(after.run.reservations.length, 0)
    assert.equal(after.run.receipts.length, 0)
    assert.equal(await button('Record exception').count(), 0)
    checks.push('R1 approval invalidated before spending or recording')
    await take('recheck')
    await take('lines-mobile', 390, '.invSummary')
    await take('decision-narrow', 320, '.invDecision')
    await click('Approve R2')
    await button('Record exception').waitFor()
    assert.equal(await page.getByLabel('Receiver response').inputValue(), 'lost_ack')
    await click('Record exception')
    await text('Receipt recovered by lookup', 'lost response imported by lookup')
    await take('mobile', 390, '.invDecision')
    await take('receipt')
    const done = await read(id)
    const writes = done.run.operations.filter((o) => o.kind === 'publish')
    assert.equal(writes.length, 1)
    assert.equal(writes[0].params.base_revision, after.run.invoice.revision)
    assert.equal(writes[0].params.artifact_sha256, states[2].sha256)
    assert.equal(writes[0].result.lookup, true)
    assert.equal(done.run.receipts.length, 1)
    assert.equal(done.run.receipts[0].effect_key, 'po/exception')
    assert.deepEqual(done.run.budget, { limit: 1, held: 0, spent: 1 })
    checks.push('one R2 record, one receipt, one synthetic unit')
    await cleanup(id, 'Clean up', 'completed')
    const other = await create('Check an unresolved response')
    await click('Approve R1')
    await page.getByLabel('Receiver response').selectOption('unknown')
    await click('Record exception')
    await button('Look up receipt').waitFor()
    await click('Look up receipt')
    await page
      .getByText(/reconcile.ci · review/i)
      .first()
      .waitFor()
    const hold = await read(other)
    assert.equal(hold.job.status, 'blocked')
    assert.equal(hold.run.operations.filter((o) => o.kind === 'publish').length, 1)
    assert.deepEqual(hold.run.budget, { limit: 1, held: 1, spent: 0 })
    assert.equal(await button('Record exception').count(), 0)
    checks.push('unsupported lookup keeps hold without resending')
    await cleanup(other, 'Cancel job', 'cancelled')
    assert.equal((await read(other)).run.budget.held, 1)
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify(
        {
          time: new Date().toISOString(),
          workload: 'synthetic invoice',
          worker: 'local Python child',
          id,
          receipt: done.run.receipts[0],
          states,
          checks,
          errors,
        },
        null,
        2,
      ),
    )
  } catch (e) {
    if (shots) await page.screenshot({ path: shots + '/debug.png' })
    console.error(errors, (await page.locator('body').innerText()).slice(0, 1900))
    throw e
  } finally {
    await browser.close()
  }
}
check().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
