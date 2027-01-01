// Use only on an empty disposable ./demo --cloud ledger. No model or off-host requests.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict'),
  fs = require('fs'),
  path = require('path'),
  crypto = require('crypto')
const [origin, dir] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:[0-9]{4,5}$/.test(origin) && dir)
fs.mkdirSync(dir)
const out = (name) => path.join(dir, name)
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  const ctx = await browser.newContext({
    acceptDownloads: true,
    serviceWorkers: 'block',
    reducedMotion: 'reduce',
  })
  const p = await ctx.newPage(),
    events = [],
    problems = [],
    checks = []
  p.setDefaultTimeout(11000)
  const role = (name, role = 'button') => p.getByRole(role, { name, exact: true })
  const click = (name, r) => role(name, r).click()
  const check = (ok, n) => {
    assert(ok, n)
    checks.push(n)
  }
  const wait = (ms) => new Promise((r) => setTimeout(r, ms))
  const size = (width) => ({ width, height: width < 500 ? 844 : 950 })
  const shot = async (name, width = 1440, selector = null) => {
    await p.setViewportSize(size(width))
    await p.evaluate(() => document.fonts.ready)
    if (selector)
      await p
        .locator(selector)
        .first()
        .evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().top - 124))
    else await p.evaluate(() => window.scrollTo(0, 0))
    await wait(230)
    const excess = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    console.log(name, width, 'overflow', excess)
    await p.screenshot({ path: out(name + '-' + width + '.png') })
    check(excess <= 0, name + ' fits ' + width)
  }
  await ctx.route('**/*', (route) => {
    const req = route.request(),
      u = new URL(req.url())
    if (
      u.origin !== origin ||
      (req.method() !== 'GET' &&
        !(
          req.method() === 'POST' &&
          /^\/api\/(?:workspace\/compute|workstreams(?:\/ws_[0-9a-f]{32}\/(?:approve|run|revise|select))?)$/.test(
            u.pathname,
          ) &&
          req.headers()['x-relay-profile'] === 'atlas-owner'
        ))
    ) {
      problems.push('Blocked unexpected request')
      return route.abort()
    }
    return route.continue()
  })
  p.on('pageerror', (e) => problems.push(e.message))
  p.on('response', (r) => {
    if (r.request().method() === 'POST' || !r.ok())
      events.push([r.status(), new URL(r.url()).pathname])
  })
  try {
    await p.setViewportSize(size(1440))
    await p.goto(origin)
    await shot('00-landing')
    await shot('00-landing', 390)
    await shot('00-landing', 320)
    check(
      await p
        .locator('.lpBar .lpWorkspaces,.lpActions a')
        .evaluateAll(
          (nodes) =>
            nodes.length === 3 &&
            nodes.every(
              (node) =>
                node.scrollWidth <= node.clientWidth && node.getBoundingClientRect().height <= 50,
            ),
        ),
      'Small-screen entry actions fit on a single line',
    )
    await p.setViewportSize(size(1440))
    await click('Open projects', 'link')
    await role('New task', 'link').waitFor()
    await shot('01-projects')
    await shot('01-projects', 390)
    await shot('01-projects', 320)
    await p.setViewportSize(size(1440))
    check(
      !(await p.locator('#fx-form').isVisible()),
      'File exercise is separate from the PR workflow',
    )
    await role('New task', 'link').focus()
    await p.keyboard.press('Enter')
    const project = role('Project', 'combobox')
    const brief = role('Requirement', 'textbox')
    const requirement = 'Parse fortnight units as 14 days, including the ftn alias.'
    await role('Create task').waitFor()
    check(
      (await project.inputValue()) === 'ms' &&
        (await brief.inputValue()) === '' &&
        (await p.locator('form :is(select,textarea,input)').count()) === 2,
      'New task asks only for project and requirement',
    )
    check(await role('Create task').isDisabled(), 'Empty requirement blocks creation')
    await shot('02-brief')
    await shot('02-brief', 390)
    await shot('02-brief', 320)
    await p.setViewportSize(size(1440))
    await brief.fill('   ')
    check(await role('Create task').isDisabled(), 'Whitespace cannot create a task')
    await brief.fill(requirement)
    await role('Create task').and(p.locator(':enabled')).waitFor()
    await shot('03-create')
    check(!events.length, 'Editing the requirement has no side effects')
    const created = p.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().endsWith('/api/workstreams'),
    )
    await click('Create task')
    await role('Approve spec').waitFor()
    const initial = await (await created).json()
    const spec = initial.versions[0]
    check(
      initial.title === requirement &&
        spec.requirement === requirement &&
        spec.repair === true &&
        spec.pool_id === 'linux' &&
        spec.pool_generation === 1,
      'Saved requirement and default repair on simulated Linux',
    )
    check(
      events.map((e) => e[1]).join(',') === '/api/workspace/compute,/api/workstreams' &&
        spec.stage === 'review' &&
        !spec.approved_by &&
        !spec.run_id,
      'First create links once, without approval or dispatch',
    )
    await click('Revise spec')
    await p.waitForFunction(() => document.querySelector('#ws-pool')?.value === 'linux:1')
    const pinned = p.locator('#ws-input-2')
    check(
      (await pinned.inputValue()) === '2ftn' &&
        !(await pinned.isEditable()) &&
        !(await p.locator('#ws-expected-2').isEditable()),
      'Required replay case stays locked',
    )
    const input = p.locator('#ws-input-0')
    await input.fill('-0.5FN')
    check(
      (await role('Save new version').isDisabled()) &&
        (await p.getByText('Each input must be unique.').count()) === 2,
      'Reject case-insensitive duplicates before sending',
    )
    await input.fill('3 weeks')
    check(await role('Save new version').isDisabled(), 'Reject unsupported units before sending')
    await input.fill('2 fortnights')
    await shot('03-ready')
    await shot('03-ready', 390, '.wsContext')
    await p.setViewportSize(size(1440))
    await p.locator('.wsCheck input').uncheck()
    await click('Save new version')
    await role('Approve spec').waitFor()
    const url = p.url()
    const id = url.split('/').pop()
    check(/^ws_[0-9a-f]{32}$/.test(id), 'Deep link created')
    check(url.endsWith('#/tasks/' + id), 'Stable canonical task link')
    await click('Tasks', 'link')
    const tile = p.locator('.taskTile[href="#/tasks/' + id + '"]')
    await tile.waitFor()
    check((await tile.innerText()).includes(requirement), 'Task board uses the requirement as title')
    check(
      (await p.locator('[data-lane="planning"] .taskTile').count()) === 1,
      'Planning requires explicit approval',
    )
    check((await p.locator('.taskBoard section').count()) === 6, 'Six lanes no simulated progress')
    await shot('04-board')
    await tile.focus()
    await p.keyboard.press('Enter')
    await role('Approve spec').waitFor()
    await p.reload()
    await role('Approve spec').waitFor()
    await shot('04-review')
    await shot('04-review', 390)
    await click('Approve spec')
    await role('Run candidates').waitFor()
    check(!events.some((e) => e[1].endsWith('/run')), 'No automatic execution after approval')
    await shot('04-approved')
    check(
      (await p.locator('[aria-current=step]').innerText()).includes('Run'),
      'Approval advances to run',
    )
    const queued = p.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().endsWith('/run'),
    )
    await click('Run candidates')
    const ack = await queued
    const accepted = await ack.json()
    const first = accepted.versions.at(-1)
    check(
      first.number === 2 && first.requirement === requirement && !first.repair,
      'Revision preserves the requirement and turns off repair',
    )
    check(
      accepted.task.id === id &&
        accepted.task.lane === 'backlog' &&
        accepted.task.run_ids[0] === first.run_id,
      'Backlog is backed by queued attempt',
    )
    check(
      ack.status() === 202 &&
        first.stage === 'queued' &&
        first.run_id === first.execution.run_id &&
        !first.report,
      'Server acknowledges durable intent before evaluation',
    )
    await p.locator('.wsError').waitFor()
    check((await role('Download PR draft').count()) === 0, 'All failures block download')
    check((await p.locator('.wsAttempt').count()) === 2, 'No repair when disallowed')
    await shot('05-blocked')
    check(
      !(await p.getByRole('button', { name: /^Select [AB] for export/ }).count()),
      'No failed candidate is selectable',
    )
    await click('Tasks', 'link')
    await p.locator('[data-lane="review"] .taskTile').waitFor()
    check((await tile.innerText()).includes('Revision needed'), 'Failed task needs revision')
    await tile.click()
    await click('Revise spec')
    await p.locator('.wsCheck input').check()
    await p.locator('#ws-input-0').fill('3 fortnights')
    await p.locator('#ws-expected-0').fill('3628800000')
    await click('Save new version')
    await role('Approve spec').waitFor()
    check((await role('Run candidates').count()) === 0, 'New revision needs approval')
    await shot('06-revision', 320)
    await shot('06-revision')
    await click('Approve spec')
    const second = p.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().endsWith('/run'),
    )
    await click('Run candidates')
    const response = await second
    const revised = await response.json()
    const next = revised.versions.at(-1)
    check(
      next.number === 3 && next.requirement === requirement && next.repair,
      'Third version preserves the requirement and restores repair',
    )
    check(
      revised.task.id === id &&
        revised.task.run_ids.join(',') === first.run_id + ',' + next.run_id &&
        revised.task.delivery === 'none',
      'Revised task retains both runs without automatic selection',
    )
    const runId = next.run_id
    check(
      response.status() === 202 &&
        next.stage === 'queued' &&
        /^wr_[a-f0-9]{32}$/.test(runId) &&
        first.run_id !== runId,
      'Revision is independently queued',
    )
    await p.getByText('Run queued', { exact: true }).waitFor()
    await shot('06-queued', 1440)
    await p.reload()
    const select = role('Select B for export')
    await select.waitFor()
    check(
      !(await role('Select A for export').count()),
      'Failed branch has no selection',
    )
    check((await role('Download PR draft').count()) === 0, 'Tested needs selection')
    check(
      (await p.locator('[aria-current=step]').innerText()).includes('Compare'),
      'Compare follows evaluation',
    )
    await shot('07-compare', 1440)
    const table = p.getByRole('region', { name: 'Acceptance checks table' })
    check((await table.locator('tbody tr').count()) === 3, 'Requested cases first')
    await click('View all 56')
    check((await table.locator('tbody tr').count()) === 56, 'All checks are inspectable')
    await click('Show examples only')
    const tab = role('Review', 'tab')
    await tab.focus()
    await p.keyboard.press('ArrowRight')
    await p.locator('.rdChangeDiff').first().waitFor()
    check((await p.locator('.rdChangeDiff').count()) === 3, 'Changes includes failed attempts')
    await p.keyboard.press('ArrowRight')
    await p.locator('.taskPlan').waitFor()
    check(
      (await p.locator('.taskPlan').innerText()).includes('3 fortnights') &&
        (await p.locator('.taskPlan').innerText()).includes(next.digest.slice(0, 12)),
      'Plan shows exact reviewed revision',
    )
    await shot('07-plan')
    await role('Plan', 'tab').focus()
    await p.keyboard.press('ArrowRight')
    await p.locator('.taskRuns').waitFor()
    const previous = p.locator('.taskRuns section[data-version="2"]')
    check(
      (await previous.getAttribute('data-run-id')) === first.run_id &&
        (await previous.innerText()).includes('No passing result'),
      'Failed run retained with original ID',
    )
    check(
      (await p.locator('.taskRuns section[data-version="3"]').innerText()).includes('B2 · 56/56'),
      'Runs shows exact passing repair',
    )
    await shot('07-runs')
    await shot('07-runs', 390)
    await shot('07-runs', 320)
    await role('Verification', 'tab').click()
    await p.locator('.taskVerification .wsAttempt').first().waitFor()
    check(
      (await p.locator('.taskVerification .wsAttempt').count()) === 3,
      'Verification retains every attempt',
    )
    await shot('07-verification', 320)
    await p.setViewportSize(size(1440))
    await role('Verification', 'tab').focus()
    await p.keyboard.press('ArrowRight')
    await p.locator('.wsTimeline').waitFor()
    const runView = p.locator('.rxActivity details.exDetails')
    check((await runView.getAttribute('data-run-id')) === runId, 'Exact run after refresh')
    await runView.locator('summary').click()
    const details = await runView.innerText()
    check(
      details.includes(runId) &&
        details.includes('B2') &&
        details.includes('A1') &&
        details.includes('B1') &&
        details.includes('48/56 passed') &&
        details.includes('56/56 passed') &&
        details.includes('no VM snapshot'),
      'Execution details retain exact failures and distinguish process forks',
    )
    await shot('07-execution', 1440, '.exDetails')
    await shot('07-execution', 320, '.exDetails')
    await p.setViewportSize(size(1440))
    await role('Activity', 'tab').focus()
    await p.keyboard.press('Home')
    await table.waitFor()
    await click('Search reviews')
    const search = p.getByRole('searchbox', { name: 'Search reviews' })
    await search.fill('absent-item')
    await p.getByText('No matching reviews.').waitFor()
    await search.press('Escape')
    check((await p.locator('.rdReviewTitle').count()) >= 1, 'Escape clears filter')
    await shot('07-compare', 390)
    await click('Open workspace navigation')
    await role('Reviews', 'link').waitFor()
    await p.keyboard.press('Escape')
    check(
      await role('Open workspace navigation').evaluate((el) => el === document.activeElement),
      'Escape restores mobile menu focus',
    )
    await shot('07-compare', 320)
    await p.setViewportSize(size(1440))
    for (const profile of ['atlas-operator', 'atlas-viewer']) {
      await p.goto(url.replace('atlas-owner', profile))
      await select.waitFor()
      check(await select.isDisabled(), profile + ' cannot select a workstream result')
    }
    await p.goto(url.replace('atlas-owner', 'cedar-owner').replace('#/tasks/' + id, '#/approvals'))
    await p.getByText('Nothing waiting for review').waitFor()
    check(!(await p.locator('a[href="#/tasks/' + id + '"]').count()), 'Cedar inbox excludes Atlas')
    await p.goto(url)
    await select.waitFor()
    await p.locator('.rdHistory > summary').click()
    await p.locator('.wsProof summary').first().click()
    await shot('08-fork', 1440, '.wsProof')
    await p.locator('.wsAttempt > summary').nth(1).click()
    await shot('09-failure', 1440, '.wsAttempt >> nth=1')
    await p.locator('.wsAttempt > summary').nth(1).click()
    await p.locator('.wsAttempt > summary').nth(2).click()
    await p.locator('.wsDiff summary').nth(2).click()
    await shot('10-patch', 1440, '.wsDiff >> nth=2')
    await select.click()
    await p.waitForFunction(
      () =>
        !!document.querySelector('.rxDownload button:not(:disabled)') &&
        document.querySelector('.rxDownload').innerText.includes('Selected'),
    )
    check(
      (await p.locator('[aria-current=step]').innerText()).includes('Export'),
      'Export follows selection',
    )
    await shot('11-selected')
    check(
      (await p.locator('.rdDigest').innerText()).includes('B2') &&
        (await p.locator('.rdVerdict').innerText()).includes('PR.md'),
      'Selected attempt and local ZIP contents visible',
    )
    await shot('11-selected', 390)
    const dl = async (name) => {
      const d = p.waitForEvent('download')
      await click('Download PR draft')
      await (await d).saveAs(out(name))
    }
    await dl('draft.zip')
    await p.getByText('Download requested · local ZIP', { exact: true }).waitFor()
    check(true, 'Download request is local to this visit')
    await p.reload()
    await role('Download PR draft').waitFor()
    await p.locator('.rdHistory > summary').click()
    const graph = await p.locator('.wsPath').innerText()
    check(
      graph.includes('3 / 3 evaluations') &&
        graph.match(/48\/56 checks/g)?.length === 2 &&
        graph.includes('56/56 checks'),
      'DAG shows actual checks and budget',
    )
    const path = p.locator('.wsPath')
    check((await path.locator('.wsPath-failed').count()) === 2, 'Failed attempts stay visible')
    check(
      (await path.getByRole('group', { name: 'Draft', exact: true }).innerText())
        .toLowerCase()
        .includes('ready'),
      'Draft is ready for download',
    )
    const repair = path.getByRole('group', { name: 'B2', exact: true })
    // Navigate as a keyboard user. Let scrolling settle before entering B2.
    await path.getByRole('group', { name: 'B1', exact: true }).focus()
    await repair.scrollIntoViewIfNeeded()
    await p.keyboard.press('Tab')
    await p.getByRole('tooltip', { name: 'Requires B1', exact: true }).waitFor()
    check(
      await repair.evaluate((el) => document.activeElement === el),
      'Keyboard can inspect repair dependencies',
    )
    await p.screenshot({ path: out('13-dependency-390.png') })
    await p.keyboard.press('Escape')
    await shot('13-path', 1440, '.wsPath')
    await shot('13-path', 390, '.wsPath')
    await dl('reload.zip')
    check(
      fs.readFileSync(out('draft.zip')).equals(fs.readFileSync(out('reload.zip'))),
      'Identical archive after reload',
    )
    await p.setViewportSize(size(1440))
    await p.locator('.wsHistory > summary').click()
    await p.locator('.wsVersion summary').first().click()
    await shot('12-history', 1440, '.wsHistory')
    const marker = await p.locator('.wsHistory .wsAttempt').count()
    check(marker === 2, 'Both failed attempts retained in history')
    for (const tab of ['Tasks', 'Reviews', 'Compute']) {
      await click(tab, 'link')
      const listing = p.locator('.wi-section')
      await listing.waitFor()
      const expected = {
        Tasks: 'Project tasks',
        Reviews: 'Spec & result reviews',
        Compute: 'Task grants',
      }
      check(
        (await listing.getAttribute('aria-label')) === expected[tab],
        tab + ' index shows tasks',
      )
      if (tab === 'Reviews') {
        check(
          (await p.getByText('Nothing waiting for review').count()) === 0 &&
            (await listing.innerText()).toLowerCase().includes('completed reviews'),
          'Completed results do not show an empty inbox',
        )
      }
      const jumpReady = listing.locator('a[href="#/tasks/' + id + '"]').first()
      await jumpReady.waitFor()
      await shot('14-' + tab.toLowerCase())
      if (tab === 'Tasks') {
        check(
          (await p.locator('[data-lane="done"] .taskTile').count()) === 1 &&
            (await tile.innerText()).includes('2 runs · Draft ready'),
          'Done is local draft readiness only',
        )
        await shot('14-board', 390)
        await shot('14-board', 320)
        await click('List')
        const row = p.locator('.wi-row[data-run-id="' + runId + '"]')
        await row.waitFor()
        check((await row.innerText()).includes('2 runs'), 'List groups runs under one task')
        await shot('14-list', 320)
        await p.setViewportSize(size(1440))
        await p.reload()
        await row.waitFor()
        check(
          (await role('List').getAttribute('aria-pressed')) === 'true',
          'List choice survives reload',
        )
        await shot('14-list')
        await click('Board')
        await tile.waitFor()
      }
      const jump = listing.locator('a[href="#/tasks/' + id + '"]').first()
      check((await jump.getAttribute('data-run-id')) === runId, tab + ' uses committed run ID')
      await jump.click()
      await role('Download PR draft').waitFor()
      check(p.url() === url, tab + ' returns to correct run')
    }
    await click('Back to projects', 'link')
    await role('New task', 'link').waitFor()
    const recent = p.locator('.rxProjectRow').first()
    await recent.waitFor()
    check(
      url.endsWith(await recent.getAttribute('href')) &&
        (await recent.innerText()).includes('Selected B'),
      'Projects links back to the latest verified version',
    )
    await shot('15-recent')
    await shot('15-recent', 320)
    await p.setViewportSize(size(1440))
    await p.goBack()
    await role('Download PR draft').waitFor()
    check(p.url() === url, 'Browser back works')
    await p.goto(url.replace('#/tasks/', '#/projects/workstreams/'))
    await role('Download PR draft').waitFor()
    check(
      (await p.locator('.rdDigest').innerText()).includes('B2'),
      'Legacy link retains selected artifact',
    )
    await click('Home', 'link')
    await p.locator('.wi-row[data-run-id="' + runId + '"]').waitFor()
    await shot('16-home')
    if (process.env.RELAY_CHECK_GRANT === '1') {
      await click('Projects', 'link')
      await click('New task', 'link')
      await brief.fill(requirement)
      await click('Create task')
      await click('Approve spec')
      await role('Run candidates').and(p.locator(':enabled')).waitFor()
      check(
        events.filter((e) => e[1] === '/api/workspace/compute').length === 1,
        'Next task reuses the linked computer',
      )
      const target = p.url()
      check(target !== url, 'Second task has a different stable identity')
      const currentId = target.split('/').at(-1)
      await click('Compute', 'link')
      await click('Disconnect')
      await role('Reconnect').waitFor()
      await p.goto(target)
      await role('Run candidates').and(p.locator(':disabled')).waitFor()
      check(
        (await p.locator('.wsDecision').innerText()).includes('Compute grant changed'),
        'Offline blocks start for an approved spec',
      )
      await click('Check compute', 'link')
      await click('Reconnect')
      await role('Disconnect').waitFor()
      await click('Tasks', 'link')
      const nextCard = p.locator('.taskTile[href="#/tasks/' + currentId + '"]')
      await nextCard.waitFor()
      check(
        (await nextCard.innerText()).includes('Check grant'),
        'Board marks superseded grant despite healthy compute',
      )
      await shot('17-grants')
      await nextCard.click()
      await role('Run candidates').waitFor()
      check(
        await role('Run candidates').isDisabled(),
        'Reconnecting cannot transfer old permission',
      )
      await shot('17-reconnected', 390)
      await p.setViewportSize(size(1440))
      await click('Revise spec')
      await click('Save new version')
      await role('Approve spec').waitFor()
      check(
        !(await role('Run candidates').count()),
        'Current grant requires approval of a fresh version',
      )
      await click('Approve spec')
      await role('Run candidates').and(p.locator(':enabled')).waitFor()
      check(p.url() === target, 'Fresh approval restores explicit start only for the same task')
      await click('Tasks', 'link')
      await nextCard.waitFor()
      const filter = p.getByRole('searchbox', { name: 'Filter tasks' })
      await filter.fill(id.slice(3, 11))
      check(
        (await p.locator('.taskTile').count()) === 1 && (await tile.isVisible()),
        'Task search separates identical requirements',
      )
      await filter.fill(first.run_id)
      check(
        (await tile.isVisible()) && (await p.locator('.taskTile').count()) === 1,
        'Earlier run ID finds its current task',
      )
      await filter.fill('')
      await shot('18-two-tasks')
    }
    await click('Compute', 'link')
    for (const op of ['Disconnect', 'Unlink']) await click(op)
    await p.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
    await p.goto(url)
    await role('Download PR draft').waitFor()
    await dl('unlinked.zip')
    check(
      fs.readFileSync(out('draft.zip')).equals(fs.readFileSync(out('unlinked.zip'))),
      'Unlinked retained draft immutable',
    )
    check(events.filter((e) => e[1].endsWith('/run')).length === 2, 'Exactly two requested runs')
    check(!events.some((e) => e[0] >= 400), 'No unexpected response errors')
    check(!problems.length, 'No external requests or page exceptions')
    fs.writeFileSync(
      out('checks.json'),
      JSON.stringify({ checks, taskId: id, originalRunId: first.run_id, runId, events }, null, 2),
    )
    console.log(
      'PASS',
      checks.length,
      id,
      crypto
        .createHash('sha256')
        .update(fs.readFileSync(out('draft.zip')))
        .digest('hex'),
    )
  } catch (e) {
    await p.screenshot({ path: out('failure.png') })
    console.error(
      e.message,
      (await p.locator('[role=alert]').allInnerTexts()).map((t) => t.slice(0, 200)),
    )
    process.exitCode = 1
  } finally {
    fs.writeFileSync(out('actions.json'), JSON.stringify({ events, checks, problems }, null, 2))
    await browser.close()
  }
})().catch((e) => {
  console.error(e.message)
  process.exit(1)
})
