// Start a fresh ./demo --cloud --port 18766. No endpoints outside that loopback controller.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { readFileSync } = require('node:fs')
const { execFileSync } = require('node:child_process')
const path = require('node:path')
const port = process.argv[2] || '18766'
assert(/^\d{4,5}$/.test(port) && +port <= 65535 && +port >= 1024)
const base = 'http://127.0.0.1:' + port
const capture = process.env.RELAY_CAPTURE_DIR

async function trial(page) {
  const errors = [],
    blocked = [],
    checks = []
  page.setDefaultTimeout(9000)
  page.on('pageerror', (e) => errors.push(e.message))
  await page.route('**/*', (r) => {
    const u = new URL(r.request().url())
    if (u.origin !== base || u.pathname.startsWith('/connect/')) {
      blocked.push(u.pathname)
      return r.abort()
    }
    return r.continue()
  })
  const ok = (test, condition) => {
    assert(condition, test)
    checks.push(test)
  }
  const button = (name) => page.getByRole('button', { name, exact: true })
  const link = (name) => page.getByRole('link', { name, exact: true })
  const click = (name) => button(name).click()
  const wait = (name) => button(name).waitFor()
  const widths = async (name) => {
    await page.evaluate(() => document.fonts.ready)
    for (const width of [390, 320, 1440]) {
      await page.setViewportSize({ width, height: width === 1440 ? 1250 : 844 })
      await page.evaluate(
        () =>
          new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))),
      )
      ok(
        name + ' fits ' + width,
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <= innerWidth &&
            [
              ...document.querySelectorAll('.ovLinks a, [role="dialog"], [role="alertdialog"]'),
            ].every((n) => n.getBoundingClientRect().right <= innerWidth + 1),
        ),
      )
      if (capture)
        await page.screenshot({
          path: path.join(capture, name + '-' + width + '.png'),
          animations: 'disabled',
          fullPage: width !== 1440,
        })
    }
  }
  const openTemplates = async () => {
    await button('Open command palette').press('Enter')
    const palette = page.getByRole('dialog', { name: 'Command palette' })
    await palette.getByRole('combobox').fill('Templates')
    await palette.getByRole('option', { name: 'Templates', exact: true, selected: true }).waitFor()
    await page.keyboard.press('Enter')
    await page.locator('.tm .panelHead').first().waitFor()
  }
  const switchTo = async (name) => {
    await click('Switch role')
    await page.getByRole('menuitem', { name, exact: true }).click()
    await openTemplates()
  }
  const cli = (...args) =>
    JSON.parse(
      execFileSync('./relay', ['--port', port, '--profile', 'atlas-viewer', ...args, '--json'], {
        cwd: path.resolve(__dirname, '..'),
        env: { PATH: process.env.PATH, PYTHONDONTWRITEBYTECODE: '1' },
        timeout: 10000,
        encoding: 'utf8',
      }),
    )
  const save = async () => {
    const p = page.waitForEvent('download')
    await click('Download report')
    const file = await p
    const bytes = readFileSync(await file.path())
    const body = JSON.parse(bytes)
    const sha = createHash('sha256').update(bytes).digest('hex')
    const run = cli('template-status', page.url().split('/').pop())
    ok(
      'CLI matches download ' + run.run_id + ' g' + run.generation,
      sha === run.artifact_hash &&
        body.input_hash === run.input_hash &&
        body.digest === run.digest &&
        body.report.passed === run.passed,
    )
    if (capture) await file.saveAs(path.join(capture, run.run_id + '-g' + run.generation + '.json'))
    return { body, sha, run }
  }
  const start = async (qty) => {
    await click('Run template')
    await page.getByLabel('Received 1', { exact: true }).fill(String(qty))
    await click('Start run')
    await wait('Resume')
    return page.url().split('/').pop()
  }
  async function finish() {
    await click('Resume')
    await wait('Download report')
    return save()
  }
  await page.goto(base)
  await link('Sample workspaces').click()
  await link('Atlas owner').click()
  await wait('Add compute')
  await openTemplates()
  await click('New template')
  await page.getByLabel('Template name', { exact: true }).fill('office-stock')
  await widths('01-draft')
  await click('Save draft')
  await click('Review draft')
  await widths('02-review')
  await click('Activate version')
  await wait('Run template')
  ok('cannot run before consent', await button('Run template').isDisabled())
  await link('Fleet').click()
  await click('Add compute')
  await click('Inspect Atlas cluster')
  await page.getByLabel('Select atlas-cluster-2').check()
  await page.getByLabel('Allow simulated dispatch').check()
  await click('Link compute')
  await wait('Run first job')
  await switchTo('Atlas operator')
  ok(
    'operator cannot review or modify',
    (await button('New version').count()) === 0 && (await button('New template').count()) === 0,
  )
  await click('Run template')
  await page.getByLabel('Received 1', { exact: true }).fill('10001')
  ok('over limit denied', await button('Start run').isDisabled())
  await page.getByLabel('Received 1', { exact: true }).fill('18')
  await widths('03-input')
  await click('Start run')
  await wait('Resume')
  const first = page.url()
  const id = first.split('/').pop()
  await page.reload()
  await wait('Resume')
  await widths('04-paused')
  const paused = cli('template-status', id)
  ok(
    'paused on original inputs',
    paused.version === 1 && paused.completed === 1 && paused.status === 'paused',
  )
  await switchTo('Atlas owner')
  await click('New version')
  await page.getByLabel('Total shortage limit', { exact: true }).fill('1')
  await click('Save draft')
  await click('Review draft')
  await click('Activate version')
  await wait('New version')
  await widths('05-versions')
  await switchTo('Atlas operator')
  await page.locator('a[href="#/templates/' + id + '"]').click()
  await wait('Resume')
  ok('operator returns to same run', page.url() === first)
  const v1 = await finish()
  ok(
    'retains v1 after v2',
    v1.body.version === 1 && v1.body.report.passed && paused.digest === v1.body.digest,
  )
  await widths('06-verified')
  await click('Restore checkpoint')
  await click('Confirm restore')
  await wait('Resume')
  const replay = await finish()
  ok('same content after restore', v1.sha === replay.sha && replay.run.generation === 2)
  await link('Back to templates').click()
  await start(18)
  const fail = await finish()
  ok(
    'same inputs with new limit fail',
    fail.body.version === 2 &&
      !fail.body.report.passed &&
      fail.body.input_hash === v1.body.input_hash,
  )
  await widths('07-exception')
  await link('Back to templates').click()
  await start(19)
  const pass = await finish()
  ok(
    'one changed quantity changes result',
    pass.body.report.passed &&
      fail.sha !== pass.sha &&
      fail.body.digest === pass.body.digest &&
      fail.body.input_hash !== pass.body.input_hash,
  )
  await widths('08-changed')
  await switchTo('Atlas viewer')
  ok(
    'viewer cannot dispatch',
    !(await button('Run template').count()) && !(await button('New template').count()),
  )
  const list = cli('templates')
  ok(
    'CLI and UI show same three runs',
    list.runs.length === 3 && (await page.locator('.tmRun').count()) === 3,
  )
  await page.goto(list.runs[0].url)
  await wait('Download report')
  ok(
    'CLI link opens read only',
    !(await button('Restore checkpoint').count()) && (await save()).sha === pass.sha,
  )
  await click('Switch role')
  await page.getByRole('menuitem', { name: 'Switch workspace', exact: true }).click()
  await page.waitForURL(base + '/#profiles')
  await link('Cedar owner').click()
  await openTemplates()
  ok(
    'second workspace empty',
    !(await page.locator('.tmRun').count()) && !(await button('Run template').count()),
  )
  ok('no runtime error', errors.length === 0)
  ok('no network outside local controller', blocked.length === 0)
  console.log(
    JSON.stringify(
      {
        checks: checks.length,
        verified: checks,
        results: [v1, replay, fail, pass].map((r) => r.run),
      },
      null,
      2,
    ),
  )
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({ viewport: { width: 1440, height: 940 } })
  try {
    await trial(page)
  } catch (e) {
    if (capture)
      await page.screenshot({ path: path.join(capture, 'interrupted.png'), fullPage: true })
    console.error(page.url(), (await page.locator('body').innerText()).slice(0, 950))
    throw e
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
