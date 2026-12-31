// Private GitHub form broker. Only "start" can dispatch the exact public
// example below and only once after an interactive, digest-bound grant.
// No final patch approvals or external writes in any phase.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict')
const [origin, target, phase] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin) && target)
assert(['prepare', 'start', 'review', 'browse'].includes(phase))
if (phase === 'prepare' || phase === 'browse') fs.mkdirSync(target)
const brief =
  'Make the callback number mandatory for US customers. Accept digits only. Reject incomplete and overlong numbers, spaces and punctuation.'
const commit = '1ebc4f8f3b6194335df237a2a7837955a5a4a9aa'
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
        (phase === 'browse' && !u.pathname.startsWith('/api/repository/github/')) ||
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
      if (label === '02-pin') {
        const box = await p.locator('.gfCheck').boundingBox()
        ok(
          box.height <= 90 && (await p.locator('.gfCheck input').boundingBox()).width <= 24,
          'Readable import consent ' + width,
        )
      }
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
  try {
    if (phase === 'prepare' || phase === 'browse') {
      await p.goto(origin)
      await click('Open projects', 'link')
      await role('New GitHub task', 'link').waitFor()
      await shots('01-projects')
      await click('New GitHub task', 'link')
      await p.locator('.gfPicker').waitFor()
      if (await role('Show my repositories').isVisible()) {
        await click('Show my repositories')
        await p.locator('.ghp-list').waitFor({ timeout: 25000 })
        ok((await p.locator('.ghp-repo').count()) > 0, 'Signed-in public listing')
        await click('Public URL')
      }
      await click('Try Clean Blog')
      await click('Find branches')
      await role('Review revision').waitFor({ timeout: 30000 })
      await click('Review revision')
      await p.getByLabel('GitHub file').selectOption('dist/contact.html', { timeout: 30000 })
      ok(await role('Import form').isDisabled(), 'Import requires opt-in')
      await p.getByLabel('Save this public file', { exact: false }).check()
      await shots('02-pin')
      await click('Import form')
      await p.getByLabel('Field to change').waitFor({ timeout: 30000 })
      await p.getByLabel('Field to change').selectOption('phone')
      await p.getByLabel('What should change?').fill(brief)
      if (phase === 'browse') {
        await role('Create task').and(p.locator(':enabled')).waitFor()
        const input = p.getByLabel('What should change?')
        const edit = 'Require ten or eleven digits in the callback number.'
        await input.fill(edit)
        const refresh = p.waitForResponse((r) => new URL(r.url()).pathname === '/api/workstreams')
        await p.evaluate(() => window.dispatchEvent(new Event('focus')))
        await refresh
        await p.waitForTimeout(400)
        ok((await input.inputValue()) === edit, 'Local edits survive workspace focus refresh')
        await p.getByLabel('Example 8', { exact: true }).fill('2065550123')
        ok(await role('Create task').isDisabled(), 'Duplicate examples blocked')
        await p.getByLabel('Example 8', { exact: true }).fill('206 555 0123')
        await shots('03-create')
        ok(
          writes.every((u) => u.startsWith('/api/repository/github/')),
          'No model, task or dispatch writes',
        )
        assert.deepEqual(errors, [])
        console.log(checks.length + ' browse checks passed')
        return
      }
      if (await role('Connect compute').isVisible()) {
        ok(await role('Create task').isDisabled(), 'Grant required')
        await click('Connect compute')
        await click('Inspect Atlas Linux')
        await p.getByLabel('Select atlas-linux-1').click()
        ok(await role('Link compute').isDisabled(), 'Explicit node consent')
        await p.getByLabel('Allow simulated dispatch').click()
        await click('Link compute')
        await p.getByRole('dialog').waitFor({ state: 'hidden' })
      }
      await role('Create task').and(p.locator(':enabled')).waitFor()
      await shots('03-create')
      await click('Create task')
      await role('Approve plan').waitFor()
      const url = p.url(),
        id = url.split('/').pop()
      ok(/^ws_[0-9a-f]{32}$/.test(id), 'Stable task identity')
      const before = (await get(id)).versions[0]
      ok(
        before.snapshot.repo === 'StartBootstrap/startbootstrap-clean-blog' &&
          before.snapshot.path === 'dist/contact.html' &&
          before.snapshot.revision === commit &&
          before.snapshot.sha256 ===
            '02784423b73d7d6fcf017b7fe8a043f2920ea9489b1283b71dca410be22517dc',
        'Exact public document',
      )
      ok(
        before.brief === brief && before.field_id === 'phone' && before.examples.length === 8,
        'Plan matches form',
      )
      await shots('04-plan')
      await click('Approve plan')
      const gate = p.locator('.aoGate code')
      await gate.waitFor()
      const command = await gate.textContent()
      const record = await get(id),
        v = record.versions[0]
      ok(
        v.stage === 'approved' && !v.run_id && !record.armed && v.blueprint === 'github_form',
        'No implicit execution',
      )
      ok(await role('Start agent run').isDisabled(), 'Terminal authorization required')
      ok(v.brief === brief && v.digest === before.digest, 'Exact reviewed change')
      ok(command === 'authorize ' + id + ' ' + v.digest, 'Grant pinned to approved version')
      fs.writeFileSync(file('plan.json'), JSON.stringify({ url, id, command }, null, 2))
      await shots('05-gate')
      console.log(url, command)
    } else {
      const { url, id, command } = JSON.parse(fs.readFileSync(file('plan.json')))
      assert(
        new URL(url).origin === origin && /^ws_[0-9a-f]{32}$/.test(id) && url.endsWith('/' + id),
      )
      await p.goto(url)
      const version = async () => {
        const v = (await get(id)).versions[0]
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
        ok(fresh.versions[0].stage === 'tested', 'Awaiting review')
        ok(writes.filter((path) => path.endsWith('/run')).length === 1, 'One start only')
      } else {
        await role('Approve patch for export').waitFor()
        await p.reload()
        await role('Approve patch for export').waitFor()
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

        ok(v.report.reviews.at(-1).verdict.decision === 'pass', 'QA confirms exact browser results')
        if (v.report.branches[1].attempts.length === 2) {
          ok(
            !v.report.branches[1].attempts[0].passed &&
              v.events.some(
                (e) => e.kind === 'agent_intent' && e.step === 'B2' && e.feedback.length,
              ),
            'B1 failure sent to B2',
          )
        }
        await shots('06-review')
        await p.locator('.gfMatrix').evaluate((el) => el.scrollIntoView({ block: 'start' }))
        await shots('07-results')
        const sample = p.getByLabel('Try another value')
        for (const test of ['2065550123', '12065550123', '206 555 0123', '92065550123']) {
          await sample.fill(test)
          ok(
            (await p.locator('.gfTrial output').innerText()).includes(
              'Latest · ' + (test.includes(' ') ? 'Block' : 'Allow'),
            ),
            'Local preview ' + test,
          )
        }
        await sample.clear()
        await p.getByText('View full Git diff').click()
        await p.locator('.gfChange').evaluate((el) => el.scrollIntoView({ block: 'start' }))
        ok(
          (await p.locator('.gfChange pre').textContent()).includes(c.proposal.html),
          'Diff contains proposed code',
        )
        await shots('08-change')
        for (const [path, profile, expected] of [
          ['/draft?version=1', 'atlas-owner', 409],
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
          .filter({ hasText: 'Validate phone' })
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
    if (!(await p.locator('.ghp-repo').count()))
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
