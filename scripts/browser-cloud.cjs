// Requires a fresh ./demo --cloud --port 8758. Only the closed local fixtures are exercised.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const { randomUUID } = require('node:crypto')
const { execFile } = require('node:child_process')
const { promisify } = require('node:util')
const path = require('node:path')
const origin = 'http://127.0.0.1:8758'
const root = path.resolve(__dirname, '..')
const desktop = { width: 1440, height: 810 }

async function cli(profile, ...args) {
  const { stdout } = await promisify(execFile)(
    './relay',
    ['--port', '8758', '--profile', profile, ...args, '--json'],
    { cwd: root, env: { PATH: process.env.PATH, PYTHONDONTWRITEBYTECODE: '1' }, timeout: 24000 },
  )
  return JSON.parse(stdout)
}

async function trial(page, film) {
  const shots = process.env.RELAY_CAPTURE_DIR
  const checks = [],
    errors = [],
    writes = []
  page.setDefaultTimeout(12500)
  page.on('pageerror', (e) => errors.push(e.message))
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url())
    if (url.origin === origin && !url.pathname.startsWith('/connect/')) {
      if (route.request().method() !== 'GET') writes.push(url.pathname)
      return route.continue()
    }
    errors.push('Blocked non-demo request')
    return route.abort()
  })
  const checked = (name, cond = true) => {
    assert(cond, name)
    checks.push(name)
  }
  const button = (name, scope = page) => scope.getByRole('button', { name, exact: true })
  const link = (name) => page.getByRole('link', { name, exact: true })
  const dialog = page.getByRole('dialog')
  const see = (text) => page.getByText(text).first().waitFor()
  const act = async (name, perform) => (film ? film.action(name, perform) : perform())
  const press = (name, scope) => act(name, () => button(name, scope).click())
  const nav = (name) => act(name, () => link(name).click())
  const confirm = async (name) => {
    await press(name)
    await press(name, dialog)
  }
  const choose = async (name) => {
    await press('Switch role')
    await act(name, () => page.getByRole('menuitem', { name, exact: true }).click())
  }
  const switchWorkspace = async (name) => {
    await choose('Switch workspace')
    await page.waitForURL(origin + '/#profiles')
    await nav(name)
  }
  const show = async (name, section, text, ms = 4600) => {
    await page.evaluate(() => document.fonts.ready)
    await page.waitForTimeout(200)
    const fits = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)
    checked(name + ' fits viewport', fits)
    if (shots)
      await page.screenshot({ path: path.join(shots, name + '.png'), animations: 'disabled' })
    if (film) await film.scene(section, text, ms)
  }
  const small = async (name) => {
    if (film) return
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 })
      await show(name + '-' + width)
    }
    await page.setViewportSize(desktop)
  }
  const get = async (profile, route = 'jobs', code = 200) => {
    const response = await page.request.get(origin + '/api/' + route, {
      headers: { 'X-Relay-Profile': profile },
      maxRedirects: 0,
    })
    assert.equal(response.status(), code)
    return response.json()
  }
  const checkBox = async (label) =>
    act(label, () => page.getByLabel(label, { exact: true }).check())
  const open = async (url) => {
    assert.equal(new URL(url).origin, origin)
    await act('Open local view', () => page.goto(url))
  }
  const atlas = 'atlas-owner',
    cedar = 'cedar-owner'
  for (const profile of [atlas, cedar]) {
    const state = await get(profile)
    assert(
      state.workspace.simulated && !state.workspace.pools.length && !state.jobs.length,
      'Use a fresh local preview ledger',
    )
  }
  await open(origin)
  await see('Choose your compute')
  if (!film) {
    await show('00-start')
    await small('start')
    await nav('Set up a VM')
    await see('Connect a Linux VM')
    await press('Next · Start Relay')
    await page.reload()
    await see('Start the worker service')
    await press('Back')
    await nav('Inspect recorded AWS run')
    await see('Compare duration fixes')
    await page.goBack()
    await see('Connect a Linux VM')
    await nav('Relay home')
    checked('instructions, refresh and historical evidence are read only', !writes.length)
    await nav('Try sample')
    await button('Add compute').waitFor()
    checked(
      'sample starts in Atlas with no grant or job',
      page.url().includes('profile=atlas-owner') && !writes.length,
    )
    await open(origin)
  }
  await nav('Sample workspaces')
  await see('Choose a workspace')
  await show(
    '01-directory',
    'Workspace',
    'Choose a local test identity. Atlas and Cedar use separate workspaces.',
  )
  await small('directory')
  await link('Atlas owner').focus()
  await act('Enter workspace', () => page.keyboard.press('Enter'))
  await button('Add compute').waitFor()
  checked('keyboard entry, empty compute blocks dispatch', !(await button('New job').count()))
  await show(
    '02-empty',
    'Atlas',
    'Atlas has no linked compute. The owner must select a pool before anyone can run a job.',
    3800,
  )
  await press('Add compute')
  await button('Inspect Legacy host').waitFor()
  await show(
    '03-target',
    'Compatibility',
    'Inspect an existing cluster or a Linux host. These are read-only fixture reports.',
    3800,
  )
  await press('Inspect Legacy host')
  await see('Incompatible host.')
  checked('unsupported host cannot be linked', await button('Link compute').isDisabled())
  await show(
    '04-blocked',
    'Compatibility',
    'This host fails the kernel and module checks. Relay blocks enrollment.',
    4000,
  )
  await press('Change target')
  await press('Inspect Atlas cluster')
  await checkBox('Select atlas-cluster-2')
  checked('node choice alone cannot grant consent', await button('Link compute').isDisabled())
  await checkBox('Allow simulated dispatch')
  if (!film) {
    await press('Refresh report')
    await page.waitForFunction(() => !document.querySelector('.clRead button')?.disabled)
    checked(
      'refresh clears node and consent',
      (await button('Link compute').isDisabled()) &&
        !(await page.getByLabel('Select atlas-cluster-2').isChecked()) &&
        !(await page.getByLabel('Allow simulated dispatch').isChecked()),
    )
    await checkBox('Select atlas-cluster-2')
    await checkBox('Allow simulated dispatch')
  }
  await show(
    '05-consent',
    'Resource consent',
    'Grant Atlas one node. The other worker stays outside the dispatch pool.',
  )
  await small('consent')
  await press('Link compute')
  await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
  const [pool] = (await get(atlas, 'workspace')).pools
  checked(
    'only selected cluster worker linked',
    pool.capacity === 1 && pool.nodes[0].id === 'atlas-cluster-2',
  )
  await show(
    '06-pool',
    'Inventory',
    'Capacity counts simulated dispatch slots. The local scheduler reports heartbeats.',
  )
  await small('pool')
  if (!film) {
    await page.reload()
    await button('Run first job').waitFor()
    await nav('Fleet')
    await button('Run first job').waitFor()
    checked('linked progress survives reload without queuing', !(await get(atlas)).jobs.length)
  }
  const args = ['run', 'invoice', '--pool', 'cluster', '--key', randomUUID(), '--wait', '15']
  const first = await act('CLI queue invoice', () => cli('atlas-operator', ...args))
  const id = first.run_id
  assert.equal(first.status, 'review')
  assert.equal((await cli('atlas-operator', ...args)).run_id, id)
  checked(
    'same-key CLI retry and deep link',
    first.url === origin + '/?profile=atlas-operator#/fleet/' + id,
  )
  const detail = () => get(atlas, 'jobs/' + id)
  await open(first.url)
  await button('Approve R1').waitFor()
  await see('atlas-cluster-2')
  await see('+$25.00')
  checked(
    'invoice in the selected pool',
    (await detail()).job.placement.node_id === 'atlas-cluster-2',
  )
  await show(
    '07-invoice',
    'Run detail',
    'The CLI queued this invoice as an operator. Its link opens the same run and the $25 exception.',
  )
  await press('Approve R1')
  await button('Record exception').waitFor()
  await press('Pause')
  await button('Change PO to R2').waitFor()
  await press('Change PO to R2')
  await see('R1 approval is stale')
  await button('Resume').waitFor()
  const paused = await detail()
  checked(
    'paused process still has R1',
    paused.run.branches[0].state.document.version === 1 &&
      paused.run.invoice.document.version === 2,
  )
  await show(
    '08-stale-approval',
    'Approval fence',
    'While the process waits, the synthetic purchase order changes. Approval for R1 is stale.',
  )
  await press('Resume')
  await button('Approve R2').waitFor()
  await see('+$6.00')
  const resumed = await detail()
  checked(
    'same run, fresh decision required',
    resumed.run.id === id && !resumed.run.receipts.length && resumed.run.budget.spent === 0,
  )
  await show(
    '09-recheck',
    'Resume',
    'The same local process found a $6 price discrepancy. No write has occurred.',
  )
  await press('Approve R2')
  await button('Record exception').waitFor()
  assert.equal(await page.getByLabel('Receiver response').inputValue(), 'lost_ack')
  await show(
    '10-approved',
    'Review',
    'Approve only the current revision. The mock service will commit and lose its reply.',
    3600,
  )
  await press('Record exception')
  await see('Receipt recovered by lookup')
  const done = await detail()
  const saved = await cli('atlas-viewer', 'status', id)
  checked(
    'one R2 receipt via lookup and one budget unit',
    done.run.receipts.length === 1 &&
      done.run.budget.spent === 1 &&
      done.run.budget.held === 0 &&
      saved.receipt_id === done.run.receipts[0].id &&
      done.run.operations.filter((op) => op.kind === 'publish').length === 1,
  )
  await show(
    '11-receipt',
    'Evidence',
    'Lookup recovered one receipt and one budget unit. No second publish or real payment occurred.',
    5400,
  )
  await small('receipt')
  await confirm('Clean up')
  await page.locator('.flStatus.completed').first().waitFor()
  await choose('Atlas owner')
  await nav('Compute')
  await act('Inspect node history', () => page.getByLabel('Inspect node atlas-cluster-2').click())
  await page.locator('.clNodeBody').getByText('Review supplier variance').waitFor()
  checked(
    'node detail links to the completed run',
    (await page.locator('.clNodeBody a').getAttribute('href')) === '#/fleet/' + id,
  )
  await show(
    '11b-node',
    'Node history',
    'The node links back to the completed run. Its dispatch slot is free again.',
    3800,
  )
  await press('Simulate missed heartbeat')
  await page.locator('.clHealth[data-state=stale]').first().waitFor()
  checked('stale pool blocks admission', await button('New job').isDisabled())
  await show(
    '12-offline',
    'Health',
    'A missed heartbeat stops new dispatch. A stale pool needs an explicit reconnect.',
    4200,
  )
  await press('Reconnect')
  await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
  await press('Revoke operator access')
  await button('Restore operator access').waitFor()
  await get('atlas-operator', 'jobs', 401)
  checked('revocation enforced on API')
  await show(
    '13-revoke',
    'Access',
    'The owner revoked operator access. New operator requests now fail at the API.',
    4000,
  )
  await switchWorkspace('Cedar owner')
  await button('Add compute').waitFor()
  checked(
    'Cedar cannot read the Atlas run',
    (await get(cedar, 'jobs/' + id, 404)).detail === 'Job not found',
  )
  checked(
    'no Atlas jobs or pools in Cedar',
    !(await get(cedar)).jobs.length && !(await page.getByText('Review supplier variance').count()),
  )
  await show(
    '14-cedar',
    'Tenant isolation',
    'Cedar has its own empty inventory. Its owner cannot fetch the Atlas run by ID.',
    3800,
  )
  await press('Add compute')
  await press('Inspect Cedar Linux')
  await checkBox('Select cedar-linux-1')
  await checkBox('Allow simulated dispatch')
  await show(
    '15-host',
    'Linux host',
    'Choose a compatible simulated Linux host. Relay never asks for SSH keys.',
    3900,
  )
  await press('Link compute')
  await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
  await press('Run first job')
  checked(
    'sole ready pool is shown and selected',
    (await dialog.getByLabel('Compute pool').inputValue()) === 'linux' &&
      (await button('Queue job', dialog).isEnabled()),
  )
  await show(
    '16-queue',
    'Cedar',
    'Queue a bounded coding job on this pool. The fixture uses no model or private source.',
    4200,
  )
  await press('Queue job', dialog)
  await button('Select result').waitFor()
  const coding = (await get(cedar)).jobs[0]
  const result = await get(cedar, 'jobs/' + coding.id)
  checked(
    'Cedar tested two coding branches on its own pool',
    result.run.branches.length === 3 &&
      coding.placement.node_id === 'cedar-linux-1' &&
      result.run.checkpoints.length === 3,
  )
  await get(atlas, 'jobs/' + coding.id, 404)
  await show(
    '17-coding',
    'Branch comparison',
    'Inspect the test results before choosing an artifact. The two branches stay separate.',
  )
  await small('coding')
  await press('Inspect candidate-b')
  await press('Select result')
  await button('Approve exact revision').waitFor()
  const artifactRun = (await get(cedar, 'jobs/' + coding.id)).run
  checked('verified artifact selected', !!artifactRun.selected)
  if (!film) {
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      press('Download duration.py'),
    ])
    const hash = require('node:crypto').createHash('sha256')
    for await (const chunk of await download.createReadStream()) hash.update(chunk)
    checked(
      'selected file downloads without CI approval or publication',
      download.suggestedFilename() === 'duration.py' &&
        hash.digest('hex') === artifactRun.selected.sha256 &&
        !artifactRun.receipts.length,
    )
  }
  await confirm('Cancel job')
  await page.locator('.flStatus.cancelled').first().waitFor()
  await press('Open command palette')
  await act('Evidence', () => dialog.getByRole('option', { name: 'Evidence', exact: true }).click())
  await see('Archived trials, raw logs')
  await press('Native')
  await show(
    '18-evidence',
    'Native archive',
    'Earlier AWS trials show real Virtax continuity. This workspace demo used local compute only.',
    6200,
  )
  if (film) await film.finish()
  await nav('Compute')
  await press('Disconnect')
  await press('Unlink')
  await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
  checked(
    'unlink retains completed run history',
    (await get(cedar, 'jobs/' + coding.id)).job.status === 'cancelled',
  )
  await switchWorkspace('Atlas viewer')
  await button('Switch role').waitFor()
  await nav('Compute')
  await see('atlas-cluster-2')
  checked('viewer has no queue controls', !(await button('New job').count()))
  checked(
    'viewer cannot unlink or change access',
    !(await button('Disconnect').count()) && !(await button('Restore operator access').count()),
  )
  await choose('Atlas operator')
  await see('This profile is unavailable.')
  await nav('Atlas owner')
  await nav('Compute')
  await press('Restore operator access')
  await button('Revoke operator access').waitFor()
  await press('Disconnect')
  await press('Unlink')
  await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
  checked(
    'roles restored, both workspaces released',
    (await get('atlas-operator', 'workspace')).operator_enabled &&
      !(await get(atlas)).capacity.active &&
      !(await get(cedar)).capacity.active,
  )
  assert.deepEqual(errors, [])
  return { checks, errors, run_id: id, other_run_id: coding.id, receipt_id: saved.receipt_id }
}

async function main(film) {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({ viewport: desktop })
  try {
    if (film) await film.start(page)
    console.log(JSON.stringify(await trial(page, film), null, 2))
  } catch (error) {
    if (process.env.RELAY_CAPTURE_DIR)
      await page.screenshot({ path: path.join(process.env.RELAY_CAPTURE_DIR, 'failure.png') })
    throw error
  } finally {
    await browser.close()
  }
}
module.exports = main
if (require.main === module)
  main().catch((e) => {
    console.error(e)
    process.exitCode = 1
  })
