// Separate browser process. The QA model chooses one additional bounded journey.
// The browser sees only the running application. No candidate or test answers.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { createInterface } = require('node:readline')
const { existsSync, readFileSync } = require('node:fs')
const [python, probe] = process.argv.slice(2)
const probes = { 'all-2': ['all', 2], 'all-3': ['all', 3], 'pending-2': ['pending', 2] }
assert(Object.hasOwn(probes, probe))

async function exercise(browser, origin) {
  const context = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' })
  const page = await context.newPage()
  const errors = []
  await context.route('**/*', (route) => {
    const u = new URL(route.request().url())
    if (u.origin === origin && route.request().method() === 'GET') return route.continue()
    errors.push('Unexpected navigation')
    return route.abort()
  })
  page.on('pageerror', () => errors.push('App exception'))
  page.setDefaultTimeout(5500)
  await page.goto(origin)
  const filter = page.getByLabel('Status')
  const role = page.getByLabel('Test role', { exact: true })
  const exportButton = page.getByRole('button', { name: 'Export CSV' })
  const ready = () => page.locator('#filter:enabled').waitFor()
  const ids = async () =>
    await page
      .locator('tr[data-order]')
      .evaluateAll((rows) => rows.map((r) => r.dataset.order).join(', '))
  const samples = {}
  async function download(key, status, number) {
    await ready()
    await filter.selectOption(status)
    await ready()
    for (let i = 1; i < number; i++) {
      await page.getByRole('button', { name: 'Next', exact: true }).click()
      await ready()
    }
    const matched = await page.locator('#page').innerText()
    assert(matched.startsWith('Page ' + number + ' of '))
    const before = await ids()
    const [file] = await Promise.all([page.waitForEvent('download'), exportButton.click()])
    assert.equal(file.suggestedFilename(), 'orders-' + status + '.csv')
    const data = readFileSync(await file.path())
    assert(data.length > 0 && data.length < 4096)
    samples[key] = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(data)
    await ready()
    assert.equal(await ids(), before)
    return before
  }
  const first = await download('shipped', 'shipped', 1)
  const second = await download('second', 'shipped', 2)
  await download('pending', 'pending', 1)
  await download('empty', 'cancelled', 1)
  await download('challenge', ...probes[probe])
  await filter.selectOption('shipped')
  await ready()
  await role.selectOption('viewer')
  await ready()
  assert.equal(await page.locator('#export').isHidden(), true)
  assert.equal(await ids(), first)
  const denied = await context.request.get(
    origin + '/api?role=viewer&status=shipped&page=1&action=export',
    { maxRedirects: 0 },
  )
  assert.equal(denied.status(), 403)
  assert.equal((await denied.json()).csv, undefined)
  assert.deepEqual(errors, [])
  await context.close()
  return { samples, viewerCode: denied.status(), list: first + ' → ' + second }
}
async function main() {
  const exe = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].find((file) => existsSync(file))
  const browser = await chromium.launch({
    executablePath: exe,
    args: ['--disable-background-networking', '--disable-component-update'],
  })
  const child = spawn(python, ['-B', '-E', '-s', 'serve.py'], {
    stdio: ['ignore', 'pipe', 'ignore'],
    env: { LANG: 'en_US.UTF-8' },
  })
  const watchdog = setTimeout(() => child.kill(), 37000)
  try {
    const lines = createInterface({ input: child.stdout })
    const [url] = await Promise.race([
      once(lines, 'line'),
      once(child, 'exit').then(() => {
        throw Error('Order application stopped')
      }),
    ])
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/)
    process.stdout.write(JSON.stringify(await exercise(browser, new URL(url).origin)))
  } finally {
    clearTimeout(watchdog)
    if (child.exitCode === null && child.signalCode === null) child.kill()
    await browser.close()
  }
}
main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
