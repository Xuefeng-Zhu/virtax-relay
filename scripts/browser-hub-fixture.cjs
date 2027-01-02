// Browser integration with a strictly local API fixture. No listener, VM, or controller.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { execFileSync } = require('node:child_process')
const { randomBytes } = require('node:crypto')
const { chromium } = require('../web/node_modules/playwright')
const root = path.resolve(__dirname, '..')
const dist = path.resolve(root, process.argv[2] || 'web/dist')
const out = fs.mkdtempSync(path.join(root, 'output/hub-ui-fixture-'))
const origin = 'http://127.0.0.1:39837'
const owner = randomBytes(32).toString('hex')
const viewer = randomBytes(32).toString('hex')
const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim()
const report = {
  mode: 'Local API fixture. Real React bundle. No server, native runtime or live traffic.',
  revision: git('rev-parse', 'HEAD'), changes: git('status', '--short').split('\n'),
  states: [], errors: [], writes: [], requests: [],
}
const file = (name) => path.join(out, name)
const save = () => fs.writeFileSync(file('fixture.json'), JSON.stringify(report, null, 2)
  .replaceAll(owner, '[redacted]').replaceAll(viewer, '[redacted]') + '\n')
console.log(out)

const project = (id, name) => ({ id, name, workspace_id: 'team', role: 'owner', base_status: 'ready', base_version: 'v42' })
const projects = [project('northwind', 'Northwind Orders'), project('atlas', 'Atlas Docs')]
const envs = [
  { id: 'prod', name: 'Production', kind: 'production', status: 'running', version: 42 },
  { id: 'dev', name: 'Development Base', kind: 'development_base', status: 'ready', version: 41 },
  { id: 'qa', name: 'Task 142', kind: 'task', status: 'running', version: 43 },
]
const reviews = [
  { id: 'r142', project_id: 'northwind', kind: 'task', target_id: 't142', version: 2, title: 'Review shipping guard', status: 'pending', href: '#/p/northwind/tasks/t142?candidate=build2' },
  { id: 'r7', project_id: 'atlas', kind: 'deployment', target_id: 'd7', version: 7, title: 'Publish docs', status: 'pending', href: '#/p/atlas/deployments/d7?env=prod' },
]
const tasks = [{
  id: 't142', name: '#142 Prevent duplicate shipments', status: 'review', version: 2, candidate_id: 'build2',
  service_id: 'api', environment_id: 'qa', description: 'Check retries before dispatch.',
}]
const candidate = (n) => ({
  id: 'build' + n, version: n, digest: String(n).repeat(64), status: 'passed',
  preview: '/review/build' + n, diff: 'build ' + n + ' — guard duplicate shipments', tests: ['Replay passed for v' + n],
})
const incident = {
  id: 'i16', name: 'Duplicate shipment attempts', version: 3, severity: 'P1', status: 'investigating',
  production_version: 'v41', incident_version: 'v42', recovery: 'Restored', compensation_count: 16,
  linked_task: 't142', evidence: ['Synthetic order replay'], actions: ['approve_compensation'],
}
let inspectActions = false
const services = [
  ['web', 'Web', 'app', ['api']], ['api', 'API', 'app', ['pg', 'redis']],
  ['worker', 'Worker', 'app', ['pg']], ['pg', 'PostgreSQL', 'postgres'], ['redis', 'Redis', 'redis'],
].map(([id, name, kind, deps]) => ({
  id, name, kind, status: 'running', health: 'healthy', version: id === 'worker' ? 'af32'.repeat(16) : 42,
  updated_at: '2027-01-01 09:00 UTC',
  dependencies: (deps || []).map((service_id) => ({ service_id, kind: service_id === 'api' ? 'observed' : 'declared' })),
  source: kind === 'app' ? { type: 'github', repo: 'northwind/' + id, branch: 'main' } : { type: 'managed' },
  build_status: 'ready', config: { health_path: '/health' },
}))
let failIncidents = true, holdLogs = false, revoked = false, releaseLogs, seenLog
const delayed = new Promise((resolve) => { releaseLogs = resolve })
const logRequest = new Promise((resolve) => { seenLog = resolve })
async function fixture(route) {
  const req = route.request(), url = new URL(req.url()), p = url.pathname
  const reply = (json, status = 200) => route.fulfill({ status, json })
  if (url.origin !== origin) {
    report.errors.push('Off origin request')
    return route.abort()
  }
  if (req.method() === 'GET' && p === '/') {
    return route.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(dist, 'index.html'), 'utf8')
      .replace('<html ', '<html data-hub="true" ') })
  }
  if (req.method() === 'GET' && /^\/(symbol\.svg|assets\/[\w.-]+)$/.test(p))
    return route.fulfill({ path: dist + p })
  const token = req.headers().authorization
  const role = token === 'Bearer ' + owner ? 'owner' : token === 'Bearer ' + viewer ? 'viewer' : ''
  report.requests.push([req.method(), p + url.search, role])
  if (!role || revoked) return reply({ error: { message: 'Access denied' } }, 401)
  if (req.method() === 'GET' && p === '/api/hub') {
    return reply({
      user: { name: role === 'owner' ? 'Avery' : 'Sam', id: role },
      workspaces: [{ id: 'team', name: 'Northwind', role }],
      projects: projects.map((p) => ({ ...p, role })),
      reviews: role === 'viewer' ? [] : [...reviews, reviews[0]],
    })
  }
  if (req.method() === 'POST') {
    const key = req.headers()['idempotency-key']
    if (role !== 'owner' || !key || report.writes.some((w) => w.key === key)) {
      report.errors.push('Invalid write')
      return route.abort()
    }
    const data = req.postDataJSON()
    report.writes.push({ p, key, data })
    if (p === '/api/hub/projects') {
      const next = project('fresh', data.name)
      projects.push(next)
      return reply(next, 201)
    }
    if (p === '/api/hub/projects/northwind/services') {
      const item = { id: 'cron', ...data, status: 'configured', version: 1 }
      services.push(item)
      return reply(item, 201)
    }
    if (p === '/api/hub/projects/northwind/tasks') {
      const item = { id: 't143', ...data, status: 'planning', version: 1 }
      tasks.push(item)
      return reply(item, 201)
    }
    if (p.endsWith('/actions')) {
      // Negative fixture only. No simulated acceptance, compensation, or deployment.
      return reply({ error: { message: 'Fixture rejected stale target' } }, 409)
    }
  }
  const [, , , , pid, section, sid, sub] = p.split('/')
  const env = url.searchParams.get('environment_id') || 'prod'
  if (req.method() === 'GET' && projects.some((proj) => proj.id === pid)) {
    if (section === 'tasks' && sid) return reply({
      ...tasks.find((t) => t.id === sid), project_id: pid, candidates: [candidate(1), candidate(2)],
      actions: inspectActions ? ['steer', 'accept'] : [],
      events: [{ timestamp: '09:00 UTC', message: 'Test evidence recorded' }],
      plan: 'Validate the shipping guard.', run_id: 'run_a', branch_id: 'main',
    })
    if (section === 'incidents' && sid) return reply({ ...incident, project_id: pid })
    if (section === 'deployments' && sid) return reply({
      id: sid, name: 'Deploy docs', version: 7, status: 'pending', environment_id: 'prod',
      actions: ['approve_deployment'], revision_id: 'rev7', from_version: 'v6',
    })
    if (section === 'environments') return reply({ items: pid === 'northwind' ? envs : [envs[0]] })
    if (section === 'incidents') {
      if (failIncidents) return reply({ error: { message: 'Fixture monitor offline' } }, 503)
      return reply({ items: [], monitoring: pid === 'atlas' })
    }
    if (section === 'tasks') return reply({ items: pid === 'northwind' ? tasks : [] })
    if (section === 'history') {
      const id = 'ws_' + 'a'.repeat(32)
      return reply({ items: pid === 'northwind' ? [1, 2].map((version) => ({
        id, version, status: 'read_only', digest: 'legacy-v' + version, href: '#/tasks/' + id + '?v=' + version,
      })) : [] })
    }
    if (section === 'deployments') return reply({ items: [
      { name: 'Application rollout', id: 'd7', version: 7, environment_id: env, status: 'pending', service_id: 'api' },
    ] })
    if (section === 'services' && sub === 'logs') {
      if (holdLogs && env === 'qa') { seenLog(); await delayed }
      return reply({ environment_id: env, service_id: sid, items: [
        { timestamp: '09:10:03', version: 42, message: [pid, env, sid, 'event'].join('/') },
        { timestamp: '08:12:00', version: 41, message: 'HIDDEN_WRONG_VERSION' },
      ] })
    }
    if (section === 'services') return reply({ environment_id: env, items: (pid === 'northwind' ? services : [])
      .map((item) => ({ ...item, environment_id: env })) })
  }
  report.errors.push('Unexpected ' + p)
  return route.abort()
}

async function checkPreviewWake(page, shot) {
  const context = page.context()
  const endpoint = origin + '/api/hub/projects/northwind/preview/fixed/build2/ticket'
  const guest = 'https://' + 'b'.repeat(48) + '.localhost'
  const ticket = randomBytes(32).toString('base64url')
  const review = page.getByRole('button', { name: 'Review v2', exact: true })
  const select = page.getByRole('combobox', { name: 'Candidate', exact: true })
  const keys = new Set()
  const trials = report.preview = []
  let current, key, tabs = 0, redemptions = 0
  context.on('page', () => { tabs++ })
  await context.route(endpoint, async route => {
    const req = route.request()
    const nonce = req.headers()['idempotency-key']
    const { statuses, outcome } = current
    if (req.method() !== 'POST' || req.headers().authorization !== 'Bearer ' + owner ||
        !nonce || (statuses.length ? key !== nonce : keys.has(nonce)) ||
        req.postData() !== JSON.stringify({ digest: candidate(2).digest }) || statuses.length >= 2) {
      report.errors.push('Unexpected preview request or changed build, key or actor')
      return route.abort()
    }
    keys.add(nonce)
    key = nonce
    if (!statuses.length) {
      statuses.push(202)
      return route.fulfill({ status: 202, json: { status: 'waking', retry_after_ms: 1000 } })
    }
    if (outcome === 'switch' || outcome === 'close') {
      report.errors.push('Cancelled preview sent another request')
      return route.abort()
    }
    const status = { ready: 200, failed: 409, revoked: 403 }[outcome]
    statuses.push(status)
    const json = status === 200 ? { ticket, origin: guest } : { error: { message: 'Preview start failed.' } }
    return route.fulfill({ status, json })
  })
  await context.route(guest + '/__relay/redeem', route => {
    const req = route.request()
    if (current.outcome !== 'ready' || ++redemptions !== 1 || req.method() !== 'POST' ||
        req.headers().authorization || req.headers().origin !== origin || req.postData() !== 'ticket=' + ticket) {
      report.errors.push('Unexpected preview ticket redemption')
      return route.abort()
    }
    return route.fulfill({ contentType: 'text/html', body: '<h1>Build two</h1>' })
  })
  async function open(outcome) {
    current = { outcome, statuses: [] }
    trials.push(current)
    const opened = context.waitForEvent('page', { timeout: 4800 })
    await review.click()
    const popup = await opened
    popup.setDefaultTimeout(4800)
    await page.getByRole('status').filter({ hasText: 'Starting the shared preview' }).waitFor()
    await popup.getByText(/Starting the shared preview/).waitFor()
    assert(await review.isDisabled())
    assert.equal(await review.getAttribute('aria-busy'), 'true')
    assert.equal(tabs, trials.length)
    return popup
  }

  await page.goto(origin + '/#/p/northwind/tasks/t142?candidate=build2')
  await page.getByRole('button', { name: 'Preview', exact: true }).click()
  const cancelled = await open('switch')
  await shot('preview-waking')
  await Promise.all([cancelled.waitForEvent('close', { timeout: 4800 }), select.selectOption('build1')])
  await page.getByRole('button', { name: 'Review v1' }).waitFor()
  await select.selectOption('build2')
  const dismissed = await open('close')
  await dismissed.close()
  await page.getByRole('status').filter({ hasText: 'Starting the shared preview' }).waitFor({ state: 'hidden' })
  assert(await review.isEnabled())
  const ready = await open('ready')
  await ready.getByRole('heading', { name: 'Build two' }).waitFor()
  assert.equal(await ready.evaluate(() => window.opener), null)
  await ready.close()
  const failed = await open('failed')
  await failed.waitForEvent('close', { timeout: 4800 })
  await page.getByRole('alert').filter({ hasText: 'Preview start failed.' }).waitFor()
  assert(await review.isEnabled())
  await shot('preview-failed')
  const revoked = await open('revoked')
  await revoked.waitForEvent('close', { timeout: 4800 })
  await page.getByLabel('Access token').waitFor()
  await page.getByText('Your access changed. Sign in again.', { exact: true }).waitFor()
  assert.equal(context.pages().length, 1)
  assert.equal(tabs, 5)
  assert.equal(redemptions, 1)
  assert.deepEqual(trials.map(t => t.statuses), [[202], [202], [202, 200], [202, 409], [202, 403]])
}

async function main() {
  const browser = await chromium.launch({ channel: 'chrome', args: ['--renderer-process-limit=2', '--disable-background-networking'] })
  const page = await browser.newPage({ viewport: { width: 1440, height: 940 }, serviceWorkers: 'block', reducedMotion: 'reduce' })
  page.setDefaultTimeout(4800)
  page.on('pageerror', (e) => report.errors.push(e.message))
  page.on('console', (m) => {
    if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) report.errors.push(m.text().slice(0, 220))
  })
  await page.context().route('**/*', fixture)
  const at = (role, name) => page.getByRole(role, { name, exact: true })
  const btn = (n) => at('button', n)
  const link = (n) => at('link', n)
  const tab = (n) => at('navigation', 'Project').getByRole('link', { name: n, exact: true })
  const first = (s) => page.getByText(s, { exact: true }).first()
  const api = () => page.locator('.hubBrowser a').filter({ has: page.getByText('API', { exact: true }) })
  const task = () => page.getByText(tasks[0].name, { exact: true }).first()
  const go = (hash) => page.goto(origin + '/' + hash)
  const login = async (token = owner) => {
    await page.getByLabel('Access token').fill(token)
    await btn('Sign in').click()
  }
  const shot = async (name) => {
    await page.evaluate(() => document.fonts.ready)
    const details = await page.evaluate(() => ({
      url: location.hash, title: document.title, width: innerWidth, overflow: document.documentElement.scrollWidth - innerWidth,
      focus: document.activeElement.tagName,
    }))
    report.states.push({ name, ...details })
    await page.screenshot({ path: file(name + '.png'), animations: 'disabled' })
    save()
    assert(details.overflow <= 0, name + ' overflow ' + details.overflow)
  }
  const size = (width) => page.setViewportSize({ width, height: width < 800 ? 844 : 940 })
  try {
    await go('')
    await page.getByLabel('Access token').waitFor()
    await shot('login')
    await login()
    await first('Northwind Orders').click()
    await first('Fixture monitor offline').waitFor()
    await task().waitFor()
    await first('API').waitFor()
    await shot('partial-error')
    failIncidents = false
    await btn('Retry').click()
    await first('Monitoring not connected').waitFor()
    assert.equal(await at('navigation', 'Project').getByRole('link').count(), 7)
    assert.equal(await page.locator('.rxCount').innerText(), '2')
    await shot('overview')
    await first('API').click()
    await page.getByText(/northwind\/prod\/api\/event/).waitFor()
    assert(!(await page.locator('body').innerText()).includes('HIDDEN_WRONG_VERSION'))
    await shot('map')
    const worker = at('region', 'Service map').getByRole('link', { name: /^Worker/ })
    assert(await worker.evaluate((node) => {
      const status = document.createRange()
      status.selectNodeContents(node.querySelector('[data-slot=badge]'))
      const revision = node.querySelector('code')
      return status.getClientRects().length === 1 && revision.scrollWidth > revision.clientWidth &&
        node.scrollWidth <= node.clientWidth
    }), 'Long revisions must truncate without wrapping the service status')
    await link('List').click()
    await link('Expand service').click()
    await task().click()
    await at('heading', tasks[0].name).waitFor()
    await shot('task-details')
    await page.goBack()
    await link('Close service').waitFor()
    await task().waitFor()
    assert(page.url().includes('detail=full'))
    await page.goBack()
    await link('Expand service').waitFor()
    assert(page.url().includes('view=list'))
    await shot('list-inspector')
    await page.keyboard.press('Escape')
    await link('Expand service').waitFor({ state: 'hidden' })
    await api().waitFor()
    await page.waitForFunction(() => document.activeElement.getAttribute('href')?.includes('/services/api'))
    await shot('escape-focus')
    await api().click()
    holdLogs = true
    await at('combobox', 'Environment').selectOption('qa')
    await api().click()
    await Promise.race([logRequest, page.waitForTimeout(1800)])
    assert(report.requests.some(([,url]) => url.includes('api/logs?environment_id=qa')))
    await tab('Deployments').click()
    await first('Application rollout').waitFor()
    assert.equal(await at('combobox', 'Environment').inputValue(), 'qa')
    await tab('Overview').click()
    await first('API').waitFor()
    assert(!report.requests.filter(([, p]) => p.includes('services')).at(-1)[1].includes('environment_id'))
    await link('Projects').first().click()
    await first('Atlas Docs').click()
    await first('No open incidents').waitFor()
    releaseLogs()
    await tab('Services').click()
    await first('No services in this environment').waitFor()
    assert.equal(await at('combobox', 'Environment').inputValue(), 'prod')
    assert(!page.url().includes('qa'))
    assert(!(await page.locator('body').innerText()).includes('northwind/qa/api/event'))
    await shot('atlas-scoped')
    await link('Reviews').click()
    await first('Review shipping guard').waitFor()
    await at('combobox', 'Filter by project').selectOption('northwind')
    await first('Review shipping guard').waitFor()
    assert.equal(await first('Publish docs').count(), 0)
    await first('Review shipping guard').click()
    await first('Read-only review. No decision has been submitted.').waitFor()
    await page.goBack()
    await first('Review shipping guard').waitFor()
    await page.waitForFunction(() => document.activeElement.getAttribute('href')?.includes('review=r142'))
    assert.equal(await at('combobox', 'Filter by project').inputValue(), 'northwind')
    await shot('review-return')
    await go('#/p/northwind/services/api?env=missing')
    await at('heading', 'Environment unavailable').waitFor()
    await shot('missing-env')
    await go('#/p/northwind/services/api?env=prod&view=map')
    await task().waitFor()
    await page.reload()
    await page.getByLabel('Access token').waitFor()
    assert(!(await page.locator('body').innerText()).includes('Northwind Orders'))
    await login(viewer)
    await task().waitFor()
    assert.equal(await btn('Add service').count(), 0)
    assert.deepEqual(report.writes, [])
    await shot('viewer')
    revoked = true
    await tab('Tasks').click()
    await first('This token is invalid or has expired.').waitFor()
    assert(!(await page.locator('body').innerText()).includes('Northwind Orders'))
    revoked = false
    await login()
    await task().waitFor()
    await tab('Services').click()
    await btn('Add service').click()
    await page.getByLabel('Service name').fill('Cron')
    await page.getByLabel('Repository', { exact: true }).fill('northwind/cron')
    await btn('Review service').click()
    await first('Confirm service').waitFor()
    assert.deepEqual(report.writes, [])
    await page.getByRole('dialog').getByRole('button', { name: 'Add service' }).click()
    await first('Cron').waitFor()
    assert.equal(report.writes.length, 1)
    await first('Cron').click()
    await btn('New task').click()
    await page.getByLabel('Task name').fill('Check schedule')
    await page.getByLabel('Description').fill('Run against development data.')
    await btn('Create task').click()
    await at('heading', 'Check schedule').waitFor()
    assert.equal(report.writes.length, 2)
    await page.keyboard.press('ControlOrMeta+k')
    await at('dialog', 'Command palette').getByRole('combobox').fill('Northwind Orders · Services')
    await page.getByRole('option', { name: 'Northwind Orders · Services', selected: true }).waitFor()
    await page.keyboard.press('Enter')
    await api().click()
    await task().waitFor()
    for (const width of [1180, 1179, 1051, 1050, 741, 740, 390, 320]) {
      await size(width)
      await shot('inspector-' + width)
    }
    for (const width of [390, 320]) {
      await size(width)
      await tab('Overview').click()
      await task().waitFor()
      await shot('overview-' + width)
      await tab('Services').click()
      await api().waitFor()
      await shot('map-' + width)
      await api().click()
      await task().click()
      await at('heading', tasks[0].name).waitFor()
      await shot('task-' + width)
      await page.goBack()
      await task().waitFor()
    }
    assert.equal(report.writes.length, 2)
    inspectActions = true
    reviews.push({ id: 'r16', project_id: 'northwind', kind: 'compensation', target_id: 'i16', version: 3,
      title: 'Check 16 transactions', status: 'pending', href: '#/p/northwind/incidents/i16?version=3' })
    await size(1440)
    await go('#/p/northwind/tasks/t142?candidate=build2')
    const instruction = page.getByLabel('Instruction')
    await instruction.fill('验证重复发货')
    await instruction.press('Enter')
    await btn('Changes').click()
    await first('build 2 — guard duplicate shipments').waitFor()
    await btn('Tests').click()
    await first('Replay passed for v2').waitFor()
    assert((await instruction.inputValue()).includes('验证重复发货'))
    await shot('candidate')
    await at('combobox', 'Candidate').selectOption('build1')
    await first('Historical build. Decisions are disabled.').waitFor()
    await first('Replay passed for v1').waitFor()
    assert.equal(await btn('Accept candidate').count(), 0)
    await shot('historical')
    await at('combobox', 'Candidate').selectOption('build2')
    await btn('Accept candidate').click()
    await at('alertdialog', 'Accept candidate').waitFor()
    assert.equal(report.writes.length, 2)
    await btn('Cancel').click()
    await btn('Send instruction').dblclick()
    await first('Fixture rejected stale target').waitFor()
    assert.equal(report.writes.length, 3)
    assert.deepEqual(report.writes.at(-1).data, { action: 'steer', version: 2, message: '验证重复发货' })
    await go('#/p/northwind/incidents/i16')
    await first('16 records').waitFor()
    await btn('Approve compensation').click()
    await at('alertdialog', 'Approve compensation').waitFor()
    await shot('compensation-confirm')
    await btn('Cancel').click()
    await link('Open repair task').click()
    await at('heading', tasks[0].name).waitFor()
    await go('#/p/atlas/deployments/d7?env=prod')
    await btn('Approve deployment').click()
    await at('alertdialog', 'Approve deployment').waitFor()
    await shot('deployment-confirm')
    await btn('Cancel').click()
    await go('#/tasks/ws_' + 'a'.repeat(32) + '?v=1')
    await first('legacy-v1').waitFor()
    assert.equal(await first('legacy-v2').count(), 0)
    assert.equal(await btn('Accept candidate').count(), 0)
    await shot('legacy-v1')
    await checkPreviewWake(page, shot)
    assert.equal(report.writes.length, 3)
    assert.deepEqual(report.errors, [])
    report.passed = true
    console.log('PASS fixture only', report.states.length, 'states')
  } catch (e) {
    report.failure = e.stack
    console.error(e.stack.slice(0, 600), report.errors.slice(0, 2))
    await page.screenshot({ path: file('failure.png') })
    process.exitCode = 1
  } finally {
    releaseLogs()
    save()
    await browser.close()
  }
}
main().catch((e) => { console.error(e.message); process.exitCode = 1 })
