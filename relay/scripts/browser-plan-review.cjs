// Only for an empty, disposable ./demo --cloud ledger. No broker or external writes.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { createHash } = require('node:crypto')
const [origin, dir] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin) && dir)
fs.mkdirSync(dir)
const file = (name) => path.join(dir, name)
const checks = [],
  errors = [],
  writes = []
const check = (ok, name) => {
  assert(ok, name)
  checks.push(name)
}
const store = (n, data) => fs.writeFileSync(file(n), JSON.stringify(data, null, 2))
const sha = (b) => createHash('sha256').update(b).digest('hex')
async function trial(browser) {
  const ctx = await browser.newContext({
    acceptDownloads: true,
    serviceWorkers: 'block',
    reducedMotion: 'reduce',
    viewport: { width: 1440, height: 940 },
  })
  const p = await ctx.newPage()
  p.setDefaultTimeout(12500)
  p.on('pageerror', (e) => errors.push(e.message))
  let fault = '',
    taskPath = '',
    modeSample = false
  await ctx.route('**/*', async (route) => {
    const r = route.request(),
      u = new URL(r.url())
    if (u.origin !== origin) {
      errors.push('off-origin')
      return route.abort()
    }
    if (r.method() !== 'GET') {
      if (modeSample || fault) {
        errors.push('Unexpected write')
        return route.abort()
      }
      writes.push(u.pathname)
    }
    if (
      r.method() === 'GET' &&
      ((fault && u.pathname === taskPath) || (modeSample && u.pathname === '/api/workstreams'))
    ) {
      const response = await route.fetch(),
        json = await response.json()
      if (modeSample)
        json.order_agent = true // presentation fixture only. All mutations blocked.
      else {
        const v = json.versions.at(-1),
          result = v.report.branches[1].attempts.at(-1)
        if (fault === 'missing') result.checks = result.checks.filter((c) => c.input !== 'access')
        if (fault === 'unreadable') result.samples.second = 'broken'
        if (fault === 'no-attempt') v.report.branches[1].attempts = []
        if (fault === 'selection') v.selection.sha256 = '0'.repeat(64)
      }
      return route.fulfill({ response, json })
    }
    return route.continue()
  })
  const role = (name, role = 'button') => p.getByRole(role, { name, exact: true })
  const click = (name, kind) => role(name, kind).click()
  const wait = (name, kind) => role(name, kind).waitFor()
  async function shots(label, el, top = true) {
    for (const width of [390, 320, 1440]) {
      await p.setViewportSize({ width, height: width === 1440 ? 960 : 844 })
      await p.evaluate(() => document.fonts.ready)
      if (el)
        await p
          .locator(el)
          .first()
          .evaluate((node) => node.scrollIntoView({ block: 'start' }))
      else if (top) await p.evaluate(() => scrollTo(0, 0))
      await p.waitForTimeout(150)
      check(
        await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        label + ' fits ' + width,
      )
      await p.screenshot({ path: file(label + '-' + width + '.png'), animations: 'disabled' })
    }
  }
  const get = async () => {
    const r = await p.request.get(origin + taskPath, {
      headers: { 'X-Relay-Profile': 'atlas-owner' },
    })
    assert(r.ok())
    return r.json()
  }
  const save = async (el, name) => {
    const [download] = await Promise.all([p.waitForEvent('download'), el.click()])
    await download.saveAs(file(name))
    return fs.readFileSync(file(name))
  }
  try {
    await p.goto(origin)
    await click('Open projects', 'link')
    await click('Create order task', 'link')
    await wait('Save spec')
    await p.getByRole('radio', { name: /Decide later/ }).check()
    if (await role('Save spec').isDisabled()) {
      await click('Connect compute')
      await click('Inspect Atlas Linux')
      await p.getByLabel('Select atlas-linux-1').click()
      await p.getByLabel('Allow simulated dispatch').click()
      await click('Link compute')
      await p.getByRole('dialog').waitFor({ state: 'hidden' })
    }
    await role('Save spec').and(p.locator(':enabled')).waitFor()
    await shots('01-create')
    await click('Save spec')
    await wait('Answer question')
    const url = p.url(),
      id = url.split('/').pop()
    assert(/^ws_[a-f0-9]{32}$/.test(id))
    taskPath = '/api/workstreams/' + id
    check(!(await role('Approve spec').count()), 'Unanswered plan cannot be approved')
    await click('Home', 'link')
    const target = (n) => p.locator('.wi-row[href="#/tasks/' + id + '?v=' + n + '"]')
    await target(1).waitFor()
    check(
      (await target(1).count()) === 1 &&
        (await target(1).innerText()).includes('Which shipped orders'),
      'One actionable question',
    )
    check(
      !(await p.locator('body').innerText()).includes('0 awaiting approval'),
      'No conflicting approval count',
    )
    await shots('02-home')
    await click('Reviews', 'link')
    await target(1).waitFor()
    check((await target(1).count()) === 1, 'Reviews lists question once')
    await click('Tasks', 'link')
    await p.locator('.taskTile[href="#/tasks/' + id + '"]').waitFor()
    check((await p.locator('.wi-count').innerText()) === '1 needs review', 'Same decision on board')
    await click('List')
    await p.locator('.wi-row[href="#/tasks/' + id + '"]').waitFor()
    await click('Home', 'link')
    await target(1).focus()
    await p.keyboard.press('Enter')
    await wait('Answer question')
    await p.reload()
    await wait('Answer question')
    const pinned = p.url()
    await shots('03-answer')
    await click('Answer question')
    check(await role('Save new version').isDisabled(), 'No empty revision')
    await p.getByRole('radio', { name: /All matching orders/ }).check()
    await p
      .getByLabel('Reason for the change')
      .fill('Accounting reconciles all shipped orders in a single file.')
    await click('Save new version')
    await wait('Approve spec')
    check((await get()).versions[1].guidance.answer === 'matching', 'Answer persisted as v2')
    check(
      (await p.locator('.taskDelta').innerText()).includes('Changed'),
      'Changed scope is visible',
    )
    await p.goto(pinned)
    await wait('Open current plan · v2', 'link')
    check(!(await role('Approve spec').count()), 'Prior deep link read only')
    await click('Open current plan · v2', 'link')
    await click('Approve spec')
    await wait('Run candidates')
    check((await get()).versions[1].run_id === null, 'Approval did not dispatch')
    await click('Edit plan')
    await p.getByLabel('Require byte-identical').check()
    await p
      .getByLabel('Reason for the change')
      .fill('Avoid manual comparisons when finance exports from different pages.')
    await click('Save new version')
    await wait('Approve spec')
    const draft = (await get()).versions[2]
    check(
      !draft.approved_by && !draft.run_id && draft.guidance.consistent,
      'Fresh v3 approval required',
    )
    check(
      (await p.locator('.taskDelta').innerText()).includes('Added'),
      'New file equality rule shown',
    )
    await shots('04-revision')
    await click('Home', 'link')
    await target(3).waitFor()
    check((await target(3).innerText()).includes('Review spec'), 'v3 review action')
    await target(3).click()
    await click('Approve spec')
    await wait('Run candidates')
    await click('Run candidates')
    await wait('Select B for export')
    await p.reload()
    await wait('Select B for export')
    check(!(await role('Select A for export').count()), 'No failed result approval')
    const tested = await get(),
      v = tested.versions[2]
    store('before.json', tested)
    check(
      v.stage === 'tested' &&
        v.approved_by &&
        v.spent === 2 &&
        !v.selection &&
        tested.task.run_ids.length === 1,
      'One run and two evaluations before approval',
    )
    await click('Reviews', 'link')
    await target(3).waitFor()
    check((await target(3).innerText()).includes('Choose result'), 'Result in same review queue')
    await shots('05-reviews')
    await target(3).click()
    await wait('Select B for export')
    await shots('06-compare')
    await shots('07-table', '.ordGrid')
    await click('Inspect A · Export shipped orders')
    check(
      (await p.getByLabel('CSV sample', { exact: true }).inputValue()) === 'shipped',
      'Failure opens correct sample',
    )
    await p.locator('.proofRows [data-relevant=true]').first().waitFor()
    check(
      (await p.locator('.proofRows [data-relevant=true]').count()) === 2,
      'Missing and corresponding actual record highlighted',
    )
    await shots('08-files', '.ordReview [role=tablist]')
    const hashes = {}
    for (const key of ['shipped', 'second']) {
      await p.getByLabel('CSV sample', { exact: true }).selectOption(key)
      for (const [i, b] of v.report.branches.entries()) {
        const name = b.name + '-' + key + '.csv'
        const csv = await save(role('Save CSV', 'link').nth(i), name)
        check(
          csv.toString() === b.attempts.at(-1).samples[key],
          name + ' exactly matches recorded browser result',
        )
        hashes[name] = sha(csv)
      }
    }
    check(
      hashes['B-shipped.csv'] === hashes['B-second.csv'] &&
        hashes['A-shipped.csv'] !== hashes['A-second.csv'],
      'Required equality distinguishes candidates',
    )
    await click('Plan', 'tab')
    await click('File equality ↗')
    await p.locator('#order-check-consistency:focus').waitFor()
    check(
      (await p.locator('#order-check-consistency').innerText()).includes('Different bytes'),
      'Criterion links to exact observation',
    )
    for (const branch of ['A', 'B']) {
      await click('Inspect ' + branch + ' · Match both files')
      const proof = p.locator('.proofNotice')
      await proof.waitFor()
      const summary = await proof.innerText()
      check(
        !summary.includes('Unexpected') &&
          summary.includes(branch === 'B' ? 'Identical bytes' : 'Different bytes'),
        branch + ' shows the file-level decision',
      )
      const links = p.locator('.proofGrid a[download]')
      check((await links.count()) === 2, 'Two pages in the same branch')
      for (const [i, key] of ['shipped', 'second'].entries()) {
        const name = branch + '-' + key + '.csv'
        await p.locator('.fileHash').nth(i).getByText(hashes[name]).waitFor()
        check(
          sha(await save(links.nth(i), 'compared-' + name)) === hashes[name],
          'Same bytes for ' + name,
        )
      }
      await click('Back to check')
      await p.locator('#order-check-consistency:focus').waitFor()
    }
    await p.locator('#order-check-consistency:focus').waitFor()
    for (fault of ['missing', 'unreadable', 'no-attempt']) {
      await p.reload()
      await p.getByText(/Required evidence is incomplete/).waitFor()
      check(!(await role('Select B for export').count()), 'Browser response control locks ' + fault)
      check(
        (await p
          .locator('.ordGrid')
          .getByText(fault === 'unreadable' ? 'Unreadable' : 'Not run', { exact: true })
          .count()) > 0,
        'Correct label for ' + fault,
      )
      if (fault === 'unreadable') await shots('09-negative-control', '.ordGrid')
    }
    fault = ''
    await p.reload()
    await wait('Select B for export')
    await click('Select B for export')
    await wait('Download PR draft')
    const archive = await save(role('Download PR draft'), 'review.zip')
    const after = await get()
    store('after.json', after)
    check(
      after.versions.at(-1).selection.sha256 === v.report.branches[1].attempts.at(-1).sha256,
      'Selected exact verified B digest',
    )
    await shots('10-export')
    fault = 'selection'
    await p.reload()
    await p.getByText('Result needs investigation').waitFor()
    check(!(await role('Download PR draft').count()), 'No export with misbound source')
    fault = ''
    await p.goto(url.replace('#/tasks/', '#/projects/workstreams/'))
    await wait('Download PR draft')
    await click('Revise spec')
    await p.getByRole('radio', { name: /Current page only/ }).check()
    await click('Save new version')
    await wait('Approve spec')
    const delta = await p.locator('.taskDelta').innerText()
    check(
      delta.includes('Removed') && delta.includes('Changed'),
      'v4 removes extra check and changes scope',
    )
    await shots('11-removal')
    await click('Home', 'link')
    await target(4).waitFor()
    await p.goBack()
    await wait('Approve spec')
    check((await get()).versions.length === 4, 'Back retains revisions')
    modeSample = true
    await p.goto(url.split('#')[0] + '#/tasks/new/orders')
    await wait('Live coding agent')
    const agent = role('Live coding agent')
    await agent.click()
    await p.mouse.move(1, 1)
    const contrast = async (label) => {
      await p.waitForTimeout(250)
      const rec = await agent.evaluate((el) => {
        const lum = (s) =>
          s
            .match(/\d+/g)
            .slice(0, 3)
            .map((c) => Number(c) / 255)
            .map((n) => (n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4))
            .reduce((s, n, i) => s + n * [0.2126, 0.7152, 0.0722][i], 0)
        const cs = getComputedStyle(el),
          fg = lum(cs.color),
          bg = lum(cs.backgroundColor)
        return {
          color: cs.color,
          bg: cs.backgroundColor,
          outline: cs.outline,
          focused: el.matches(':focus-visible'),
          hover: el.matches(':hover'),
          ratio: (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05),
        }
      })
      check(rec.ratio >= 4.5, label + ' 4.5:1 minimum')
      return rec
    }
    const normal = await contrast('selected')
    await agent.hover()
    const hover = await contrast('selected hover')
    await p.keyboard.press('Shift+Tab')
    await p.keyboard.press('Tab')
    const both = await contrast('keyboard + hover')
    check(
      both.focused && both.hover && both.outline.includes('solid'),
      'Selected focus + hover outline',
    )
    await p.screenshot({ path: file('12-mode-style-fixture.png') })
    check(
      writes.filter((x) => x.endsWith('/run')).length === 1 &&
        writes.filter((x) => x.endsWith('/approve')).length === 2 &&
        writes.filter((x) => x.endsWith('/select')).length === 1,
      'Two plan approvals, one explicit run, one selection',
    )
    check(errors.length === 0, 'No errors or off-origin traffic')
    store('proof.json', {
      id,
      run: v.run_id,
      hashes,
      archive: sha(archive),
      contrast: { normal, hover, both },
      controls:
        'Simulated response faults. Only the Live toggle visibility was simulated for the contrast test. No model calls.',
    })
    console.log(checks.length, 'passed', id, v.run_id)
  } catch (e) {
    console.error(p.url(), checks.at(-1), errors)
    await p.screenshot({ path: file('failure.png') })
    throw e
  } finally {
    store('results.json', { checks, errors, writes })
    await ctx.close()
  }
}
;(async () => {
  const b = await chromium.launch({ channel: 'chrome' })
  try {
    await trial(b)
  } finally {
    await b.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
