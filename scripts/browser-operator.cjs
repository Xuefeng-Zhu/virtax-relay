// Chrome acceptance for a fresh, disposable ./demo --fleet --port 8744.
// All writes go through the product's controls. Refuse a populated ledger.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { chromium } = require('../web/node_modules/playwright')
const port = process.argv[2] ?? '8744'
assert(/^\d{4,5}$/.test(port))
const base = 'http://127.0.0.1:' + port
const shots = process.env.RELAY_CAPTURE_DIR
async function run() {
  const browser = await chromium.launch({ channel: 'chrome' })
  const desktop = { width: 1440, height: 900 }
  const page = await browser.newPage({ viewport: desktop })
  page.setDefaultTimeout(15000)
  const errors = [],
    checks = [],
    posts = [],
    ids = {},
    sizes = [1440, 390, 320]
  const role = (type, name, root = page) => root.getByRole(type, { name, exact: true })
  const button = (name, root) => role('button', name, root)
  const click = (name, root) => button(name, root).click()
  const link = (name) => role('link', name)
  const see = (text) => page.getByText(text).first().waitFor()
  const press = async (loc) => {
    await loc.focus()
    assert(await loc.evaluate((el) => el === document.activeElement))
    await page.keyboard.press('Enter')
  }
  const dialog = page.getByRole('dialog')
  const check = (name) => checks.push(name)
  const read = async (name) => {
    const res = await page.request.get(base + '/api/jobs' + (name ? '/' + ids[name] : ''), {
      maxRedirects: 0,
    })
    assert.equal(res.status(), 200)
    return res.json()
  }
  const take = async (name, width = 1440, anchor) => {
    await page.setViewportSize(width === 1440 ? desktop : { width, height: 844 })
    await page.evaluate(() => document.fonts.ready)
    if (anchor)
      await page
        .locator(anchor)
        .first()
        .evaluate((el) => el.scrollIntoView({ block: 'start' }))
    else await page.evaluate(() => scrollTo(0, 0))
    await page.evaluate(
      () =>
        new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    )
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    assert(overflow <= 0, name + ' overflow ' + overflow)
    assert.equal(await page.locator('vite-error-overlay').count(), 0)
    assert((await page.locator('main').innerText()).trim().length > 0)
    if (shots)
      await page.screenshot({
        path: shots + '/' + name + (width === 1440 ? '' : '-' + width) + '.png',
        animations: 'disabled',
      })
  }
  const responsive = async (name) => {
    for (const width of sizes) await take(name, width)
    await page.setViewportSize(desktop)
    check(name + ' · rendered at ' + sizes.join('/') + 'px without page overflow or error overlay')
  }
  const create = async (title, task) => {
    await click('New job')
    await dialog.getByLabel('Task').selectOption(task)
    await dialog.getByLabel('Title').fill(title)
    const submitted = page.waitForResponse(
      (r) => r.url() === base + '/api/jobs' && r.request().method() === 'POST',
    )
    await click('Queue job', dialog)
    const response = await submitted
    assert.equal(response.status(), 202)
    const { id } = await response.json()
    assert.match(id, /^run_[a-f0-9]{32}$/)
    ids[title] = id
    await role('heading', title).waitFor()
    await button(task === 'invoice' ? 'Approve R1' : 'Select result').waitFor()
    assert(page.url().endsWith('/' + id))
  }
  const finish = async (title, done = false) => {
    await role('heading', title).waitFor()
    const action = done ? 'Clean up' : 'Cancel job'
    await click(action)
    await click(action, dialog)
    await page.locator('.flLead .' + (done ? 'completed' : 'cancelled')).waitFor()
    const data = await read(title)
    assert(data.run.resources.every((r) => r.destroyed))
  }
  const home = async () => {
    await link('Fleet').click()
    await role(
      'heading',
      Object.keys(ids).length ? 'Fleet overview' : 'Choose your compute',
    ).waitFor()
  }
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('console', (msg) => {
    if (['warning', 'error'].includes(msg.type())) errors.push(msg.text())
  })
  page.on('request', (r) => {
    if (!r.url().startsWith(base + '/')) errors.push('off-origin request')
    if (r.method() === 'POST')
      posts.push({ path: new URL(r.url()).pathname, action: r.postDataJSON().action ?? 'new' })
  })
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push([r.status(), r.url()])
  })
  try {
    const before = await read()
    assert.deepEqual(before.jobs, [], 'Requires a disposable empty Fleet workspace')
    assert.equal(before.role, 'operator')
    // Delay and corrupt just the first read to test stale/error UI without
    // writing state or simulating a successful result.
    let answer
    const barrier = new Promise((resolve) => {
      answer = resolve
    })
    await page.route(
      base + '/api/jobs',
      async (route) => {
        await barrier
        await route.fulfill({ status: 200, contentType: 'application/json', body: '{' })
      },
      { times: 1 },
    )
    await page.goto(base)
    await see('Loading the queue')
    await take('loading')
    answer()
    await see('Cannot refresh')
    assert.equal(await button('New job').count(), 0)
    await take('error')
    await click('Retry')
    await see('Choose a first job')
    assert.equal(await page.title(), 'Fleet overview · Relay')
    check('Cold load, unreadable response, fail closed and retry')
    await responsive('empty')
    await page.getByRole('button', { name: /Invoice reconciliation/ }).click()
    assert.equal(await dialog.getByLabel('Task').inputValue(), 'invoice')
    await page.keyboard.press('Escape')
    await dialog.waitFor({ state: 'hidden' })
    await press(link('Reviews'))
    await see('Nothing waiting for review')
    await page.goBack()
    await see('Choose a first job')
    check('Template presets the task. Escape cancels and browser Back returns from the empty inbox')
    await press(button('Open command palette'))
    await dialog.getByRole('combobox').fill('Evidence')
    await dialog.getByRole('option', { name: 'Evidence', exact: true, selected: true }).waitFor()
    await page.keyboard.press('Enter')
    await role('heading', 'Evidence').waitFor()
    await see('Cold disk boot')
    await responsive('evidence')
    await press(button('Native'))
    assert.equal(await page.getByRole('article').count(), 4)
    await press(button('Outbound TCP details'))
    await see('safe_to_drain=false')
    await take('egress', 390, '[aria-label="Outbound TCP"]')
    await click('Local')
    assert.equal(await page.getByRole('article').count(), 4)
    await click('Controller crash details')
    await see('python3 -I -S scripts/verify_ci.py')
    await take('archive', 1440, '.recToolbar')
    await click('All')
    for (const [label, file] of [
      ['raw log', 'results/agent-point/trial.json'],
      ['verifier', 'scripts/verify_agent_point.py'],
    ]) {
      const downloading = page.waitForEvent('download')
      await press(link('Download ' + label + ' for Agent continuation'))
      const result = await downloading
      assert.deepEqual(fs.readFileSync(await result.path()), fs.readFileSync(file))
    }
    assert.deepEqual(posts, [])
    check(
      'Keyboard archive filters, drain limit, exact agent log and verifier downloads, no writes',
    )
    await home()
    const hold = 'Verify a missing confirmation',
      parse = 'Parse composite timeouts',
      fee = 'Cap daily parking fees',
      invoice = 'Review supplier variance',
      second = 'Check grace-period boundaries'
    await create(hold, 'invoice')
    await click('Approve R1')
    await page.getByLabel('Receiver response').selectOption('unknown')
    await click('Record exception')
    await button('Look up receipt').waitFor()
    await finish(hold)
    assert((await read(hold)).job.unresolved)
    check('The original synthetic effect remains unresolved after cancellation')
    await create(parse, 'duration')
    // The controller accepts the operation. Only its response to this
    // browser is damaged. A retry must bind the identical scope and intent.
    const pauseURL = base + '/api/jobs/' + ids[parse] + '/actions'
    const attempts = []
    await page.route(
      pauseURL,
      async (route) => {
        const req = route.request()
        attempts.push([req.headers()['idempotency-key'], req.postData()])
        if (attempts.length === 1) {
          const response = await route.fetch({ maxRedirects: 0 })
          assert.equal(response.status(), 202)
          await route.fulfill({ status: 202, contentType: 'application/json', body: '{' })
        } else await route.continue()
      },
      { times: 2 },
    )
    await click('Pause')
    await see('No confirmation for pause on run ' + ids[parse].slice(4, 12))
    await click('Retry request')
    await button('Resume').waitFor()
    assert.equal(attempts.length, 2)
    assert.match(attempts[0][0], /^relay\.ui1:local:operator:/)
    assert.deepEqual(attempts[0], attempts[1])
    assert.equal((await read(parse)).events.filter((e) => e.kind === 'pausing').length, 1)
    check('Lost controller acknowledgement reuses the scoped intent and pauses exactly once')
    await create(invoice, 'invoice')
    await click('Approve R1')
    await button('Record exception').waitFor()
    await click('Pause')
    await click('Change PO to R2')
    await see('R1 approval is stale')
    await click('Resume')
    await button('Approve R2').waitFor()
    const beforeR2 = await read(invoice)
    assert.equal(beforeR2.run.receipts.length, 0)
    assert.equal(beforeR2.run.reservations.length, 0)
    await create(second, 'fee')
    await create(fee, 'fee')
    await home()
    await see('1 awaiting approval')
    await see('Reapprove R2')
    await take('film/overview')
    await link('Reviews').click()
    await see('Prior approval stale')
    await take('film/approvals')
    await click('Review ' + fee)
    await button('Select result').waitFor()
    await take('film/queue')
    await page.getByRole('tab', { name: 'Diff', exact: true }).click()
    await see('min(1000')
    await take('film/compare', 1440, '.flLead')
    await page.getByRole('tab', { name: 'Tests', exact: true }).click()
    check('Opened the unselected fee job from the mixed inbox and inspected its diff')
    await take('run')
    const cp = button('CP 03 on candidate-b')
    await cp.focus()
    await page.keyboard.press('ArrowLeft')
    assert(!(await cp.evaluate((el) => el === document.activeElement)))
    await page.keyboard.press('ArrowRight')
    assert(await cp.evaluate((el) => el === document.activeElement))
    await page.keyboard.press('Enter')
    await dialog.getByText('Ready · simulated').first().waitFor()
    await take('point')
    await press(button('Next operation', dialog))
    await dialog
      .getByText(/Mutate · candidate-b/)
      .first()
      .waitFor()
    await press(button('Previous operation', dialog))
    await dialog
      .getByText(/Requested · Gen/)
      .first()
      .waitFor()
    await page.keyboard.press('Escape')
    await dialog.waitFor({ state: 'hidden' })
    // Radix restores focus after the dialog is removed, on the next event loop turn.
    await cp.and(page.locator(':focus')).waitFor({ timeout: 2000 })
    assert(await cp.evaluate((el) => el === document.activeElement))
    check('Keyboard moves among nodes, inspects requested and ready states, steps through events')
    await click('Test worker loss')
    await click('Test worker loss', dialog)
    await see('Replay gap 1 edit')
    await button('Select result').waitFor()
    await page.getByRole('tab', { name: 'History', exact: true }).click()
    await click('Inspect CP 03')
    await dialog
      .getByText(/Restored · candidate-b · Gen 2/)
      .first()
      .waitFor()
    await take('restored', 1440)
    await take('restored', 320)
    await page.keyboard.press('Escape')
    await page.setViewportSize(desktop)
    await click('Select result')
    await button('Approve exact revision').waitFor()
    check('History links restored CP 03 to generation 2 only after the simulated recovery')
    const postCount = posts.length
    await home()
    await see('2 awaiting approval')
    await see('1 held outcome')
    await see('Reapprove R2')
    assert.equal(await page.locator('.ovRow').count(), 5)
    assert((await page.locator('.ovRow').first().innerText()).includes(hold))
    await responsive('overview')
    for (const w of [375, 660, 720, 882, 1001, 1121, 1280]) await take('fit', w)
    await page.setViewportSize(desktop)
    check('Two exact approvals, one held outcome first, one selection, one pause and real capacity')
    await press(page.getByRole('button', { name: /Needs review/ }))
    assert.equal(await page.locator('.ovRow').count(), 4)
    await page.getByLabel('Find a job').fill('no matches')
    await see('No matching runs')
    await click('Clear filters')
    await page.setViewportSize({ width: 320, height: 844 })
    await page.getByLabel('Run filter').selectOption('paused')
    await press(button('Open ' + parse))
    await button('Resume').waitFor()
    await page.goBack()
    await see('1 of 5 runs')
    assert.equal(await page.getByLabel('Run filter').inputValue(), 'paused')
    await page.getByLabel('Run filter').selectOption('all')
    check('Desktop filter and search, mobile filter, selected row and browser Back retain state')
    await press(button('Open workspace navigation'))
    await press(link('Reviews'))
    await see('Prior approval stale')
    await see('Gen 2 · Policy v1')
    assert.equal(await page.locator('.ovInbox button').count(), 4)
    assert.equal(posts.length, postCount)
    await responsive('approvals')
    check(
      'Inbox distinguishes selection, stale R1 and exact recovered file. Navigation never posts',
    )
    await press(button('Review ' + hold))
    await button('Look up receipt').waitFor()
    assert.equal(await button('Record exception').count(), 0)
    await take('held', 390, '.invDecision')
    await click('Look up receipt')
    await see('reconcile_ci · review')
    const ledger = (await read(hold)).run
    assert.equal(ledger.operations.filter((o) => o.kind === 'publish').length, 1)
    assert.equal(ledger.budget.held, 1)
    assert.equal(ledger.receipts.length, 0)
    check(
      'Cancelled held run allows lookup only. A failed lookup retains one unit and one original POST',
    )
    await link('Back to inbox').click()
    await press(button('Review ' + invoice))
    await press(button('Approve R2'))
    await button('Record exception').waitFor()
    await click('Record exception')
    await see('Receipt recovered by lookup')
    await finish(invoice, true)
    const settled = (await read(invoice)).run
    const [receipt] = settled.receipts
    assert.equal(settled.receipts.length, 1)
    assert.equal(settled.budget.spent, 1)
    await home()
    await page.getByLabel('Run filter').selectOption('receipts')
    await see('1 of 5 runs')
    await press(button('Receipt for ' + invoice))
    const panel = page.locator('details#receipt[open]')
    await panel.waitFor()
    assert(await panel.locator('summary').evaluate((el) => el === document.activeElement))
    assert((await panel.innerText()).includes(receipt.id))
    assert((await panel.innerText()).includes(beforeR2.run.invoice.revision))
    await take('receipt', 390, '#receipt')
    await page.reload()
    await panel.waitFor()
    check(
      'Keyboard approval on mobile, one exact R2 receipt, direct link survives cleanup and reload',
    )
    await page.setViewportSize(desktop)
    await link('Reviews').click()
    await press(button('Review ' + fee))
    await press(button('Approve exact revision'))
    await button('Publish to test CI').waitFor()
    await link('Back to inbox').click()
    await see('Approved · awaiting action')
    await click('Review ' + fee)
    await click('Publish to test CI')
    await see('Receipt recovered by lookup')
    await take('film/receipt', 1440, '.flLead')
    await finish(fee, true)
    await home()
    await button('Receipt for ' + fee).waitFor()
    await responsive('receipts')
    await click('Receipt for ' + fee)
    await panel.waitFor()
    const completed = (await read(fee)).run
    assert.equal(completed.receipts.length, 1)
    assert.equal(completed.selected.generation, 2)
    assert((await panel.innerText()).includes(completed.selected.sha256))
    assert.equal(completed.budget.spent, 1)
    check('Approval alone does not publish. The original CI receipt links generation 2 to its file')
    for (const title of [parse, second]) {
      await home()
      await click('Open ' + title)
      await finish(title)
    }
    const after = await read()
    assert.equal(after.capacity.active, 0)
    assert.equal(after.jobs.filter((j) => j.unresolved).length, 1)
    assert.equal(after.jobs.filter((j) => j.receipt_id).length, 2)
    await page.goto(base + '/#/fleet/run_' + '0'.repeat(32))
    await see('Run unavailable')
    assert.equal(await button('Cancel job').count(), 0)
    check(
      'No resources left, two receipts and one manual hold. Missing run never opens another job',
    )
    const beforeRotation = posts.length
    await page.route(
      base + '/api/jobs',
      async (route) => {
        const r = await route.fetch({ maxRedirects: 0 })
        await route.fulfill({ json: { ...(await r.json()), tenant: 'replacement' } })
      },
      { times: 1 },
    )
    await link('Reviews').click()
    await role('heading', 'Open the job queue').waitFor()
    assert.equal(await button('New job').count(), 0)
    assert.equal(posts.length, beforeRotation)
    check('A simulated change to the returned workspace locks the tab without a write')
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify(
        {
          time: new Date().toISOString(),
          provider: 'local emulator and local Python',
          browser: browser.version(),
          ids,
          checks,
          errors,
          ledger: after.jobs.map(({ id, status, unresolved, receipt_id }) => ({
            id,
            status,
            unresolved,
            receipt_id,
          })),
        },
        null,
        2,
      ),
    )
  } catch (e) {
    if (shots) await page.screenshot({ path: shots + '/debug.png' })
    console.error({ checks, errors }, (await page.locator('body').innerText()).slice(0, 1300))
    throw e
  } finally {
    await browser.close()
  }
}
run().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
