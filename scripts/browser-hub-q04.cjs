// Run through python -m scripts.hub_ui_q04 only. All identities are disposable.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('../web/node_modules/playwright')
const { origin, domain, pin, owner, work, pid, out, width, zoom = 1 } = JSON.parse(fs.readFileSync(0, 'utf8'))
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/)
assert.match(domain, /^relaypreview\.test:\d+$/)
assert.match(pin, /^[a-zA-Z0-9+/]{43}=$/)
assert.match(pid, /^project_[0-9a-f]{32}$/)
const height = { 1440: 940, 390: 844, 320: 568 }[width]
assert(height)
assert(zoom === 1 || (zoom === 2 && width === 1440))
const touch = width < 880
const compact = width / zoom < 880
const open = control => touch ? control.tap() : control.click()
const expected = [
  'plan', 'approve_plan', 'share_preview', 'ticket', 'accept', 'approve_compensation',
  'approve_plan', 'share_preview', 'accept', 'open_pr', 'check_pr', 'approve_deployment', 'close',
]
const report = { scope: 'Local Q04, controlled workers and synthetic external services',
  width, height, touch, zoom, states: [], writes: [], accessibility: [], cancellations: [], errors: [], passed: false }
const file = name => path.join(out, name)
const task = 'Verify shipment receipts'

async function metrics(page) {
  return page.evaluate(() => ({
    width: innerWidth, height: innerHeight, dpr: devicePixelRatio, scale: visualViewport.scale,
  }))
}

// Use Chrome's own default page zoom in a disposable profile. No pinch zoom,
// CSS changes or device scale emulation between the two observations.
async function doubleZoom(page) {
  const before = await metrics(page)
  assert.deepEqual(before, { width, height, dpr: 1, scale: 1 })
  const settings = await page.context().newPage()
  settings.setDefaultTimeout(8000)
  await settings.goto('chrome://settings/appearance')
  await settings.locator('select').filter({ hasText: '200%' }).selectOption({ label: '200%' })
  await settings.close()
  await page.waitForFunction(() => devicePixelRatio === 2)
  const after = await metrics(page)
  assert.deepEqual(after, { width: width / 2, height: height / 2, dpr: 2, scale: 1 })
  report.pageZoom = { before, after }
}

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
  const ax = await page.context().newCDPSession(page)
  const controls = new Set(['link', 'button', 'combobox', 'textbox', 'tab', 'checkbox', 'searchbox'])
  const role = (kind, name) => page.getByRole(kind, { name, exact: true })
  const btn = name => role('button', name)
  const link = name => role('link', name)
  const tab = name => role('navigation', 'Project').getByRole('link', { name, exact: true })
  const text = name => page.getByText(name, { exact: true }).filter({ visible: true }).first()
  const seen = name => text(name).waitFor()
  const viewport = async target => {
    const size = await target.evaluate(() => ({
      width: innerWidth, content: document.documentElement.scrollWidth,
      touch: navigator.maxTouchPoints > 0,
    }))
    if (zoom === 2) assert.deepEqual(await metrics(target), report.pageZoom.after)
    assert.equal(size.width, width / zoom)
    assert.equal(size.touch, touch)
    assert(size.content <= size.width, 'Horizontal overflow at ' + size.width)
  }
  // A CSS clip at native zoom can shift the image by the scroll offset and
  // crop fixed dialogs out of the evidence. Capture the surface directly.
  const captureSurface = async image => {
    const { data } = await ax.send('Page.captureScreenshot', { captureBeyondViewport: false })
    fs.writeFileSync(image, Buffer.from(data, 'base64'))
  }
  const mark = async name => {
    await page.evaluate(() => document.fonts.ready)
    await viewport(page)
    const image = file(name + '.png')
    if (zoom === 2) {
      await captureSurface(image)
    } else {
      // On phones, compensation receipts and closure evidence fall below the fold.
      const fullPage = touch && !(await page.getByRole('alertdialog').isVisible())
      await page.screenshot({ path: image, animations: 'disabled', fullPage })
    }
    const { nodes } = await ax.send('Accessibility.getFullAXTree')
    const active = nodes.filter(n => !n.ignored && controls.has(n.role.value))
    assert(active.length > 0, 'No exposed controls at ' + name)
    assert(active.every(n => n.name?.value?.trim()), 'Unnamed control at ' + name)
    report.accessibility.push({ state: name, namedControls: active.length })
    report.states.push(name)
  }
  const focused = async control => {
    await control.and(page.locator(':focus')).waitFor()
    // A click implicitly scrolls offscreen buttons. Check the untouched keyboard
    // target while it has focus, before Playwright can make it visible.
    if (zoom === 2) {
      const visible = await control.evaluate(el => {
        const r = el.getBoundingClientRect()
        return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))
      })
      if (!visible) await captureSurface(file('obscured.png'))
      assert(visible, 'Focused button obscured: ' + control)
    }
  }
  const visibleScope = async dialog => {
    const clipped = await dialog.evaluate(el => {
      const controls = el.querySelectorAll(
        '[data-slot="alert-dialog-title"], [data-slot="alert-dialog-description"], [data-slot="alert-dialog-footer"] button')
      if (controls.length !== 4) throw new Error('Expected title, description and two actions')
      return Array.from(controls).filter(control => {
        const r = control.getBoundingClientRect()
        return [r.top + 1, r.bottom - 1].some(y =>
          !control.contains(document.elementFromPoint(r.x + r.width / 2, y)))
      }).map(control => control.textContent)
    })
    if (clipped.length) await captureSurface(file('clipped.png'))
    assert.deepEqual(clipped, [], 'Clipped title, scope or actions in ' + dialog)
  }
  const confirm = async (label, state) => {
    const dialog = role('alertdialog', label)
    const cancel = dialog.getByRole('button', { name: 'Cancel', exact: true })
    const submit = dialog.getByRole('button', { name: 'Confirm ' + label.toLowerCase(), exact: true })
    const trigger = btn(label)
    if (!touch) {
      const writes = report.writes.length
      await trigger.focus()
      await page.keyboard.press('Enter')
      await focused(cancel)
      await visibleScope(dialog)
      if (zoom === 2 && await dialog.evaluate(el => el.scrollHeight > el.clientHeight)) {
        await page.keyboard.press('End')
        await page.waitForFunction(() => {
          const el = document.querySelector('[role=alertdialog]')
          return el.scrollTop + el.clientHeight >= el.scrollHeight - 1
        })
        await visibleScope(dialog)
        await focused(cancel)
      }
      await page.keyboard.press('Tab')
      await focused(submit)
      await page.keyboard.press('Escape')
      await dialog.waitFor({ state: 'hidden' })
      await focused(trigger)
      assert.equal(report.writes.length, writes, 'Cancelled approval issued a write')
      report.cancellations.push(label)
    }
    await open(trigger)
    await dialog.waitFor()
    await focused(cancel)
    await visibleScope(dialog)
    if (state) await mark(state)
    await open(submit)
    await dialog.waitFor({ state: 'hidden' })
  }
  const refresh = async (...steps) => {
    await advance(...steps)
    await open(btn('Refresh Record'))
  }
  const reviews = async () => {
    if (compact) await open(btn('Open workspace navigation'))
    await open(link('Reviews'))
  }
  const share = async (step, state) => {
    if (compact) await open(btn('Agent'))
    await confirm('Share preview', state)
    await seen('Preparing preview')
    await advance(step)
    await reviews()
  }

  await page.goto(origin)
  await page.getByLabel('Access token', { exact: true }).fill(owner)
  await open(btn('Sign in'))
  await open(text('Northwind Orders'))
  await seen(task)
  await seen('redis')
  await mark('01-overview')
  await open(tab('Services'))
  await seen('Declared dependency')
  const map = role('region', 'Service map')
  assert.equal(await map.getByRole('link').count(), 6)
  await mark('02-service-topology')
  await open(map.getByText('api', { exact: true }))
  await seen(task)
  await mark('03-service-detail')
  await open(text(task))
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
  await open(btn('Changes'))
  await page.getByText(/def test_dispatch_once/).first().waitFor()
  await mark('07-changes')
  await open(btn('Tests'))
  await seen('Order 1105 replay')
  await mark('08-tests')
  await share('preview3', '09-share')
  await seen(task)
  await mark('10-inbox')
  await open(text(task))
  await btn('Accept candidate').waitFor()
  assert.equal(await btn('Open pull request').count(), 0)
  if (compact) await open(btn('Preview'))
  await btn('Review v1').waitFor()
  await mark('11-versioned-preview')
  const next = page.context().waitForEvent('page', { timeout: 8000 })
  await open(btn('Review v1'))
  const guest = await next
  guest.setDefaultTimeout(8000)
  await guest.getByText('No orders').waitFor()
  assert.equal(await guest.evaluate(() => window.opener), null)
  assert.equal(await guest.evaluate(() => document.cookie), '')
  assert.equal(new URL(guest.url()).search, '')
  await viewport(guest)
  await guest.screenshot({ path: file('sample-before.png') })
  await open(guest.getByRole('button', { name: 'Add order' }))
  await guest.getByText('Order 1105').waitFor()
  await guest.reload()
  await guest.getByText('Order 1105').waitFor()
  assert(await guest.getByRole('button', { name: 'Order added' }).isDisabled())
  await viewport(guest)
  await guest.screenshot({ path: file('sample-after.png') })
  await guest.close()
  if (compact) await open(btn('Agent'))
  await confirm('Accept candidate', '12-accept')
  await btn('Open pull request').waitFor()
  await mark('13-accepted')

  await advance('incident')
  await open(tab('Incidents'))
  await seen('missing order')
  await mark('14-incident')
  await open(text('missing order'))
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
  await open(link('Open repair task'))
  await seen('Planning')
  await refresh('repair-fork')
  await btn('Approve plan').waitFor()
  await mark('18-repair-task')
  await confirm('Approve plan')
  await page.getByLabel('Instruction', { exact: true }).waitFor()
  await refresh('repair-agent', 'repair-qa')
  await btn('Share preview').waitFor()
  await open(btn('Changes'))
  await page.getByText(/return existing_receipt/).first().waitFor()
  await mark('19-guard')
  await open(btn('Tests'))
  await seen('Order 1105 replay')
  await mark('20-regression')
  await share('repair-preview')
  await open(page.getByRole('link', { name: /Repair / }))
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
  await reviews()
  await seen('Approve production revision')
  await mark('23-release-inbox')
  await open(text('Approve production revision'))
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
  await open(tab('Incidents'))
  await open(text('missing order'))
  await seen('Closure checks complete.')
  await mark('27-recovery-checks')
  await confirm('Close incident')
  await seen('Closed')
  await mark('28-closed')
  await open(tab('Overview'))
  await seen('No open incidents')
  await seen('Merged')
  await mark('29-overview-result')
  await ax.detach()
  assert.equal(report.states.length, 29)
  assert.equal(report.cancellations.length, touch ? 0 : expected.length - 1)
  assert.deepEqual(report.writes, expected)
  assert.deepEqual(report.errors, [])
}

async function main() {
  const options = { channel: 'chrome', args: [
    '--disable-background-networking', '--host-resolver-rules=MAP *.relaypreview.test 127.0.0.1',
    '--ignore-certificate-errors-spki-list=' + pin,
  ] }
  const contextOptions = {
    viewport: { width, height }, hasTouch: touch, isMobile: touch, deviceScaleFactor: touch ? 2 : 1,
    reducedMotion: 'reduce', serviceWorkers: 'block',
  }
  const browser = zoom === 2
    ? await chromium.launchPersistentContext(path.join(work, 'zoom-profile'), { ...options, ...contextOptions })
    : await chromium.launch(options)
  try {
    const page = zoom === 2 ? await browser.newPage() : await browser.newPage(contextOptions)
    report.browser = page.context().browser().version()
    page.setDefaultTimeout(8000)
    if (zoom === 2) await doubleZoom(page)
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
