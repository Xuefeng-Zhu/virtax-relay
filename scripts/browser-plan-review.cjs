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
    const project = role('Project', 'combobox'),
      requirement = role('Requirement', 'textbox'),
      create = role('Create task'),
      brief = 'Export shipped orders as CSV for finance.'
    const formFields = p
      .locator('form')
      .filter({ has: requirement })
      .locator('select:visible, textarea:visible, input:visible')
    await project.waitFor()
    check((await project.inputValue()) === 'orders', 'Order project selected from Projects')
    check((await formFields.count()) === 2, 'Only project and requirement are editable')
    check(await create.isDisabled(), 'Empty requirement cannot create a task')
    await requirement.fill(brief)
    await create.and(p.locator(':enabled')).waitFor()
    await shots('01-create')
    check(!writes.length, 'Choosing a project and typing make no changes')
    await create.click()
    await wait('Approve spec')
    const url = p.url(),
      id = url.split('/').pop()
    assert(/^ws_[a-f0-9]{32}$/.test(id))
    taskPath = '/api/workstreams/' + id
    const initial = await get(),
      first = initial.versions[0]
    check(
      initial.versions.length === 1 &&
        first.requirement === brief &&
        first.blueprint === 'orders' &&
        first.scope === 'matching' &&
        first.guidance.answer === 'matching' &&
        !first.repair &&
        first.pool_id === 'linux',
      'Requirement saved with matching scope and the default Linux computer',
    )
    check(
      first.stage === 'review' && !first.approved_by && !first.run_id && !initial.task.run_ids.length,
      'Creating a task leaves approval and execution pending',
    )
    await click('Edit plan')
    await p.getByRole('radio', { name: /Decide later/ }).check()
    await click('Save new version')
    await wait('Answer question')
    check(!(await role('Approve spec').count()), 'Unanswered plan cannot be approved')
    await click('Home', 'link')
    const target = (n) => p.locator('.wi-row[href="#/tasks/' + id + '?v=' + n + '"]')
    await target(2).waitFor()
    check(
      (await target(2).count()) === 1 &&
        (await target(2).innerText()).includes('Which shipped orders'),
      'One actionable question',
    )
    check(
      !(await p.locator('body').innerText()).includes('0 awaiting approval'),
      'No conflicting approval count',
    )
    await shots('02-home')
    await click('Reviews', 'link')
    await target(2).waitFor()
    check((await target(2).count()) === 1, 'Reviews lists question once')
    await click('Tasks', 'link')
    await p.locator('.taskTile[href="#/tasks/' + id + '"]').waitFor()
    check((await p.locator('.wi-count').innerText()) === '1 needs review', 'Same decision on board')
    await click('List')
    await p.locator('.wi-row[href="#/tasks/' + id + '"]').waitFor()
    await click('Home', 'link')
    await target(2).focus()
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
    check((await get()).versions[2].guidance.answer === 'matching', 'Answer persisted as v3')
    check(
      (await p.locator('.taskDelta').innerText()).includes('Changed'),
      'Changed scope is visible',
    )
    await p.goto(pinned)
    await wait('Open current plan · v3', 'link')
    check(!(await role('Approve spec').count()), 'Prior deep link read only')
    await click('Open current plan · v3', 'link')
    await click('Approve spec')
    await wait('Run candidates')
    check((await get()).versions[2].run_id === null, 'Approval did not dispatch')
    await click('Edit plan')
    await p.getByLabel('Require byte-identical').check()
    await p
      .getByLabel('Reason for the change')
      .fill('Avoid manual comparisons when finance exports from different pages.')
    await click('Save new version')
    await wait('Approve spec')
    const draft = (await get()).versions[3]
    check(
      !draft.approved_by && !draft.run_id && draft.guidance.consistent,
      'Fresh v4 approval required',
    )
    check(
      (await p.locator('.taskDelta').innerText()).includes('Added'),
      'New file equality rule shown',
    )
    await shots('04-revision')
    await click('Home', 'link')
    await target(4).waitFor()
    check((await target(4).innerText()).includes('Review spec'), 'v4 review action')
    await target(4).click()
    await click('Approve spec')
    await wait('Run candidates')
    await click('Run candidates')
    await role('Select B for export').waitFor({ timeout: 60000 })
    await p.reload()
    await wait('Select B for export')
    check(!(await role('Select A for export').count()), 'No failed result approval')
    const tested = await get(),
      v = tested.versions[3]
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
    await target(4).waitFor()
    check((await target(4).innerText()).includes('Choose result'), 'Result in same review queue')
    await shots('05-reviews')
    await target(4).click()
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
      'v5 removes extra check and changes scope',
    )
    await shots('11-removal')
    await click('Home', 'link')
    await target(5).waitFor()
    await p.goBack()
    await wait('Approve spec')
    const history = (await get()).versions
    check(
      history.length === 5 && history.every((version) => version.requirement === brief),
      'Back retains revisions and the original requirement',
    )
    modeSample = true
    await p.goto(url.split('#')[0] + '#/tasks/new/orders')
    await project.selectOption('orders_live')
    await requirement.fill(brief)
    await create.and(p.locator(':enabled')).waitFor()
    check(
      (await project.inputValue()) === 'orders_live' && (await formFields.count()) === 2,
      'Agent project is selectable with the same two fields',
    )
    await shots('12-agent-project')
    check(!errors.includes('Unexpected write'), 'Choosing the agent project starts no work')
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
      controls:
        'Simulated response faults. Agent availability simulated for project selection only. No model calls.',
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
