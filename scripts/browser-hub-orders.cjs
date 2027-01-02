// Parent: tests/hub_browser_oci.py. Only the disposable Hub and its exact HTTPS preview origins.
const assert = require('node:assert/strict')
const { isDeepStrictEqual } = require('node:util')
const { createInterface } = require('node:readline')
const { chromium } = require('../web/node_modules/playwright')

const labels = {
  plan: 'Start planning', approve_plan: 'Approve plan', share_preview: 'Share preview',
  accept: 'Accept candidate', open_pr: 'Open pull request', check_pr: 'Check pull request',
  approve_deployment: 'Approve deployment', approve_compensation: 'Approve compensation',
  close: 'Close incident',
}

async function run(browser, watch) {
  const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]()
  const read = async () => JSON.parse((await input.next()).value)
  const reply = result => process.stdout.write(JSON.stringify({ ok: true, result }) + '\n')
  const { origin, pid, developer, owner, domain } = await read()
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/)
  assert.match(domain, /^relaypreview\.test:\d+$/)
  assert.match(pid, /^project_[0-9a-f]{32}$/)
  const prefix = '/api/hub/projects/' + pid + '/'
  let expected, preview, failed = false, repair = false

  async function login(token) {
    const p = await browser.newPage({
      viewport: { width: 1600, height: 900 }, serviceWorkers: 'block', reducedMotion: 'reduce',
    })
    p.setDefaultTimeout(10000)
    const context = p.context()
    context.on('weberror', () => { failed = true })
    context.on('response', r => { if (r.status() >= 400) failed = true })
    await context.routeWebSocket('**/*', socket => { failed = true; return socket.close() })
    await context.route('**/*', route => {
      const req = route.request()
      if (req.method() === 'GET' && new URL(req.url()).origin === origin) return route.continue()
      if (expected && req.method() === 'POST' && req.url() === origin + expected.path &&
          req.headers()['idempotency-key'] && req.headers().authorization === 'Bearer ' + token &&
          isDeepStrictEqual(req.postDataJSON(), expected.body)) {
        expected = null
        return route.continue()
      }
      if (preview && !expected && !req.headers().authorization) {
        if (!preview.redeemed && req.method() === 'POST' && req.url() === preview.target + '/__relay/redeem' &&
            /^ticket=[-_a-zA-Z0-9]{43}$/.test(req.postData())) {
          preview.redeemed = true
          return route.continue()
        }
        if (preview.redeemed && req.method() === 'GET' &&
            [preview.target + '/', preview.target + '/orders'].includes(req.url())) return route.continue()
      }
      failed = true
      return route.abort()
    })
    await p.goto(origin)
    await p.getByLabel('Access token', { exact: true }).fill(token)
    await p.getByRole('button', { name: 'Sign in', exact: true }).click()
    await p.getByText('Northwind', { exact: true }).first().click()
    await p.getByText('api', { exact: true }).first().waitFor()
    return p
  }

  let page = await login(developer)
  const role = (kind, name) => page.getByRole(kind, { name, exact: true })
  const text = name => page.getByText(name, { exact: true }).filter({ visible: true }).first()
  const button = name => role('button', name)
  const tab = name => role('navigation', 'Project').getByRole('link', { name, exact: true }).click()
  const refresh = () => button('Refresh Record').click()
  const map = () => role('region', 'Service map')
  const incident = async () => {
    await tab('Incidents')
    await text('missing order').click()
    await text('16 records').waitFor()
  }
  async function review(title) {
    await role('link', 'Reviews').click()
    await button('Refresh Reviews').click()
    await text(title).click()
  }
  async function checks() {
    await button('Changes').click()
    await page.locator('.hubDesk pre').filter({ hasText: 'api.py' }).waitFor()
    await button('Tests').click()
    const qa = role('region', 'QA results')
    await qa.getByText('QA results · 7 of 7 passed', { exact: true }).waitFor()
    assert.equal(await qa.getByRole('listitem').count(), 7)
  }

  async function viewPreview({ target, candidate, digest, version }) {
    const host = new URL(target)
    assert.equal(host.origin, target)
    assert.equal(host.protocol, 'https:')
    assert.match(host.host.slice(0, 48), /^[a-f0-9]{48}$/)
    assert.equal(host.host.slice(48), '.' + domain)
    assert.match(candidate, /^[a-z0-9_]+$/)
    assert.match(digest, /^[a-f0-9]{64}$/)
    await review(repair ? 'Repair missing order' : 'Shipped order count')
    if (repair) await checks()
    await button('Preview').click()
    assert.equal(await page.getByLabel('Candidate', { exact: true }).inputValue(), candidate)
    expected = { path: prefix + 'preview/fixed/' + candidate + '/ticket', body: { digest } }
    preview = { target, redeemed: false }
    const [guest] = await Promise.all([
      page.context().waitForEvent('page', { timeout: 10000 }),
      button('Review v' + version).click(),
    ])
    try {
      guest.setDefaultTimeout(12000)
      await guest.getByRole('heading', { name: 'Northwind Orders', exact: true }).waitFor()
      assert(!expected && preview.redeemed)
      assert.equal(guest.url(), target + '/')
      assert.equal(await guest.evaluate(() => window.opener), null)
      assert.equal(await guest.evaluate(() => document.cookie), '')
      await guest.getByText('API v42', { exact: true }).waitFor()
      assert.deepEqual(await guest.getByRole('cell').allTextContents(), ['1121', 'shipped'])
      if (watch) await guest.waitForTimeout(1600)
      const response = await guest.goto(target + '/orders')
      assert.equal(response.status(), 200)
      assert.equal(response.url(), target + '/orders')
      const { version: api_version, shipped_count, orders } = await response.json()
      if (watch) await guest.waitForTimeout(1600)
      return { api_version, shipped_count, orders }
    } finally {
      await guest.close()
      preview = null
    }
  }

  async function act(command) {
    const { step, body, image } = command
    switch (step) {
      case 'new_task':
        await tab('Services')
        await map().getByText('api', { exact: true }).click()
        await button('New task').click()
        await page.getByLabel('Task name', { exact: true }).fill(body.name)
        await page.getByLabel('Description', { exact: true }).fill(body.description)
        await button('Create task').click()
        return text(body.name).waitFor()
      case 'approve_plan':
      case 'check_pr':
        await refresh()
        break
      case 'share_preview':
        await refresh()
        await button('Share preview').waitFor()
        await checks()
        break
      case 'view_preview':
        return viewPreview(command)
      case 'pr.merged':
        await refresh()
        return text('Merged').waitFor()
      case 'approve_deployment':
        await review(repair ? 'Approve production revision' : 'Approve first production launch')
        break
      case 'launch.deployed':
      case 'release.deployed':
        await refresh()
        await text('Deployed').waitFor()
        await text('Verified running image · ' + image).waitFor()
        await tab('Services')
        await text('Declared dependency').waitFor()
        assert.equal(await map().getByRole('link').count(), 6)
        return
      case 'repair.authorized':
        repair = true
        await incident()
        await text('P1').waitFor()
        await role('link', 'Open repair task').click()
        return text('Planning').waitFor()
      case 'approve_compensation':
        await incident()
        break
      case 'close':
        await refresh()
        await text('16 of 16 compensation receipts confirmed').waitFor()
        await text('Closure checks complete.').waitFor()
        break
      case 'incident.closed':
        await text('Closed').waitFor()
        await tab('Overview')
        await text('No open incidents').waitFor()
        return text('Merged').waitFor()
    }
    const label = labels[step]
    assert(label)
    await button(label).click()
    const dialog = role('alertdialog', label)
    await dialog.getByRole('button', { name: 'Confirm ' + label.toLowerCase(), exact: true }).click()
    await dialog.waitFor({ state: 'hidden' })
    const next = {
      plan: 'Planning', share_preview: 'Preparing preview', accept: 'Accepted',
      open_pr: 'Delivering', check_pr: 'Delivering', approve_deployment: 'Queued',
      approve_compensation: 'Executing', close: 'Closed',
    }
    if (next[step]) await text(next[step]).waitFor()
    if (step === 'approve_plan') await page.getByLabel('Instruction', { exact: true }).waitFor()
  }

  reply()
  for (;;) {
    const command = await read()
    if (command.step === 'end') {
      assert(!failed)
      return reply()
    }
    if (command.path) {
      assert(command.path.startsWith(prefix))
      expected = command
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === origin + command.path && r.request().method() === 'POST'),
        act(command),
      ])
      assert.equal(response.status(), 200)
      assert(!expected && !failed)
      const result = await response.json()
      if (command.step === 'new_task') {
        await page.context().close()
        page = await login(owner)
        await text(command.body.name).click()
      }
      reply(result)
    } else {
      const result = await act(command)
      assert(!failed)
      reply(result)
    }
  }
}

async function main() {
  const pin = process.argv[2]
  assert.match(pin, /^[a-zA-Z0-9+/]{43}=$/)
  const watch = process.argv.includes('--watch')
  const browser = await chromium.launch({ channel: 'chrome', headless: !watch, slowMo: watch ? 180 : 0, args: [
    '--disable-background-networking', '--disable-component-update',
    '--host-resolver-rules=MAP *.relaypreview.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
    '--ignore-certificate-errors-spki-list=' + pin,
  ] })
  try { await run(browser, watch) } finally { await browser.close() }
}

// Suppress Playwright exception payloads; the parent knows the failed step.
main().catch(() => {
  process.stdout.write('{"ok":false}\n')
  process.exitCode = 1
}).finally(() => process.stdin.destroy())
