// Local, fresh Atlas demo only. No project credentials or external traffic.
const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const crypto = require('node:crypto')
const { chromium } = require('../web/node_modules/playwright')
const port = Number(process.argv[2])
assert(
  Number.isInteger(port) && port > 1024 && port < 65536 && process.argv[3],
  'node scripts/browser-blueprints.cjs PORT NEW_EVIDENCE_DIR',
)
const origin = 'http://127.0.0.1:' + port
const dir = path.resolve(process.argv[3])
fs.mkdirSync(dir)
async function run() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  const p = await browser.newPage({
    viewport: { width: 1440, height: 940 },
    acceptDownloads: true,
    serviceWorkers: 'block',
  })
  const errors = [],
    writes = []
  p.setDefaultTimeout(30000)
  p.on('pageerror', (e) => errors.push(e.message))
  p.on('response', (r) => {
    if (r.status() >= 400) errors.push(r.status() + ' ' + new URL(r.url()).pathname)
  })
  await p.route('**/*', (route) => {
    const req = route.request(),
      url = new URL(req.url())
    if (url.origin !== origin) {
      errors.push('Non-local request blocked')
      return route.abort()
    }
    if (req.method() === 'POST') writes.push(url.pathname)
    return route.continue()
  })
  const txt = (name) => p.getByText(name, { exact: true }).first()
  const click = (name) => txt(name).click()
  const capture = async (name, width = 1440, locator) => {
    await p.setViewportSize({ width, height: width === 390 ? 844 : width === 320 ? 740 : 940 })
    await p.evaluate(() => document.fonts.ready)
    if (locator) await locator.scrollIntoViewIfNeeded()
    await p.waitForTimeout(250)
    assert(await p.evaluate(() => document.body.scrollWidth <= innerWidth), name + ' overflow')
    await p.screenshot({ path: path.join(dir, name + '.png') })
    console.log('PASS', name)
  }
  try {
    await p.goto(origin)
    await txt('Open projects').waitFor()
    await capture('01-landing')
    await click('Open projects')
    await p.waitForURL(origin + '/?profile=atlas-owner#/projects')
    const catalog = await p.evaluate(async () =>
      (await fetch('/api/factory', { headers: { 'X-Relay-Profile': 'atlas-owner' } })).json(),
    )
    assert.equal(catalog.connection?.mode, 'simulation')
    assert.equal(catalog.connection.repo, 'sample/durations')
    assert.equal(catalog.blueprints.length, 4, 'Use a fresh Atlas ledger')
    await click('Compute')
    await click('Add compute')
    await p.getByRole('button', { name: 'Inspect Atlas Linux' }).click()
    await p.getByLabel('Select atlas-linux-1').check()
    assert(await txt('Link compute').isDisabled())
    await p.getByLabel('Allow simulated dispatch').check()
    await capture('02-consent')
    await click('Link compute')
    await p.getByRole('dialog').waitFor({ state: 'hidden' })
    await click('Blueprints')
    await click('Bug Fix')
    await p.getByLabel('Run deadline').selectOption('10')
    await click('Save version 2')
    await txt('Version 2 saved. Existing tasks are unchanged.').waitFor()
    const versions = p.getByLabel('Version history')
    await versions.selectOption({ index: 1 })
    assert(!(await txt('Save version 3').count()))
    await versions.selectOption({ index: 0 })
    await capture('03-version')
    await capture('04-blueprint-mobile', 390)
    await p.setViewportSize({ width: 1440, height: 940 })
    const digest = await versions.inputValue()
    const before = writes.length
    assert.match(digest, /^[a-f0-9]{64}$/)
    await click('Use this version')
    await p.waitForURL(origin + '/?profile=atlas-owner#/tasks/new?factory=' + digest)
    const project = p.getByRole('combobox', { name: 'Project', exact: true })
    const requirement = p.getByRole('textbox', { name: 'Requirement', exact: true })
    const create = p.getByRole('button', { name: 'Create task', exact: true })
    await project.waitFor()
    assert.equal(await project.inputValue(), 'ms')
    assert.equal(await p.locator('form :is(input,select,textarea)').count(), 2)
    assert.equal(await requirement.inputValue(), '')
    assert(await create.isDisabled())
    const request = 'Parse the ftn alias as a 14-day duration.'
    await requirement.fill(request)
    await create.and(p.locator(':enabled')).waitFor()
    await capture('04a-blueprint-task')
    assert.equal(writes.length, before)
    const [response] = await Promise.all([
      p.waitForResponse(
        (r) => r.request().method() === 'POST' && r.url() === origin + '/api/workstreams',
      ),
      create.click(),
    ])
    assert(response.ok())
    const pinned = await response.json()
    await txt('Approve spec').waitFor()
    assert(p.url().endsWith('#/tasks/' + pinned.id))
    assert.match(await p.locator('.fpBound').innerText(), /Bug Fix · v2/i)
    assert.deepEqual(writes.slice(before), ['/api/workstreams'])
    assert.equal(pinned.versions.length, 1)
    const v = pinned.versions[0]
    assert.equal(v.factory.digest, digest)
    assert.equal(v.factory.code, 'bug')
    assert.equal(v.factory.version, 2)
    assert.equal(v.factory.minutes, 10)
    assert.equal(v.factory.repairs, 1)
    assert.equal(v.repair, true)
    assert.equal(v.factory.pool, 'linux')
    assert.equal(v.pool_id, 'linux')
    assert.equal(v.pool_generation, 1)
    assert.equal(v.request, request)
    assert(!('requirement' in v))
    assert(!v.github)
    assert.equal(v.stage, 'review')
    assert.equal(v.approved_by, null)
    assert.equal(v.run_id, null)
    assert.deepEqual(pinned.task.run_ids, [])
    await capture('04b-pinned-plan')
    await click('Settings')
    await p.getByRole('link', { name: /GitHub · repository access/ }).click()
    await txt('Start from an issue').waitFor()
    await capture('05-simulation')
    await click('Start from an issue')
    await p.getByLabel('Factory blueprint').selectOption({ label: 'Bug Fix · v2 · Linux host' })
    await p.getByLabel(/Link sample/).check()
    await click('Import issue')
    await txt('#1 · Support ftn as a 14-day duration').waitFor()
    await capture('06-issue')
    await click('Save spec')
    await txt('Approve spec').waitFor()
    const task = p.url()
    assert.match(task, /tasks\/ws_[0-9a-f]{32}$/)
    assert(!task.endsWith('/' + pinned.id))
    await p.reload()
    await txt('Approve spec').waitFor()
    assert.match(await p.locator('.fpBound').innerText(), /Bug Fix · v2/i)
    await capture('07-plan')
    await click('Approve spec')
    await txt('Run candidates').waitFor()
    await capture('08-approved')
    await click('Run candidates')
    await txt('Select B for export').waitFor()
    assert.equal(await txt('Select A for export').count(), 0)
    await capture('09-results')
    await click('Select B for export')
    await txt('Download PR draft').waitFor()
    await capture('10-selection')
    const download = p.waitForEvent('download')
    await click('Download PR draft')
    const file = path.join(dir, 'draft.zip')
    await (await download).saveAs(file)
    const root = path.resolve(__dirname, '..')
    const python = ['.venv-sqlite', '.venv']
      .map((env) => path.join(root, env, 'bin', 'python'))
      .find((bin) => fs.existsSync(bin)) ?? 'python3'
    execFileSync(python, ['-BS', '-m', 'scripts.verify_workstream', file], {
      cwd: root,
      stdio: 'inherit',
    })
    assert(!writes.some((url) => url.endsWith('/publication')))
    await click('Review destination')
    const publish = txt('Create simulated PR')
    await publish.waitFor()
    assert(await publish.isDisabled())
    assert.equal(await txt('Create pull request').count(), 0)
    const panel = p.locator('.fpPublish')
    await capture('11-review', 1440, panel)
    await capture('12-mobile', 320, panel)
    await p.getByLabel(/Simulate creating/).focus()
    await p.keyboard.press('Space')
    assert(await publish.isEnabled())
    await publish.click()
    await txt('Check status').waitFor()
    await capture('13-receipt', 390, panel)
    await click('Check status')
    await panel.locator('button:enabled').waitFor()
    await p.reload()
    await click('Review destination')
    await txt('Check status').waitFor()
    assert.equal(p.url(), task)
    assert((await panel.innerText()).includes('Simulated PR #1 · open'))
    await capture('14-confirmed', 1440, panel)
    assert.equal(writes.filter((url) => url.endsWith('/publication')).length, 1)
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify(
        {
          blueprintTask: pinned.id,
          blueprintDigest: digest,
          task,
          sha256: crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex'),
          writes,
          errors,
        },
        null,
        2,
      ),
    )
  } catch (e) {
    await p.screenshot({ path: path.join(dir, 'stop.png') })
    console.log(errors, (await p.locator('body').innerText()).slice(0, 690))
    throw e
  } finally {
    await browser.close()
  }
}
run().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
