// On a disposable local ./demo --cloud workspace only. No external services.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict')
const [origin, target] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin) && target)
fs.mkdirSync(target)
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
  p.setDefaultTimeout(30000)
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
    if (r.request().method() !== 'GET') writes.push(u.pathname)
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
    await p.goto(origin)
    await click('Open projects', 'link')
    await role('Create order task', 'link').waitFor()
    await shots('01-projects')
    await click('Create order task', 'link')
    const project = role('Project', 'combobox')
    const brief = role('Requirement', 'textbox')
    const title = 'Export all matching shipped orders as a CSV from any page.'
    const requirement = title + '\n保留客户名称里的中文、逗号和双引号。'
    await role('Create task').waitFor()
    ok(
      p.url().endsWith('#/tasks/new/orders') &&
        (await project.inputValue()) === 'orders' &&
        (await brief.inputValue()) === '' &&
        (await role('Create task').isDisabled()),
      'Project shortcut preselects Northwind and waits for a requirement',
    )
    await brief.fill(requirement)
    await role('Create task').and(p.locator(':enabled')).waitFor()
    await shots('02-create')
    ok(!writes.length, 'No writes before creating a task')
    await click('Create task')
    await role('Approve spec').waitFor()
    const url = p.url(),
      id = url.split('/').pop()
    ok(/ws_[0-9a-f]{32}/.test(id), 'One task ID')
    const created = await get(id)
    const spec = created.versions[0]
    ok(
      created.title === title &&
        spec.requirement === requirement &&
        spec.blueprint === 'orders' &&
        spec.scope === 'matching' &&
        spec.pool_id === 'linux' &&
        spec.stage === 'review' &&
        !spec.approved_by &&
        !spec.run_id,
      'The full requirement is saved with its first line as title, matching orders and simulated Linux',
    )
    await shots('03-approve')
    await click('Approve spec')
    await role('Run candidates').waitFor()
    ok((await get(id)).versions[0].run_id === null, 'Approval did not dispatch')
    await click('Run candidates')
    await role('Select B for export').waitFor()
    await p.reload()
    await role('Preview A').waitFor()
    ok(!(await role('Select A for export').count()), 'Failing A unavailable')
    ok(
      await p.getByText('Missing #1105', { exact: true }).isVisible(),
      'Page-only branch drops order 1105',
    )
    await shots('04-review')
    let current = await get(id)
    const v = current.versions[0]
    ok(
      v.scope === 'matching' && v.spent === 2 && v.stage === 'tested',
      'Matching scope and two evaluations',
    )
    for (const b of v.report.branches) await testPreview(b.name, b.attempts[0].samples)
    await click('CSV files', 'tab')
    await shots('06-files')
    await click('Changes', 'tab')
    await shots('07-changes')
    await click('Review', 'tab')
    await click('Select B for export')
    await save(role('Download PR draft'), 'northwind-matching.zip')
    await shots('08-export')
    await click('Revise spec')
    await p.getByRole('radio', { name: /Current page only/ }).check()
    await click('Save new version')
    await role('Approve spec').waitFor()
    const revision = (await get(id)).versions[1]
    ok(
      revision.run_id === null && revision.requirement === requirement && revision.scope === 'page',
      'Revising the scope retains the original requirement and needs fresh approval',
    )
    await click('Approve spec')
    await click('Run candidates')
    await role('Select A for export').waitFor()
    ok(!(await role('Select B for export').count()), 'Same app, opposite eligibility')
    ok(
      await p.getByText('Extra #1105', { exact: true }).isVisible(),
      'Opposite scope identifies extra order',
    )
    await shots('09-reversed')
    await click('Select A for export')
    await save(role('Download PR draft'), 'northwind-page.zip')
    await click('Runs', 'tab')
    await p.getByText('Previous versions (read-only)').click()
    await shots('10-runs')
    current = await get(id)
    fs.writeFileSync(file('evidence.json'), JSON.stringify(current, null, 2))
    ok(p.url() === url && new Set(current.task.run_ids).size === 2, 'Two runs on one stable task')
    ok(
      current.versions.map((v) => v.selection.branch).join('') === 'BA',
      'Two exact versions retained',
    )
    ok(writes.filter((n) => n.endsWith('/run')).length === 2, 'Two explicit dispatches only')
    await click('All tasks', 'link')
    const before = writes.length
    await role('New task', 'link').focus()
    await p.keyboard.press('Enter')
    await role('Create task').waitFor()
    ok(
      p.url().endsWith('#/tasks/new') && (await brief.inputValue()) === '',
      'Keyboard opens a fresh task directly from Tasks',
    )
    await project.selectOption('ms')
    await brief.fill('Check the export')
    await project.selectOption('orders')
    ok(
      (await project.inputValue()) === 'orders' &&
        (await brief.inputValue()) === 'Check the export' &&
        writes.length === before,
      'Changing projects preserves the unsaved requirement with no writes',
    )
    await shots('11-new-task')
    await p.goBack()
    await role('New task', 'link').waitFor()
    ok(p.url().endsWith('#/tasks'), 'Back returns to tasks')
    ok(errors.length === 0, errors.join(' ') || 'No browser errors or off-origin traffic')
    console.log(checks.length + ' checks passed', id)
  } catch (e) {
    console.error(p.url(), checks.at(-1), errors)
    await p.screenshot({ path: file('failure.png') })
    throw e
  } finally {
    fs.writeFileSync(file('result.json'), JSON.stringify({ checks, errors, writes }, null, 2))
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
