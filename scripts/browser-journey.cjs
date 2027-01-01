// Usage: node scripts/browser-journey.cjs PORT
// A fresh, disposable ./demo --cloud instance only. All changes go through the UI.
const assert = require('node:assert/strict')
const { chromium } = require('../web/node_modules/playwright')
const { join } = require('node:path')
const { createHash } = require('node:crypto')
const port = process.argv[2]
assert(/^\d{4,5}$/.test(port) && +port >= 1024 && +port <= 65535)
const base = 'http://127.0.0.1:' + port
const screens = process.env.RELAY_CAPTURE_DIR

async function exercise(page) {
  const checks = [],
    errors = [],
    writes = []
  const check = (name, ok) => {
    assert(ok, name)
    checks.push(name)
  }
  const role = (type, name, scope = page) => scope.getByRole(type, { name, exact: true })
  const link = (name) => role('link', name)
  const nav = (name) => link(name).click()
  const button = (name, scope) => role('button', name, scope)
  const click = (name, scope) => button(name, scope).click()
  const wait = (name) => button(name).waitFor()
  const dialog = page.getByRole('dialog')
  const at = (name) => role('heading', name).first().waitFor()
  const confirm = async (name) => {
    await click(name)
    await click(name, dialog)
  }
  const queue = async (path) => {
    const response = await page.request.get(base + '/api/' + path, {
      headers: { 'X-Relay-Profile': 'atlas-owner' },
      maxRedirects: 0,
    })
    assert.equal(response.status(), 200)
    return response.json()
  }
  page.on('pageerror', (e) => errors.push(e.message))
  page.setDefaultTimeout(16000)
  await page.route('**/*', (route) => {
    const r = route.request(),
      url = new URL(r.url())
    if (url.origin !== base || url.pathname.startsWith('/connect/')) {
      errors.push('Attempt outside sample')
      return route.abort()
    }
    if (r.method() !== 'GET') writes.push(url.pathname)
    return route.continue()
  })
  async function capture(name) {
    await page.evaluate(() => document.fonts.ready)
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({ width, height: width === 1440 ? 960 : 844 })
      await page.evaluate(
        () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
      )
      assert(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <= innerWidth &&
            [
              ...document.querySelectorAll(
                '.wkBar > *, .wkTabs a, [role="dialog"], [role="alertdialog"]',
              ),
            ].every((el) => el.getBoundingClientRect().right <= innerWidth + 1),
        ),
        name + ' overflow at ' + width,
      )
      if (screens && width !== 320)
        await page.screenshot({
          path: join(screens, name + '-' + width + '.png'),
          animations: 'disabled',
        })
    }
    await page.setViewportSize({ width: 1440, height: 960 })
    checks.push(name + ' fits 1440, 390 and 320')
  }
  const initial = await queue('jobs')
  check(
    'Fresh simulated Atlas ledger',
    initial.workspace?.simulated &&
      initial.workspace.role === 'owner' &&
      initial.tenant === 'atlas' &&
      !initial.jobs.length &&
      !initial.workspace.pools.length &&
      !(await queue('templates')).versions.length,
  )
  await page.goto(base)
  await link('Try sample').waitFor()
  await capture('01-landing')
  await nav('Try sample')
  await wait('Add compute')
  await capture('02-overview')
  await nav('Tasks')
  await at('No project tasks yet')
  check(
    'Project setup is available before compute but no run is submitted',
    (await link('New task').isVisible()) &&
      (await link('New task').getAttribute('href')) === '#/tasks/new' &&
      !(await page.locator('.ovRow').count()) &&
      !writes.length,
  )
  check(
    'No dispatch before authorization',
    !(await button('New job').count()) && !writes.length,
  )
  await nav('Compute')
  await click('Add compute')
  await click('Inspect Atlas cluster')
  await page.getByLabel('Select atlas-cluster-2').check()
  check('Node selection is separate from consent', await button('Link compute').isDisabled())
  await page.getByLabel('Allow simulated dispatch').check()
  await capture('03-consent')
  await click('Link compute')
  await wait('Run first job')
  await page.reload()
  await wait('Run first job')
  check('First job has one entry point', !(await button('New job').count()))
  await capture('04-compute')
  await click('Run first job')
  assert.equal(await dialog.getByLabel('Compute pool').inputValue(), 'cluster')
  await capture('05-first-run')
  await click('Queue job', dialog)
  await wait('Select result')
  const id = page.url().split('/').pop()
  const data = await queue('jobs/' + id)
  check(
    'One built-in run, three isolated branches',
    data.run.id === id && data.run.branches.length === 3 && data.run.checkpoints.length === 3,
  )
  await nav('Tasks')
  await click('Open ' + data.job.manifest.title)
  await wait('Select result')
  check('Runs deep link preserves identity', page.url().endsWith('#/runs/' + id))
  await page.reload()
  await wait('Select result')
  await click('Inspect candidate-b')
  await page.evaluate(() => scrollTo(0, 0))
  await capture('06-comparison')
  const navScope = role('group', 'Explore run')
  const jump = async (name, selector) => {
    await click(name, navScope)
    await page.locator(selector + ':focus').waitFor()
    check('Keyboard focus follows ' + name, page.url().endsWith(id))
  }
  const before = writes.length
  await jump('Timeline', '.flEvidence')
  await at('Job events')
  await jump('Compare', '.flEvidence')
  await page.locator('.flEvidence table').first().waitFor()
  await jump('Outputs', '[aria-label="Job result"]')
  await click('Audit', navScope)
  await at('Run audit')
  await page.locator('.jdAudit summary').filter({ hasText: 'candidate-b' }).first().click()
  const chosen = data.run.branches.find((b) => b.name === 'candidate-b')
  check(
    'Audit exposes the inspected machine',
    (await dialog.innerText()).includes(chosen.machine_id),
  )
  await capture('07-audit')
  await page.keyboard.press('Escape')
  await nav('Back to runs')
  await at('Tasks')
  await page.goBack()
  await wait('Select result')
  check('Inspection, Back and refresh did not submit work', before === writes.length)
  await click('Inspect candidate-b')
  await click('Select result')
  await wait('Approve exact revision')
  const [file] = await Promise.all([page.waitForEvent('download'), click('Download duration.py')])
  const digest = createHash('sha256')
  for await (const c of await file.createReadStream()) digest.update(c)
  const sha = digest.digest('hex')
  check(
    'Selected exact bytes before any CI approval',
    sha === chosen.state.sha256 && !(await queue('jobs/' + id)).run.receipts.length,
  )
  await click('Open command palette')
  await role('option', 'Templates', dialog).click()
  await click('New template')
  await page.getByLabel('Template name', { exact: true }).fill('office-stock')
  await click('Save draft')
  await click('Review draft')
  await click('Activate version')
  await click('Run template')
  await page.getByLabel('Received 1', { exact: true }).fill('18')
  await click('Start run')
  await wait('Resume')
  const url = page.url()
  await nav('Home')
  await at('Home')
  await page.getByText('Inventory run paused').or(link('Open office-stock v1')).first().waitFor()
  await capture('08-active')
  await nav('Tasks')
  await link('Open office-stock v1').waitFor()
  check('Template and built-in rows share one list', (await page.locator('.ovRow').count()) === 2)
  await capture('09-runs')
  await nav('Open office-stock v1')
  await wait('Resume')
  check('Exact pinned template run', page.url() === url)
  await capture('10-template')
  await click('Resume')
  await wait('Download report')
  await nav('Compute')
  await page.getByLabel('Inspect node atlas-cluster-2').click()
  const node = page.locator('.clNodeBody').filter({ hasText: 'Last dispatch per run' }).first()
  await node.getByText(/office-stock/).waitFor()
  check(
    'Node links to both independent runs',
    !!(await node.locator('a[href="#/fleet/' + id + '"]').count()),
  )
  await capture('11-worker')
  await nav('VM records for ' + data.job.manifest.title)
  await page.waitForURL((url) => url.hash === '#/compute/' + id)
  await page.reload()
  await page.locator('.wkMachines summary').filter({ hasText: 'candidate-b' }).click()
  check(
    'Node to branch machines preserves the exact run',
    page.url().endsWith('#/compute/' + id) &&
      (await page.locator('.wkMachines').innerText()).includes(chosen.machine_id),
  )
  await capture('11b-machines')
  await nav('Open run')
  await wait('Approve exact revision')
  await nav('Settings')
  await at('Workspace settings')
  await capture('12-settings')
  await nav('Reviews')
  await click('Review ' + data.job.manifest.title)
  await wait('Approve exact revision')
  await confirm('Cancel job')
  await page.locator('.flStatus.cancelled').first().waitFor()
  check('No sample job shortcut on a run', !(await button('New job').count()))
  await nav('Compute')
  await click('New job')
  await dialog.getByRole('combobox', { name: 'Task', exact: true }).selectOption('invoice')
  await click('Queue job', dialog)
  await wait('Approve R1')
  const invoice = page.url().split('/').pop()
  const title = (await queue('jobs/' + invoice)).job.manifest.title
  await nav('Reviews')
  await wait('Review ' + title)
  await capture('13-approvals')
  await click('Review ' + title)
  await click('Review', navScope)
  await page.locator('.invDecision:focus').waitFor()
  await click('Approve R1')
  await wait('Record exception')
  await click('Pause')
  await click('Change PO to R2')
  await page.getByText('R1 approval is stale', { exact: false }).first().waitFor()
  await click('Resume')
  await wait('Approve R2')
  const { run } = await queue('jobs/' + invoice)
  check(
    'Paused approval cannot authorize a changed PO',
    run.id === invoice && run.receipts.length === 0 && run.budget.spent === 0,
  )
  await click('Approve R2')
  await wait('Record exception')
  await click('Record exception')
  await page.getByText('Receipt recovered by lookup').first().waitFor()
  await nav('Reviews')
  await wait('Receipt for ' + title)
  await capture('14-history')
  await click('Receipt for ' + title)
  await page.locator('#receipt[open]').waitFor()
  const done = (await queue('jobs/' + invoice)).run
  check(
    'History opens the matching single R2 receipt',
    page.url().endsWith('#/approvals/' + invoice + '/receipt') &&
      done.receipts.length === 1 &&
      done.budget.spent === 1,
  )
  await confirm('Clean up')
  await page.locator('.flStatus.completed').first().waitFor()
  await nav('Compute')
  await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
  const cut = (route) => route.fulfill({ status: 503, body: 'Unavailable' })
  await page.route(base + '/api/jobs', cut)
  await page.getByText('Cannot refresh', { exact: false }).first().waitFor()
  check(
    'Failed refresh hides cached ready status',
    !(await page.locator('[data-state=ready]').count()) && (await button('New job').isDisabled()),
  )
  await page.unroute(base + '/api/jobs', cut)
  await click('Retry')
  await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
  await click('Disconnect')
  await click('Unlink')
  await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
  await click('Switch role')
  await role('menuitem', 'Switch workspace').click()
  await nav('Cedar viewer')
  await nav('Settings')
  await at('Workspace settings')
  check(
    'Viewer does not manage grants',
    !(await button('Revoke operator access').count()) && !(await button('New job').count()),
  )
  await page.goto(base + '/?profile=cedar-viewer#/runs/' + id)
  await at('Run unavailable')
  await page.goto(base + '/?profile=cedar-viewer#' + url.split('#')[1])
  await page.getByText('Template run unavailable', { exact: false }).first().waitFor()
  check(
    'Cross-workspace links cannot expose either run',
    !(await page.locator('.tmProgress,.flEvidence').count()),
  )
  assert.deepEqual(errors, [])
  return {
    source: 'local simulation',
    checks,
    errors,
    id,
    template: url.split('/').pop(),
    invoice,
    sha,
  }
}

async function main() {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({
    viewport: { width: 1440, height: 960 },
    reducedMotion: 'reduce',
  })
  try {
    console.log(JSON.stringify(await exercise(page), null, 2))
  } catch (e) {
    console.error(page.url(), (await page.locator('body').innerText()).slice(0, 1150))
    if (screens) await page.screenshot({ path: join(screens, 'interrupted.png') })
    throw e
  } finally {
    await browser.close()
  }
}
main().catch((e) => {
  console.error(e.message)
  process.exitCode = 1
})
