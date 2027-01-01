// Drive ./demo --fleet --port 8744 through the operator UI. Only touch jobs created here.
const { chromium } = require('../web/node_modules/playwright')
const { createHash } = require('node:crypto')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const port = process.env.RELAY_TEST_PORT || '8744'
assert(/^\d{4,5}$/.test(port) && +port >= 1024 && +port <= 65535)
const origin = 'http://127.0.0.1:' + port
const shots = process.env.RELAY_CAPTURE_DIR
async function main() {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const checks = [],
    errors = []
  const dialog = page.getByRole('dialog')
  const button = (name, from = page) => from.getByRole('button', { name, exact: true })
  const click = (name, from) => button(name, from).click()
  const confirm = async (name) => {
    await click(name)
    await click(name, dialog)
  }
  const wait = async (text, check) => {
    await page.getByText(text).filter({ visible: true }).first().waitFor()
    checks.push(check)
  }
  const shot = async (name, width = 1440, height = 900, anchor) => {
    await page.setViewportSize({ width, height })
    await page.evaluate(() => document.fonts.ready)
    if (anchor)
      await page
        .locator(anchor)
        .first()
        .evaluate((e) => e.scrollIntoView({ block: 'start' }))
    else await page.evaluate(() => scrollTo(0, 0))
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    checks.push(name + ' fits ' + width + 'px')
    if (shots) await page.screenshot({ path: shots + '/' + name + '.png', animations: 'disabled' })
  }
  async function compareCells(width) {
    await page.setViewportSize({ width, height: 844 })
    const region = page.getByRole('region', { name: 'Test comparison' })
    assert(
      await region.evaluate((el) => {
        const first = el.querySelector('th:nth-child(3)')
        return (
          first.getBoundingClientRect().right <= el.getBoundingClientRect().right + 1 &&
          [...el.querySelectorAll('td,th')].every(
            (cell) => cell.scrollWidth <= cell.clientWidth + 1,
          )
        )
      }),
    )
    checks.push(
      'comparison keeps the inspected result visible and values unclipped at ' + width + 'px',
    )
  }
  const created = new Map()
  const job = async (title, task) => {
    await click('New job')
    await dialog.getByLabel('Task').selectOption(task)
    await dialog.getByLabel('Title').fill(title)
    const posted = page.waitForResponse(
      (r) => r.url() === origin + '/api/jobs' && r.request().method() === 'POST',
    )
    await click('Queue job', dialog)
    const response = await posted
    assert.equal(response.status(), 202)
    const { id } = await response.json()
    assert.match(id, /^run_[0-9a-f]{32}$/)
    created.set(title, id)
    await page.getByRole('heading', { name: title, exact: true }).waitFor()
    await button('Select result').waitFor()
    checks.push(title + ' reached review')
    return id
  }
  const read = async (id) => {
    const res = await page.request.get(origin + '/api/jobs/' + id, { maxRedirects: 0 })
    assert.equal(res.status(), 200)
    return res.json()
  }
  const open = async (title) => {
    if (await page.getByRole('link', { name: 'Back to fleet' }).count())
      await page.getByRole('link', { name: 'Back to fleet' }).click()
    const detail = await read(created.get(title))
    const active = button('Open ' + title).filter({ hasText: detail.job.id.slice(4, 12) })
    await active.click()
    await page.getByRole('heading', { name: title, exact: true }).waitFor()
  }
  page.setDefaultTimeout(12000)
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push([r.status(), r.url()])
  })
  try {
    await page.goto(origin)
    await wait('Local emulator', 'emulator label')
    const timers = 'Parse composite timeouts'
    const rules = 'Check grace-period boundaries'
    const title = 'Cap daily parking fees'
    const t = await job(timers, 'duration')
    await click('Pause')
    await button('Resume').waitFor()
    assert((await read(t)).run.branches.every((b) => b.phase === 'hibernated'))
    checks.push('pause hibernates each branch')
    await job(rules, 'fee')
    const id = await job(title, 'fee')
    await shot('queue')
    await click('Inspect candidate-a')
    assert(await button('Select result').isDisabled())
    await click('Inspect candidate-b')
    await page.getByRole('tab', { name: 'Diff', exact: true }).click()
    await wait('min(1000', 'recorded patch visible')
    await shot('compare', 1440, 900, '.flLead')
    await page.getByRole('tab', { name: 'Source', exact: true }).click()
    await wait('def fee(', 'inspect selected source')
    await page.getByRole('tab', { name: 'History', exact: true }).click()
    await wait('CP 03 · candidate-b', 'persisted checkpoint history')
    await page.getByRole('tab', { name: 'Tests', exact: true }).click()
    await compareCells(320)
    await compareCells(390)
    await shot('mobile', 390, 844, '.flLead')
    await confirm('Test worker loss')
    await wait('Replay gap 1 edit', 'verified point replay gap')
    await button('Select result').waitFor()
    const recovered = await read(id)
    assert.equal(recovered.run.branches.find((b) => b.name === 'candidate-b').generation, 2)
    assert.equal(
      recovered.run.operations.find((o) => o.kind === 'worker_loss').result.safe_to_drain,
      false,
    )
    assert.equal(recovered.run.operations.filter((o) => o.kind === 'mutate').length, 3)
    checks.push('new generation re-tests missing edit')
    await click('Select result')
    await button('Approve exact revision').waitFor()
    await click('Approve exact revision')
    await button('Publish to test CI').waitFor()
    await click('Revoke reporting')
    await button('Grant reporting').waitFor()
    assert.equal(await button('Publish to test CI').count(), 0)
    await click('Grant reporting')
    await button('Approve exact revision').waitFor()
    checks.push('mobile policy change invalidates prior approval')
    await click('Approve exact revision')
    await button('Publish to test CI').waitFor()
    await click('Publish to test CI')
    await wait('Receipt recovered by lookup', 'lost ACK resolved by lookup')
    const done = await read(id)
    assert.equal(done.run.receipts.length, 1)
    assert.equal(done.run.budget.spent, 1)
    assert.equal(done.run.budget.held, 0)
    checks.push('one receipt and charge')
    await shot('receipt-mobile', 390, 844, '.flPanel')
    await shot('receipt', 1440, 900, '.flLead')
    await confirm('Clean up')
    await wait('Compute released', 'cleanup complete')
    const download = page.waitForEvent('download')
    await click('Download fee.py')
    const saved = await download
    const hash = createHash('sha256')
      .update(fs.readFileSync(await saved.path()))
      .digest('hex')
    assert.equal(hash, done.run.selected.sha256)
    checks.push('download after cleanup matches approved hash')
    await open(timers)
    await click('Resume')
    await button('Select result').waitFor()
    assert((await read(t)).run.branches.every((b) => b.phase === 'running'))
    checks.push('all branches resumed')
    for (const name of [timers, rules]) {
      await open(name)
      await confirm('Cancel job')
      await page.locator('.flLead .flStatus.cancelled').waitFor()
    }
    for (const jid of created.values()) {
      const end = await read(jid)
      assert(end.run.resources.every((r) => r.destroyed))
    }
    checks.push('all three jobs released resources')
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify(
        {
          provider: 'emulator',
          model: 'recorded',
          ci: 'synthetic',
          time: new Date().toISOString(),
          publication: {
            job: id,
            selected: done.run.selected,
            budget: done.run.budget,
            receipt: done.run.receipts[0],
            recovery: done.run.operations.find((o) => o.kind === 'worker_loss').result,
            download_sha256: hash,
          },
          checks,
          errors,
        },
        null,
        2,
      ),
    )
  } catch (err) {
    if (shots) await page.screenshot({ path: shots + '/debug.png' })
    console.error(
      errors,
      Object.fromEntries(created),
      (await page.locator('body').innerText()).slice(0, 1200),
    )
    throw err
  } finally {
    await browser.close()
  }
}
main().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
