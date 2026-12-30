// node scripts/browser-factory.cjs http://127.0.0.1:8758 /tmp/relay-factory-shots
// Disposable ./demo --cloud only. Chrome drives every mutation through the UI.
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { mkdirSync } = require('node:fs')
const { join } = require('node:path')
const { chromium } = require('../web/node_modules/playwright')

const [origin, screens] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/.test(origin) && new URL(origin).origin === origin)
assert(screens, 'Supply a screenshot directory')
const owner = 'atlas-owner'
const cedar = 'cedar-owner'
const goal = 'Parse compound durations into milliseconds without changing simple inputs.'
const example = '2m15s'
const desktop = { width: 1440, height: 960 }

async function exercise(page) {
  const checks = [],
    errors = [],
    writes = []
  page.setDefaultTimeout(18000)
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push([r.status(), new URL(r.url()).pathname])
  })
  await page.context().route('**/*', (route) => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.origin !== origin || url.pathname.startsWith('/connect/')) {
      errors.push('Blocked non-sample traffic')
      return route.abort()
    }
    if (req.method() !== 'GET') {
      if (req.method() !== 'POST' || req.headers()['x-relay-profile'] !== owner) {
        errors.push('Blocked unexpected method or profile')
        return route.abort()
      }
      writes.push(url.pathname)
    }
    return route.continue()
  })
  const check = (condition, label) => {
    assert(condition, label)
    checks.push(label)
  }
  const role = (kind, name, scope = page) => scope.getByRole(kind, { name, exact: true })
  const button = (name, scope) => role('button', name, scope)
  const link = (name) => role('link', name)
  const label = (name) => page.getByLabel(name, { exact: true })
  const matrix = role('region', 'Acceptance review')
  const dialog = page.getByRole('dialog')
  const start = button('Start run')
  const select = button('Select result')
  const enter = async (target) => {
    await target.focus()
    assert(await target.evaluate((el) => document.activeElement === el))
    await page.keyboard.press('Enter')
  }
  const confirm = async (name) => {
    await button(name).click()
    await button(name, dialog).click()
  }
  const read = async (id = '', profile = owner, expected = 200) => {
    assert(!id || /^run_[a-f0-9]{32}$/.test(id))
    const r = await page.request.get(origin + '/api/jobs' + (id ? '/' + id : ''), {
      headers: { 'X-Relay-Profile': profile },
      maxRedirects: 0,
    })
    assert.equal(r.status(), expected)
    return r.json()
  }
  const capture = async (name) => {
    await page.evaluate(() => document.fonts.ready)
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize(width === 1440 ? desktop : { width, height: 844 })
      await page.evaluate(
        () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
      )
      const bounds = await page.evaluate(() => ({
        page: document.documentElement.scrollWidth,
        right: Math.max(
          0,
          ...[
            ...document.querySelectorAll(
              '[role="dialog"], [role="alertdialog"], [aria-label="Acceptance review"], .wkBar > *, .wkTabs a',
            ),
          ].map((el) => el.getBoundingClientRect().right),
        ),
      }))
      assert(bounds.page <= width && bounds.right <= width + 1, name + ' overflows at ' + width)
      // Page width alone misses overlapping values inside a fixed-layout table.
      const comparison = role('region', 'Acceptance example comparison')
      if (await comparison.isVisible()) {
        const measured = await comparison.evaluate((el) => {
          const cells = [...el.querySelectorAll('th,td')]
          const first = cells[0].getBoundingClientRect().left
          el.scrollLeft = el.scrollWidth
          const anchored = Math.abs(cells[0].getBoundingClientRect().left - first) <= 1
          el.scrollLeft = 0
          return {
            anchored,
            labels: cells
              .filter((c) => c.scrollWidth > c.clientWidth + 1)
              .map((c) => c.textContent),
          }
        })
        assert.deepEqual(measured, { anchored: true, labels: [] }, name + ' cells at ' + width)
      }
      await page.screenshot({
        path: join(screens, name + '-' + width + '.png'),
        fullPage: !(await dialog.isVisible()),
        animations: 'disabled',
      })
    }
    await page.setViewportSize(desktop)
    checks.push(name + ' fits 1440, 390 and 320')
  }

  for (const profile of [owner, cedar]) {
    const state = await read('', profile)
    check(
      state.workspace?.simulated === true &&
        state.workspace.profile === profile &&
        state.workspace.role === 'owner' &&
        !state.jobs.length &&
        !state.workspace.pools.length,
      profile + ' is an empty local workspace',
    )
  }
  await page.goto(origin)
  await link('Open projects').waitFor()
  await capture('01-landing')
  await enter(link('Open projects'))
  const projects = origin + '/?profile=atlas-owner#/projects'
  await page.waitForURL(projects)
  await page
    .locator('h1')
    .filter({ hasText: /^Software projects$/ })
    .waitFor()
  await page.locator('.rxSamples > summary').click()
  await button('Parking').click()
  await label('Input 1').fill('1441')
  await page.reload()
  await start.waitFor()
  check(
    (await label('Input 1').inputValue()) === '1441' &&
      (await page.locator('.fxError').isVisible()) &&
      (await button('Parking').getAttribute('aria-pressed')) === 'true',
    'Parking retains its own draft and reports out-of-range minutes',
  )
  await label('Input 1').fill('46')
  await enter(button('Timers'))
  await start.waitFor()
  check(await start.isDisabled(), 'No submission without a grant')
  async function describe(title, expected) {
    await label('Change title').fill(title)
    await label('Goal').fill(goal)
    await label('Input 1').fill(example)
    await label('Expected 1').fill(expected)
  }
  const mismatch = 'Check the duration contract'
  await describe(mismatch, '999')
  await page.reload()
  await start.waitFor()
  check(
    (await label('Expected 1').inputValue()) === '999' &&
      (await label('Change title').inputValue()) === mismatch &&
      (await start.isDisabled()),
    'Reload keeps a private draft without dispatch',
  )
  for (const profile of ['atlas-operator', 'atlas-viewer', 'cedar-owner']) {
    await page.goto(origin + '/?profile=' + profile + '#/projects')
    await role('heading', 'Software projects').waitFor()
    await page.locator('.rxSamples > summary').click()
    check(
      !(await page.locator('body').innerText()).includes(mismatch) &&
        !(await page.locator('input').evaluateAll((els) => els.map((el) => el.value))).includes(
          mismatch,
        ),
      profile + ' did not inherit the Atlas owner draft',
    )
    if (profile !== cedar) {
      check(
        (!(await button('Link sample compute').count()) ||
          (await button('Link sample compute').isDisabled())) &&
          (!(await start.count()) || (await start.isDisabled())),
        profile + ' cannot authorize new capacity',
      )
    }
  }
  await page.goto(projects)
  await start.waitFor()
  check(
    (await label('Expected 1').inputValue()) === '999' && !writes.length,
    'Switching back restores only this draft',
  )
  await capture('02-change')
  await enter(button('Link sample compute'))
  await button('Inspect Atlas Linux').click()
  await label('Select atlas-linux-1').check()
  check(
    !writes.length && (await button('Link compute').isDisabled()),
    'Selecting a node grants nothing',
  )
  await label('Allow simulated dispatch').check()
  await capture('03-consent')
  await button('Link compute').click()
  await dialog.waitFor({ state: 'hidden' })
  await start.and(page.locator(':enabled')).waitFor()
  const state = await read()
  check(
    page.url() === projects &&
      !state.jobs.length &&
      state.workspace.pools.length === 1 &&
      state.workspace.pools[0].status === 'ready' &&
      writes.length === 1 &&
      writes[0] === '/api/workspace/compute',
    'Explicit simulated grant, no automatic run',
  )
  assert.deepEqual(
    await Promise.all(
      ['Change title', 'Goal', 'Input 1', 'Expected 1'].map((n) => label(n).inputValue()),
    ),
    [mismatch, goal, example, '999'],
  )
  checks.push('Linking compute preserves the complete draft')
  await capture('04-ready')
  await label('Goal').fill('First line\nNot accepted')
  check(await start.isDisabled(), 'A multiline brief cannot be submitted')
  await label('Goal').fill(goal)
  await label('Input 2').fill(example)
  check(await start.isDisabled(), 'A duplicate example cannot be submitted')
  await label('Input 2').fill('250ms')

  async function launch(title, count) {
    await start.and(page.locator(':enabled')).waitFor()
    await enter(start)
    await page.waitForURL((url) => /^#\/runs\/run_[0-9a-f]{32}$/.test(url.hash))
    const runURL = page.url()
    const id = runURL.split('/').pop()
    await matrix.waitFor()
    await select.waitFor({ timeout: 45000 })
    const before = writes.length
    await page.reload()
    await matrix.waitFor()
    await select.waitFor()
    await enter(button('Inspect candidate-b'))
    assert.equal(page.url(), runURL)
    const data = await read(id)
    const manifest = data.job.manifest
    const winner = data.run.branches.find((b) => b.name === 'candidate-b')
    const result = data.acceptance.branches.find((item) => item.branch_id === winner.id)
    const actual = result.checks.find((item) => item.input === example)
    const text = await matrix.innerText()
    check(
      data.run.id === id &&
        data.job.manifest.title === title &&
        data.job.placement.node_id === 'atlas-linux-1' &&
        data.run.branches.length === 3 &&
        data.run.checkpoints.length === 3 &&
        winner.state.passed === 8 &&
        winner.state.total === 8,
      title + ' uses its own three branches and eight passing built-in tests on B',
    )
    check(
      manifest.brief.project === 'synthetic/timers' &&
        manifest.brief.goal === goal &&
        manifest.spec_sha256 === data.acceptance.spec_sha256 &&
        manifest.base_sha256 === data.acceptance.base_sha256 &&
        actual.actual === '135000' &&
        actual.expected === (count === 1 ? '999' : '135000') &&
        actual.ok === (count === 2) &&
        (result.passed === result.total) === (count === 2),
      title + ' checks the fixed implementation against this pinned brief',
    )
    check(
      text.includes(goal) &&
        text.includes(example) &&
        text.replaceAll(',', '').includes('135000') &&
        writes.length === before &&
        writes.filter((path) => path === '/api/jobs').length === count,
      title + ' retains the goal and computed result after reload without resubmission',
    )
    return { id, winner, spec: manifest.spec_sha256, base: manifest.base_sha256 }
  }
  const failed = await launch(mismatch, 1)
  check(
    (await matrix.innerText()).includes('999') && (await select.isDisabled()),
    '8/8 regression tests cannot override a failed acceptance example',
  )
  await capture('05-rejected')
  check(
    (await matrix.innerText()).includes(
      'No candidate passes both the original tests and your examples',
    ),
    'Partial example matches never qualify a branch',
  )
  await confirm('Cancel job')
  await page.locator('.flStatus.cancelled').first().waitFor()
  const old = await read(failed.id)
  check(
    !old.run.selected && !old.run.receipts.length && !old.run.budget.spent,
    'Rejected run has no delivery',
  )
  await enter(link('Back to projects'))
  await page.waitForURL(projects)
  check(
    (await link(mismatch).getAttribute('href')) === '#/runs/' + failed.id,
    'Recent runs link to the exact reviewed job',
  )
  check(
    (await label('Expected 1').inputValue()) === '999' &&
      (await label('Change title').inputValue()) === mismatch,
    'Draft retained separately from the closed run',
  )
  const title = 'Support minutes and seconds'
  await describe(title, '135000')
  const inputs = page.getByLabel(/^Input [0-9]+$/)
  const row = (await inputs.count()) + 1
  await button('Add example').click()
  await label('Input ' + row).fill('3m07s')
  await label('Expected ' + row).fill('187000')
  await capture('06-new-contract')
  const passed = await launch(title, 2)
  check(
    failed.id !== passed.id &&
      failed.base === passed.base &&
      failed.spec !== passed.spec &&
      failed.winner.state.sha256 === passed.winner.state.sha256 &&
      (await read(failed.id)).acceptance.spec_sha256 === failed.spec &&
      (await matrix.innerText()).includes('3m07s') &&
      (await select.isEnabled()),
    'Only the corrected run can deliver the passing candidate',
  )
  await button('Inspect candidate-a').click()
  check(await select.isDisabled(), 'An incomplete candidate cannot be delivered')
  await button('Inspect candidate-b').click()
  await capture('07-acceptance')
  await enter(select)
  await button('Approve exact revision').waitFor()
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    button('Download duration.py').click(),
  ])
  const digest = createHash('sha256')
  for await (const chunk of await download.createReadStream()) digest.update(chunk)
  const sha = digest.digest('hex')
  const selected = (await read(passed.id)).run
  check(
    download.suggestedFilename() === 'duration.py' &&
      sha === passed.winner.state.sha256 &&
      selected.selected.sha256 === sha &&
      !selected.receipts.length &&
      !selected.budget.spent,
    'Downloaded bytes match the passing branch before CI approval',
  )
  const ci = role('region', 'Synthetic CI')
  await ci.locator('summary').click()
  check((await ci.innerText()).includes(sha), 'The proposed CI action binds this exact result')
  await capture('08-approval')
  await enter(button('Approve exact revision'))
  await button('Publish to test CI').waitFor()
  check(!(await read(passed.id)).run.receipts.length, 'Approval alone does not publish')
  await button('Publish to test CI').click()
  await ci.getByText('Receipt recovered by lookup').waitFor()
  await ci.locator('#receipt summary').click()
  const done = (await read(passed.id)).run
  const sends = done.operations.filter((op) => op.kind === 'publish')
  check(
    done.receipts.length === 1 &&
      done.budget.spent === 1 &&
      sends.length === 1 &&
      sends[0].id === done.receipts[0].operation_id &&
      sends[0].params.artifact_sha256 === sha &&
      (await ci.innerText()).includes(done.receipts[0].id),
    'A lost synthetic CI response recovers the one matching receipt and one budget unit',
  )
  await capture('09-receipt')
  await confirm('Clean up')
  await page.locator('.flStatus.completed').first().waitFor()
  await read(passed.id, cedar, 404)
  check(!(await read('', cedar)).jobs.length, 'Cedar cannot read the Atlas run')
  // Keep the old editor open while a second owner tab changes the pool grant.
  await link('Back to projects').click()
  await button('Parking').click()
  await start.and(page.locator(':enabled')).waitFor()
  const compute = await page.context().newPage()
  compute.setDefaultTimeout(18000)
  compute.on('pageerror', (error) => errors.push(error.message))
  await compute.goto(origin + '/?profile=' + owner + '#/compute')
  await button('Disconnect', compute).click()
  await button('Reconnect', compute).waitFor()
  await start.and(page.locator(':disabled')).waitFor()
  check(
    (await read()).workspace.pools[0].status === 'disconnected',
    'Open project loses dispatch access',
  )
  await button('Reconnect', compute).click()
  await button('Disconnect', compute).waitFor()
  const pool = page.getByRole('radio', { name: /Atlas Linux/i })
  await pool.waitFor()
  check(
    !(await pool.isChecked()) &&
      (await start.isDisabled()) &&
      (await read()).workspace.pools[0].generation > state.workspace.pools[0].generation,
    'An open editor does not adopt a replacement grant',
  )
  await compute.close()
  await page.reload()
  await pool.waitFor()
  check(
    !(await pool.isChecked()) &&
      (await start.isDisabled()) &&
      (await button('Parking').getAttribute('aria-pressed')) === 'true',
    'Reload preserves the project but requires confirmation for a different generation',
  )
  await pool.check()
  await start.and(page.locator(':enabled')).waitFor()
  await start.click()
  await page.waitForURL((url) => /^#\/runs\/run_[0-9a-f]{32}$/.test(url.hash))
  const parking = page.url().split('/').pop()
  await select.waitFor({ timeout: 45000 })
  await button('Inspect candidate-b').click()
  const fee = await read(parking)
  const capped = fee.run.branches.find((b) => b.name === 'candidate-b')
  const observed = fee.acceptance.branches.find((b) => b.branch_id === capped.id)
  check(
    fee.job.manifest.brief.project === 'synthetic/parking' &&
      observed.passed === 2 &&
      observed.checks.map((item) => item.actual).join(',') === '250,1000' &&
      (await select.isEnabled()),
    'Parking checks actual cents after explicit grant selection',
  )
  await capture('10-parking')
  await confirm('Cancel job')
  await page.locator('.flStatus.cancelled').first().waitFor()
  await link('Compute').click()
  await button('Disconnect').click()
  await button('Unlink').click()
  await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
  const last = await read()
  check(
    last.jobs.length === 3 && last.workspace.pools[0].status === 'unlinked',
    'Three runs, retired grant',
  )
  for (const id of [failed.id, passed.id, parking]) {
    const { run } = await read(id)
    check(
      run.resources.length && run.resources.every((r) => r.destroyed && !r.removing),
      id + ' released',
    )
  }
  assert.deepEqual(errors, [])
  return {
    source: 'local sample, synthetic CI',
    checks,
    failed: failed.id,
    passed: passed.id,
    parking,
    sha,
    errors,
  }
}

async function main() {
  mkdirSync(screens, { recursive: true })
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const context = await browser.newContext({
      viewport: desktop,
      reducedMotion: 'reduce',
      locale: 'en-US',
      serviceWorkers: 'block',
    })
    const page = await context.newPage()
    try {
      console.log(JSON.stringify(await exercise(page), null, 2))
    } catch (error) {
      // Page width alone misses overlapping values inside a fixed-layout table.
      const comparison = role('region', 'Acceptance example comparison')
      if (await comparison.isVisible()) {
        const measured = await comparison.evaluate((el) => {
          const cells = [...el.querySelectorAll('th,td')]
          const first = cells[0].getBoundingClientRect().left
          el.scrollLeft = el.scrollWidth
          const anchored = Math.abs(cells[0].getBoundingClientRect().left - first) <= 1
          el.scrollLeft = 0
          return {
            anchored,
            labels: cells
              .filter((c) => c.scrollWidth > c.clientWidth + 1)
              .map((c) => c.textContent),
          }
        })
        assert.deepEqual(measured, { anchored: true, labels: [] }, name + ' cells at ' + width)
      }
      await page.screenshot({ path: join(screens, 'interrupted.png'), fullPage: true })
      throw error
    }
  } finally {
    await browser.close()
  }
}
main().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
