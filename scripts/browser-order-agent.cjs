// Private order broker only. No model calls in "prepare" or "review".
// "start" requires a separate interactive terminal grant and one explicit run.
// Never approve a patch or publish. Only the named synthetic app may be used.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict')
const [origin, target, phase] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin) && target)
assert(['prepare', 'start', 'review'].includes(phase))
if (phase === 'prepare') fs.mkdirSync(target)
const brief =
  'Reconcile shipments across every page. Export all matching orders with Order ID, Total, City and Customer in that order. Keep Chinese names and quotes intact.'
const file = (n) => path.join(target, n)
const checks = [],
  errors = [],
  writes = []
const ok = (value, name) => {
  assert(value, name)
  checks.push(name)
}
async function exercise(browser) {
  const ctx = await browser.newContext({
    acceptDownloads: true,
    reducedMotion: 'reduce',
    viewport: { width: 1440, height: 920 },
  })
  const p = await ctx.newPage()
  p.setDefaultTimeout(12000)
  p.on('pageerror', (e) => errors.push(e.message))
  p.on('response', (r) => {
    if (r.status() >= 400) errors.push(r.status() + ' ' + new URL(r.url()).pathname)
  })
  await ctx.route('**/*', (r) => {
    const u = new URL(r.request().url())
    if (u.origin !== origin) {
      errors.push('Outside localhost')
      return r.abort()
    }
    if (r.request().method() !== 'GET') {
      if (
        phase === 'review' ||
        u.pathname.endsWith('/select') ||
        (u.pathname.endsWith('/run') && phase !== 'start')
      ) {
        errors.push('Unauthorized action')
        return r.abort()
      }
      writes.push(u.pathname)
    }
    return r.continue()
  })
  const role = (name, kind = 'button') => p.getByRole(kind, { name, exact: true })
  const click = (name, kind) => role(name, kind).click()
  async function shots(label) {
    for (const width of [390, 320, 1440]) {
      await p.setViewportSize({ width, height: width === 1440 ? 920 : 844 })
      await p.evaluate(() => document.fonts.ready)
      await p.waitForTimeout(170)
      ok(
        await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        label + ' fits ' + width,
      )
      await p.screenshot({ path: file(label + '-' + width + '.png'), animations: 'disabled' })
    }
  }
  const get = async (id) => {
    const response = await p.request.get(origin + '/api/workstreams/' + id, {
      headers: { 'X-Relay-Profile': 'atlas-owner' },
    })
    assert(response.ok())
    return response.json()
  }
  async function save(element, name) {
    const [dl] = await Promise.all([p.waitForEvent('download'), element.click()])
    await dl.saveAs(file(name))
    return fs.readFileSync(file(name), 'utf8')
  }
  async function testPreview(b, expected) {
    await click('Preview ' + b)
    const f = p.frameLocator('iframe[title="Order app ' + b + '"]')
    await f.locator('#filter:enabled').waitFor()
    ok((await f.locator('tr[data-order]').count()) === 2, 'First page shows two orders ' + b)
    if (b === 'B') {
      for (const width of [320, 390]) {
        await p.setViewportSize({ width, height: 844 })
        ok(
          await f.locator('table').evaluate((t) => t.scrollWidth <= t.clientWidth + 1),
          'No clipped order details at ' + width,
        )
      }
      await shots('05-preview')
    }
    const csv = await save(f.locator('#export'), b + '-shipped.csv')
    ok(csv === expected.shipped, 'Same shipped CSV in preview and browser QA ' + b)
    await f.locator('#next').click()
    await f.locator('#filter:enabled').waitFor()
    ok(
      (await save(f.locator('#export'), b + '-page-2.csv')) === expected.second,
      'Actual page two ' + b,
    )
    await f.locator('#filter').selectOption('pending')
    const pending = await save(f.locator('#export'), b + '-pending.csv')
    ok(
      pending === expected.pending &&
        pending.includes('青松贸易') &&
        pending.includes('"Luna ""East"""'),
      'Unicode and quotes ' + b,
    )
    await f.locator('#filter').selectOption('cancelled')
    const empty = await save(f.locator('#export'), b + '-empty.csv')
    ok(empty === expected.empty && empty.trim().split('\n').length === 1, 'Empty headers ' + b)
    await f.locator('#role').selectOption('viewer')
    await f.locator('#filter:enabled').waitFor()
    ok(await f.locator('#export').isHidden(), 'Viewer cannot export ' + b)
    await click('Back to comparison')
    await p.getByRole('dialog').waitFor({ state: 'hidden' })
  }
  try {
    if (phase === 'prepare') {
      await p.goto(origin)
      await click('Open projects', 'link')
      await role('Create order task', 'link').waitFor()
      await shots('01-projects')
      await click('Create order task', 'link')
      const fixture = process.env.RELAY_OFFLINE_ORDER_TEST === '1'
      const project = role('Project', 'combobox'),
        requirement = role('Requirement', 'textbox')
      await project.selectOption('orders_live')
      await requirement.fill(brief)
      await role('Create task').and(p.locator(':enabled')).waitFor()
      await shots('02-create')
      await click('Create task')
      await role('Approve spec').waitFor()
      const url = p.url(),
        id = url.split('/').pop()
      ok(/^ws_[0-9a-f]{32}$/.test(id), 'One task ID')
      const initial = await get(id),
        first = initial.versions[0]
      ok(
        initial.versions.length === 1 &&
          first.blueprint === 'orders_live' &&
          first.brief === brief &&
          first.columns.join(',') === 'id,total,customer,city' &&
          first.pool_id === 'linux',
        'Request saved with default columns and Linux computer',
      )
      ok(
        first.stage === 'review' && !first.approved_by && !first.run_id && !initial.armed,
        'Creating the plan does not approve, authorize or execute it',
      )
      if (fixture) {
        const binding = p.getByRole('region', { name: 'Agent assignment' })
        await binding.getByText('Offline CLI fixture · No model calls').waitFor()
        ok((await binding.innerText()).includes('fixture-qa'), 'Offline QA fixture configured')
      }
      await click('Revise spec')
      await click('Move City up')
      ok(
        await p
          .locator('.aoContract')
          .innerText()
          .then((t) => t.includes('Order ID, Total, City, Customer')),
        'Custom column order',
      )
      await click('Save new version')
      await role('Approve spec').waitFor()
      await shots('03-approve')
      await click('Approve spec')
      const gate = p.locator('.aoGate code')
      await gate.waitFor()
      const command = await gate.textContent()
      const record = await get(id),
        v = record.versions.at(-1)
      ok(
        v.stage === 'approved' && !v.run_id && !record.armed && v.blueprint === 'orders_live',
        'No implicit execution',
      )
      ok(await role('Start agent run').isDisabled(), 'Terminal authorization required')
      ok(
        v.number === 2 &&
          v.digest !== first.digest &&
          v.brief === brief &&
          v.columns.join(',') === 'id,total,city,customer',
        'Exact approved request',
      )
      ok(command === 'authorize ' + id + ' ' + v.digest, 'Grant pinned to approved version')
      fs.writeFileSync(file('plan.json'), JSON.stringify({ url, id, command }, null, 2))
      await shots('04-gate')
      console.log(url, command)
    } else {
      const { url, id, command } = JSON.parse(fs.readFileSync(file('plan.json')))
      assert(
        new URL(url).origin === origin && /^ws_[0-9a-f]{32}$/.test(id) && url.endsWith('/' + id),
      )
      await p.goto(url)
      const version = async () => {
        const v = (await get(id)).versions.at(-1)
        assert.equal(v.brief, brief)
        assert.equal(command, 'authorize ' + id + ' ' + v.digest)
        return v
      }
      if (phase === 'start') {
        const v = await version()
        ok(
          !v.run_id && v.stage === 'approved' && (await get(id)).armed === true,
          'Explicit authorization present',
        )
        await role('Start agent run').and(p.locator(':enabled')).waitFor()
        await click('Start agent run')
        const until = Date.now() + 750000
        let n = 0
        while (Date.now() < until) {
          await p.waitForTimeout(1100)
          const current = await version()
          if (current.events.length !== n) {
            n = current.events.length
            const last = current.events.at(-1)
            console.log(current.stage, n, last.kind, last.step ?? '', last.verdict ?? '')
            if (current.stage === 'running')
              await p.screenshot({ path: file('progress-' + String(n).padStart(2, '0') + '.png') })
          }
          if (!['queued', 'running', 'approved'].includes(current.stage)) break
        }
        const fresh = await get(id)
        fs.writeFileSync(file('record.json'), JSON.stringify(fresh, null, 2))
        ok(fresh.versions.at(-1).stage === 'tested', 'Awaiting review')
        ok(writes.filter((path) => path.endsWith('/run')).length === 1, 'One start only')
      } else {
        await role('Approve patch for export').waitFor()
        await p.reload()
        await role('Preview B').waitFor()
        const v = await version()
        ok(v.stage === 'tested' && v.selection === null && v.run_id, 'Awaiting review after reload')
        ok(
          !(await role('Approve patch for export').isDisabled()) &&
            (await role('Approve patch for export').count()) === 1,
          'Only passing patch offered',
        )
        ok(!(await role('Download PR draft').count()), 'No draft yet')
        const [a, c] = v.report.branches.map((b) => b.attempts.at(-1))
        ok(
          !a.passed && c.passed && c.checks.every((r) => r.passed),
          'Failed baseline and passing fix',
        )
        ok(
          v.report.reviews[0].verdict.shortfall_cents === 5500 &&
            v.report.reviews.at(-1).verdict.decision === 'pass',
          'Independent reviews',
        )
        await shots('06-review')
        ok(
          (await p.locator('.aoImpact').innerText()).includes('$55.00 → $0.00'),
          'Reconciled shipment difference',
        )
        await role('Review', 'tab').focus()
        await p.keyboard.press('ArrowRight')
        await p.locator('.aoTrail').waitFor()
        ok(
          (await role('Agent activity', 'tab').getAttribute('aria-selected')) === 'true',
          'Keyboard enters QA history',
        )
        await click('Review', 'tab')
        for (const br of v.report.branches) await testPreview(br.name, br.attempts.at(-1).samples)
        await click('Agent activity', 'tab')
        await p.locator('.aoTrail summary').first().click()
        await p.locator('.aoTrail').evaluate((el) => el.scrollIntoView({ block: 'start' }))
        await shots('07-activity')
        for (const tab of ['CSV files', 'Changes', 'Plan', 'Runs']) {
          await click(tab, 'tab')
          await p
            .locator('.ordReview [role=tablist]')
            .evaluate((el) => el.scrollIntoView({ block: 'start' }))
          if (tab === 'CSV files') {
            for (const k of ['shipped', 'second', 'pending', 'empty', 'challenge']) {
              await p.getByLabel('CSV sample', { exact: true }).selectOption(k)
              for (const [i, attempt] of [a, c].entries()) {
                const name = (i === 0 ? 'A' : 'B') + '-actual-' + k + '.csv'
                const csv = await save(
                  p.getByRole('link', { name: 'Save CSV', exact: true }).nth(i),
                  name,
                )
                ok(csv === attempt.samples[k], name + ' byte-for-byte with QA')
              }
            }
            await p.getByLabel('CSV sample', { exact: true }).selectOption('shipped')
          }
          if (tab === 'Runs') {
            ok(
              await p
                .locator('.wsPath')
                .innerText()
                .then(
                  (t) =>
                    t.includes('The first patch passed') ===
                    (v.report.branches[1].attempts.length === 1),
                ),
              'Repair history matches actual attempts',
            )
          }
          await shots('08-' + tab.replace(' ', '-'))
        }
        for (const [path, profile, expected] of [
          ['/draft?version=' + v.number, 'atlas-owner', 409],
          ['', 'cedar-owner', 404],
        ]) {
          const resp = await p.request.get(origin + '/api/workstreams/' + id + path, {
            headers: { 'X-Relay-Profile': profile },
          })
          ok(resp.status() === expected, 'Protected ' + profile + ' ' + expected)
        }
        await p.goto(url.split('#')[0] + '#/approvals')
        const reviewLink = p
          .locator('a[href="#/tasks/' + id + '"]')
          .filter({ hasText: 'Reconcile filtered shipments' })
          .first()
        await reviewLink.waitFor()
        await p.evaluate(() => window.scrollTo(0, 0))
        await shots('09-inbox')
        await reviewLink.click()
        await role('Approve patch for export').waitFor()
        ok(p.url() === url, 'Inbox links to same task')
        ok((await version()).selection === null && !writes.length, 'Read-only inspection')
      }
    }
    assert.deepEqual(errors, [])
    console.log(checks.length + ' ' + phase + ' checks passed')
  } catch (e) {
    console.error(p.url(), checks.at(-1), errors)
    await p.screenshot({ path: file(phase + '-failure.png') })
    throw e
  } finally {
    fs.writeFileSync(
      file(phase + '-result.json'),
      JSON.stringify({ checks, errors, writes }, null, 2),
    )
    await ctx.close()
  }
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    await exercise(browser)
  } finally {
    await browser.close()
  }
})().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
