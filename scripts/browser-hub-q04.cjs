// Run through python -m scripts.hub_ui_q04 only. All identities are disposable.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('../web/node_modules/playwright')
const { origin, domain, pin, owner, work, pid, out } = JSON.parse(fs.readFileSync(0, 'utf8'))
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/)
assert.match(domain, /^relaypreview\.test:\d+$/)
assert.match(pin, /^[a-zA-Z0-9+/]{43}=$/)
assert.match(pid, /^project_[0-9a-f]{32}$/)
const expected = [
  'plan', 'approve_plan', 'share_preview', 'ticket', 'accept', 'approve_compensation',
  'approve_plan', 'share_preview', 'accept', 'open_pr', 'check_pr', 'approve_deployment', 'close',
]
const report = { scope: 'Local Q04, controlled workers and synthetic external services',
  states: [], writes: [], errors: [], passed: false }
const file = name => path.join(out, name)
const task = 'Verify shipment receipts'

async function guard(context) {
  context.on('weberror', () => report.errors.push('Browser exception'))
  context.on('response', r => {
    if (r.status() >= 400) report.errors.push('HTTP ' + r.status())
  })
  await context.routeWebSocket('**/*', socket => {
    report.errors.push('Unexpected WebSocket')
    return socket.close()
  })
  await context.route('**/*', route => {
    const req = route.request(), url = new URL(req.url()), method = req.method()
    if (url.origin === origin && method === 'GET') return route.continue()
    const prefix = '/api/hub/projects/' + pid + '/'
    if (url.origin === origin && method === 'POST' && req.headers()['idempotency-key'] &&
        req.headers().authorization === 'Bearer ' + owner && url.pathname.startsWith(prefix)) {
      const resource = url.pathname.slice(prefix.length)
      const action = /^preview\/fixed\/[\w-]+\/ticket$/.test(resource) ? 'ticket' :
        /^(tasks|incidents|deployments)\/[\w-]+\/actions$/.test(resource) && req.postDataJSON().action
      if (action && action === expected[report.writes.length]) {
        report.writes.push(action)
        return route.continue()
      }
    }
    if (url.protocol === 'https:' && url.host.slice(48) === '.' + domain &&
        /^[a-f0-9]{48}$/.test(url.hostname.slice(0, 48)) && !url.search && !req.headers().authorization &&
        ['GET /', 'GET /favicon.ico', 'POST /__relay/redeem', 'POST /orders'].includes(method + ' ' + url.pathname)) {
      return route.continue()
    }
    report.errors.push('Blocked unexpected ' + method)
    return route.abort()
  })
}

async function advance(...steps) {
  for (const step of steps) {
    fs.writeFileSync(path.join(work, 'request-' + step), '', { flag: 'wx' })
    const deadline = Date.now() + 18000
    while (!fs.existsSync(path.join(work, 'completed-' + step))) {
      assert(Date.now() < deadline, 'Local worker timeout at ' + step)
      await new Promise(resolve => setTimeout(resolve, 50))
    }
  }
}

async function journey(page) {
  const role = (kind, name) => page.getByRole(kind, { name, exact: true })
  const btn = name => role('button', name)
  const link = name => role('link', name)
  const tab = name => role('navigation', 'Project').getByRole('link', { name, exact: true })
  const text = name => page.getByText(name, { exact: true }).filter({ visible: true }).first()
  const seen = name => text(name).waitFor()
  const mark = async name => {
    await page.evaluate(() => document.fonts.ready)
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await page.screenshot({ path: file(name + '.png'), animations: 'disabled' })
    report.states.push(name)
  }
  const confirm = async (label, state) => {
    await btn(label).click()
    const dialog = role('alertdialog', label)
    await dialog.waitFor()
    if (state) await mark(state)
    await dialog.getByRole('button', { name: 'Confirm ' + label.toLowerCase(), exact: true }).click()
    await dialog.waitFor({ state: 'hidden' })
  }
  const refresh = async (...steps) => {
    await advance(...steps)
    await btn('Refresh Record').click()
  }
  const share = async (step, state) => {
    await confirm('Share preview', state)
    await seen('Preparing preview')
    await advance(step)
    await link('Reviews').click()
  }

  await page.goto(origin)
  await page.getByLabel('Access token', { exact: true }).fill(owner)
  await btn('Sign in').click()
  await text('Northwind Orders').click()
  await seen(task)
  await seen('redis')
  await mark('01-overview')
  await tab('Services').click()
  await seen('Declared dependency')
  const map = role('region', 'Service map')
  assert.equal(await map.getByRole('link').count(), 6)
  await mark('02-service-topology')
  await map.getByText('api', { exact: true }).click()
  await seen(task)
  await mark('03-service-detail')
  await text(task).click()
  await btn('Start planning').waitFor()
  await mark('04-task')
  await confirm('Start planning', '05-allocate')
  await seen('Planning')
  await refresh('fork')
  await seen('Development Base · v42')
  await btn('Approve plan').waitFor()
  await mark('06-task-base')
  await confirm('Approve plan')
  await page.getByLabel('Instruction', { exact: true }).waitFor()
  await refresh('agent3', 'qa3')
  await btn('Share preview').waitFor()
  await btn('Changes').click()
  await page.getByText(/def test_dispatch_once/).first().waitFor()
  await mark('07-changes')
  await btn('Tests').click()
  await seen('Order 1105 replay')
  await mark('08-tests')
  await share('preview3', '09-share')
  await seen(task)
  await mark('10-inbox')
  await text(task).click()
  await btn('Accept candidate').waitFor()
  await btn('Review v1').waitFor()
  assert.equal(await btn('Open pull request').count(), 0)
  await mark('11-versioned-preview')
  const next = page.context().waitForEvent('page', { timeout: 8000 })
  await btn('Review v1').click()
  const guest = await next
  guest.setDefaultTimeout(8000)
  await guest.getByText('No orders').waitFor()
  assert.equal(await guest.evaluate(() => window.opener), null)
  assert.equal(await guest.evaluate(() => document.cookie), '')
  assert.equal(new URL(guest.url()).search, '')
  await guest.screenshot({ path: file('sample-before.png') })
  await guest.getByRole('button', { name: 'Add order' }).click()
  await guest.getByText('Order 1105').waitFor()
  await guest.reload()
  await guest.getByText('Order 1105').waitFor()
  assert(await guest.getByRole('button', { name: 'Order added' }).isDisabled())
  await guest.screenshot({ path: file('sample-after.png') })
  await guest.close()
  await confirm('Accept candidate', '12-accept')
  await btn('Open pull request').waitFor()
  await mark('13-accepted')

  await advance('incident')
  await tab('Incidents').click()
  await seen('missing order')
  await mark('14-incident')
  await text('missing order').click()
  await seen('16 records')
  await seen('Succeeded')
  await seen('P1')
  assert.equal(await btn('Close incident').count(), 0)
  await mark('15-recovery')
  await confirm('Approve compensation', '16-business-approval')
  await seen('Executing')
  await refresh('settle')
  await seen('16 of 16 compensation receipts confirmed')
  assert.equal(await btn('Close incident').count(), 0)
  await mark('17-reconciled')
  await link('Open repair task').click()
  await seen('Planning')
  await refresh('repair-fork')
  await btn('Approve plan').waitFor()
  await mark('18-repair-task')
  await confirm('Approve plan')
  await page.getByLabel('Instruction', { exact: true }).waitFor()
  await refresh('repair-agent', 'repair-qa')
  await btn('Share preview').waitFor()
  await btn('Changes').click()
  await page.getByText(/return existing_receipt/).first().waitFor()
  await mark('19-guard')
  await btn('Tests').click()
  await seen('Order 1105 replay')
  await mark('20-regression')
  await share('repair-preview')
  await page.getByRole('link', { name: /Repair / }).click()
  await confirm('Accept candidate')
  await confirm('Open pull request', '21-repair-accepted')
  await seen('Delivering')
  await refresh('repair-deliver')
  await confirm('Check pull request')
  await seen('Delivering')
  await refresh('repair-check')
  await seen('Merged')
  await mark('22-repair-merged')

  await advance('release')
  await link('Reviews').click()
  await seen('Approve production revision')
  await mark('23-release-inbox')
  await text('Approve production revision').click()
  await btn('Approve deployment').waitFor()
  const image = await page.locator('.hubFacts div').filter({
    has: page.getByText('Source image', { exact: true }),
  }).locator('dd').innerText()
  assert.match(image, /^sha256:[0-9a-f]{64}$/)
  await mark('24-release-evidence')
  await confirm('Approve deployment', '25-deployment-gate')
  await seen('Queued')
  assert.equal(await page.getByText(/Verified running image/).count(), 0)
  await refresh('deploy')
  await seen('Deployed')
  await seen('Verified running image · ' + image)
  await mark('26-release-verified')
  await advance('verify')
  await tab('Incidents').click()
  await text('missing order').click()
  await seen('Closure checks complete.')
  await mark('27-recovery-checks')
  await confirm('Close incident')
  await seen('Closed')
  await mark('28-closed')
  await tab('Overview').click()
  await seen('No open incidents')
  await seen('Merged')
  await mark('29-overview-result')
  assert.equal(report.states.length, 29)
  assert.deepEqual(report.writes, expected)
  assert.deepEqual(report.errors, [])
}

async function main() {
  const browser = await chromium.launch({ channel: 'chrome', args: [
    '--disable-background-networking', '--host-resolver-rules=MAP *.relaypreview.test 127.0.0.1',
    '--ignore-certificate-errors-spki-list=' + pin,
  ] })
  try {
    report.browser = browser.version()
    const page = await browser.newPage({ viewport: { width: 1600, height: 900 }, serviceWorkers: 'block' })
    page.setDefaultTimeout(8000)
    await guard(page.context())
    await journey(page)
    report.passed = true
  } finally {
    fs.writeFileSync(file('browser.json'), JSON.stringify(report, null, 2) + '\n')
    await browser.close()
  }
}

main().catch(error => {
  console.error(String(error.stack).replaceAll(owner, '[redacted]').slice(0, 600))
  process.exitCode = 1
})
