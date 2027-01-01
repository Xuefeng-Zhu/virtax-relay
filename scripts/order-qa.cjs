// Browser-level oracle. It never imports either candidate or reads a candidate filename.
// The controller gives us a disposable copy of one pre-reviewed, fixed order app.
const { chromium } = require('../web/node_modules/playwright')
const { spawn } = require('node:child_process')
const { existsSync, readFileSync } = require('node:fs')
const assert = require('node:assert/strict')
const { once } = require('node:events')
const { createInterface } = require('node:readline')
const [python, scope] = process.argv.slice(2)
assert(['page', 'matching'].includes(scope))
const header = 'Order ID,Customer,City,Status,Total,Items'
const shipped = [
  '1101,Pine Supply,Seattle,shipped,15.00,3',
  '1103,"River, Inc.",Portland,shipped,35.00,5',
  '1105,Cedar & Co,Spokane,shipped,55.00,7',
]
const pending = [
  '1102,青松贸易,Shanghai,pending,25.00,4',
  '1104,"Luna ""East""",Madrid,pending,45.00,6',
  '1106,Kite Studio,Tokyo,pending,65.00,8',
]
const results = { checks: [], samples: {}, viewerCode: null }
const check = (input, expected, after, passed = after === expected) =>
  results.checks.push({ group: 'Browser', input, expected, after, passed })
const ids = (rows) => rows.map((row) => row.split(',')[0]).join(', ')

async function verify(browser, host) {
  const context = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' })
  const errors = []
  await context.route('**/*', (route) => {
    if (new URL(route.request().url()).origin === host) return route.continue()
    errors.push('Unexpected request outside this preview')
    return route.abort()
  })
  const p = await context.newPage()
  p.setDefaultTimeout(5000)
  p.on('pageerror', (e) => errors.push(e.message))
  await p.goto(host)
  const visibleIds = async () =>
    (
      await p.locator('tr[data-order]').evaluateAll((rows) => rows.map((r) => r.dataset.order))
    ).join(', ')
  async function ready() {
    await p.locator('#filter:enabled').waitFor()
  }
  async function sample(key, input, source, offset = 0) {
    await ready()
    const [download] = await Promise.all([
      p.waitForEvent('download'),
      p.getByRole('button', { name: 'Export CSV' }).click(),
    ])
    assert.match(download.suggestedFilename(), /^orders-(shipped|pending|cancelled)\.csv$/)
    const bytes = readFileSync(await download.path())
    assert(bytes.length < 4096)
    const csv = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
    results.samples[key] = csv
    const expectedRows = scope === 'matching' ? source : source.slice(offset, offset + 2)
    const expectedBytes = [header, ...expectedRows, ''].join('\r\n')
    if (!source.length) {
      assert.equal(csv, expectedBytes)
      check(input, 'Header only', 'Header only')
    } else {
      check(input, ids(expectedRows), ids(csv.split('\r\n').slice(1, -1)), csv === expectedBytes)
    }
  }
  await ready()
  const first = await visibleIds()
  await sample('shipped', 'filter', shipped)
  await p.getByRole('button', { name: 'Next' }).click()
  await ready()
  const second = await visibleIds()
  await sample('second', 'pagination', shipped, 2)
  await p.getByLabel('Status').selectOption('pending')
  await sample('pending', 'format', pending)
  await p.getByLabel('Status').selectOption('cancelled')
  await sample('empty', 'empty', [])
  await p.getByLabel('Status').selectOption('shipped')
  await ready()
  await p.getByLabel('Test role').selectOption('viewer')
  await ready()
  assert.equal(await p.locator('#export').isVisible(), false)
  assert.equal(await visibleIds(), first)
  const denied = await context.request.get(
    host + '/api?role=viewer&status=shipped&page=1&action=export',
    { maxRedirects: 0 },
  )
  results.viewerCode = denied.status()
  assert.equal(denied.status(), 403)
  assert.equal((await denied.json()).csv, undefined)
  check('access', 'Hidden + HTTP 403', 'Hidden + HTTP 403')
  check('list', '1101, 1103 → 1105', first + ' → ' + second)
  assert.deepEqual(errors, [])
  await context.close()
}
async function main() {
  const systemBrowser = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].find((path) => existsSync(path))
  const options = systemBrowser ? { executablePath: systemBrowser } : {}
  const browser = await chromium.launch({
    ...options,
    args: ['--disable-background-networking', '--disable-component-update'],
  })
  const server = spawn(python, ['-B', '-E', '-s', 'serve.py'], {
    stdio: ['ignore', 'pipe', 'inherit'],
    env: { LANG: 'en_US.UTF-8' },
  })
  const timer = setTimeout(() => server.kill(), 36000)
  try {
    const input = createInterface({ input: server.stdout })
    const [line] = await Promise.race([
      once(input, 'line'),
      once(server, 'exit').then(() => {
        throw Error('Preview did not start')
      }),
    ])
    assert.match(line, /^http:\/\/127\.0\.0\.1:\d+\/$/)
    await verify(browser, new URL(line).origin)
    process.stdout.write(JSON.stringify(results))
  } finally {
    clearTimeout(timer)
    if (server.exitCode === null && server.signalCode === null) server.kill()
    await browser.close()
  }
}
main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
