// Run only through python -m scripts.hub_ui_baseline, on its throwaway local ledgers.
const { chromium } = require('../web/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { urls, token, out, compare } = JSON.parse(fs.readFileSync(0, 'utf8'))
for (const url of Object.values(urls)) assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/)
const record = { states: {}, scenarios: {}, differences: [] }
const file = (name) => path.join(out, name)
const redact = (s) => s.replaceAll(token, '[session]').replace(/(ws|run|wr)_[a-f0-9]{32}/g, '$1_ID')
const save = () => fs.writeFileSync(file('baseline.json'), redact(JSON.stringify(record, null, 2)) + '\n')

async function scenario(browser, name, entry, test, fixtures = {}) {
  const origin = urls[entry]
  const result = { entry, fixtures: Object.keys(fixtures), requests: [], errors: [], console: [] }
  record.scenarios[name] = result
  const context = await browser.newContext({
    viewport: { width: 1440, height: 940 },
    reducedMotion: 'reduce',
    serviceWorkers: 'block',
  })
  const page = await context.newPage()
  page.setDefaultTimeout(7000)
  const at = (role, name) => page.getByRole(role, { name, exact: true })
  const button = (name) => at('button', name)
  const enter = async (item) => {
    await item.focus()
    await page.keyboard.press('Enter')
  }
  const planned = []
  page.on('pageerror', (e) => result.errors.push(e.message))
  page.on('console', (msg) => {
    if (['warning', 'error'].includes(msg.type())) result.console.push(msg.text().slice(0, 300))
  })
  page.on('response', (r) => {
    const url = new URL(r.url())
    if (url.pathname.includes('/api/')) {
      result.requests.push({
        method: r.request().method(), path: url.pathname, status: r.status(),
        profile: r.request().headers()['x-relay-profile'],
      })
    }
    if (r.status() >= 400) result.errors.push(r.status() + ' ' + url.pathname)
  })
  await context.route('**/*', (route) => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.origin === origin) {
      if (req.method() === 'GET') {
        if (Object.hasOwn(fixtures, url.pathname)) return route.fulfill({ json: fixtures[url.pathname] })
        return route.continue()
      }
      if (req.method() === 'POST' && url.pathname === planned[0] &&
          (entry === 'fleet' || req.headers()['x-relay-profile'] === 'atlas-owner')) {
        planned.shift()
        return route.continue()
      }
    }
    result.errors.push('Blocked ' + req.method() + ' ' + url.pathname)
    return route.abort()
  })
  const capture = async (step) => {
    const id = name + '-' + step
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: file(id + '.png'), animations: 'disabled' })
    const state = await page.evaluate(() => {
      const text = (e) => (e.getAttribute('aria-label') || e.innerText || '').trim().replace(/\s+/g, ' ')
      const active = document.activeElement
      const visible = (sel) => [...document.querySelectorAll(sel)].filter((e) => e.getClientRects().length)
      return {
        url: location.pathname + location.search + location.hash,
        entry: { ...document.documentElement.dataset },
        title: document.title.replace(/^Task [a-f0-9]{8} ·/, 'Task ID ·'),
        heading: visible('h1').map(text),
        navigation: visible('nav[aria-label="Workspace"] a').map(text),
        current: visible('nav[aria-label="Workspace"] [aria-current="page"]').map(text),
        focus: active.tagName + (active.matches('button,a,[role="combobox"]') ? ' ' + text(active) : ''),
        actions: visible('button').filter((e) => /^(Approve spec|Run candidates|Answer question|Edit plan|New job|Select result|Add compute|Switch role|Create task|Queue job|New run|Start run)/.test(text(e)))
          .map((e) => [text(e), !e.disabled]),
        viewport: [innerWidth, innerHeight],
        overflow: document.documentElement.scrollWidth > innerWidth,
      }
    })
    record.states[id] = JSON.parse(redact(JSON.stringify(state)))
    if (state.overflow) result.errors.push('Horizontal overflow at ' + id)
    save()
  }
  try {
    await test({ page, origin, at, button, enter, capture, planned })
    assert.deepEqual(planned, [], 'Missing setup POST')
    assert.deepEqual(result.errors, [])
    result.passed = true
    console.log('PASS', name)
  } catch (error) {
    result.passed = false
    result.failure = redact(error.stack)
    console.error('FAIL', name, result.failure.slice(0, 520), result.errors)
    await capture('failure').catch(() => {})
    process.exitCode = 1
  } finally {
    await context.close()
    save()
  }
}

async function live({ page, origin, at, button, capture }) {
  await page.goto(origin)
  await at('heading', 'Private task').waitFor()
  await capture('login')
  const input = page.getByLabel('Local operator session')
  await input.fill(token)
  await input.press('Enter')
  const approve = button('Approve specification')
  await approve.waitFor()
  assert(await approve.isDisabled())
  await capture('review')
  await page.reload()
  await approve.waitFor()
  assert(await approve.isDisabled())
  assert.equal(await page.getByRole('checkbox').isChecked(), false)
  await capture('reload')
}

async function fleet({ page, origin, at, button, enter, capture, planned }) {
  await page.goto(origin)
  await button('New job').waitFor()
  await capture('home')
  const dialog = page.getByRole('dialog')
  await enter(button('New job'))
  await dialog.waitFor()
  await dialog.getByText('Local emulator', { exact: true }).waitFor()
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  await capture('cancel')
  await enter(button('New job'))
  await dialog.getByLabel('Task').selectOption('duration')
  const title = 'Parse composite timeouts'
  await dialog.getByLabel('Title').fill(title)
  planned.push('/api/jobs')
  await enter(button('Queue job'))
  await at('heading', title).waitFor()
  await button('Select result').waitFor({ timeout: 16000 })
  const detail = page.url()
  assert.match(detail, /#\/(fleet|runs)\/run_[a-f0-9]{32}$/)
  await enter(button('Inspect candidate-a'))
  assert(await button('Select result').isDisabled())
  await enter(button('Inspect candidate-b'))
  await enter(at('tab', 'Diff'))
  await capture('compare')
  await page.reload()
  await at('heading', title).waitFor()
  await capture('reload')
  assert.equal(page.url(), detail)
  await enter(at('link', 'Tasks'))
  await page.waitForURL(origin + '/#/runs')
  // Hash changes precede the local queue read. Capture the mounted list,
  // not a transient loading skeleton that still leaves focus on the rail.
  await at('heading', 'Runs').waitFor()
  await page.waitForFunction(() => document.activeElement?.tagName === 'MAIN')
  await capture('tasks')
  await page.goBack()
  await at('heading', title).waitFor()
  await page.waitForFunction(() => document.activeElement?.tagName === 'MAIN')
  assert.equal(page.url(), detail)
  await capture('back')
}

async function keyboard({ page, origin, at, button, enter, capture }) {
  const initial = origin + '/?profile=atlas-owner#/projects'
  await page.goto(initial)
  await at('link', 'New task').waitFor()
  const panel = at('region', 'GitHub task compute')
  const setup = panel.getByRole('link', { name: 'Set up Virtax' })
  await enter(setup)
  await panel.getByText('Authorize one pool').waitFor()
  await capture('virtax')
  await page.reload()
  await panel.getByText('Setup required').waitFor()
  await capture('virtax-reload')
  await page.goBack()
  await setup.waitFor()
  assert.equal(page.url(), initial)
  await enter(button('Collapse sidebar'))
  const expand = button('Expand sidebar')
  await expand.waitFor()
  assert(await expand.evaluate((e) => e === document.activeElement))
  await capture('collapsed')
  await page.reload()
  await expand.waitFor()
  await setup.waitFor()
  await capture('collapsed-reload')
  await enter(expand)
  const palette = at('dialog', 'Command palette')
  await enter(button('Open command palette'))
  await palette.waitFor()
  await page.keyboard.press('Escape')
  await palette.waitFor({ state: 'hidden' })
  for (const name of ['Templates', 'Evidence']) {
    await page.keyboard.press('ControlOrMeta+k')
    await palette.getByRole('combobox').fill(name)
    await palette.getByRole('option', { name, exact: true, selected: true }).waitFor()
    await capture('search-' + name)
    await page.keyboard.press('Enter')
    await at('heading', name).waitFor()
    assert.equal(page.url(), origin + '/?profile=atlas-owner#/' + name.toLowerCase())
    await capture(name)
    await page.goBack()
    await setup.waitFor()
    assert.equal(page.url(), initial)
    await capture('back-' + name)
  }
  await page.setViewportSize({ width: 390, height: 844 })
  const mobile = button('Open workspace navigation')
  await enter(mobile)
  await at('navigation', 'Workspace').waitFor()
  await capture('mobile')
  await page.keyboard.press('Escape')
  await mobile.waitFor()
  await capture('mobile-escape')
}

let task
async function history({ page, origin, at, button, enter, capture, planned }) {
  const owner = origin + '/?profile=atlas-owner'
  await page.goto(owner + '#/tasks/new/orders')
  await at('textbox', 'Requirement').fill('Export shipped orders as CSV for finance.')
  assert.equal(await at('combobox', 'Project').inputValue(), 'orders')
  await button('Create task').and(page.locator(':enabled')).waitFor()
  planned.push('/api/workspace/compute', '/api/workstreams')
  await enter(button('Create task'))
  await button('Approve spec').waitFor()
  const current = page.url()
  const id = current.split('/').pop()
  assert.match(id, /^ws_[a-f0-9]{32}$/)
  assert.equal(current, owner + '#/tasks/' + id)
  await capture('v1-created')
  await enter(button('Edit plan'))
  await page.getByRole('radio', { name: /Decide later/ }).check()
  planned.push('/api/workstreams/' + id + '/revise')
  await enter(button('Save new version'))
  const answer = button('Answer question')
  await answer.waitFor()
  task = id
  const archived = current + '?v=1'
  const latest = current + '?v=2'
  const readOnly = async (url, step, missing = false) => {
    await page.getByText(missing ? 'This version is unavailable.' : /Version 1 is read-only/).waitFor()
    assert.equal(page.url(), url)
    assert.equal(await page.getByRole('button', { name: /^(Answer question|Approve spec|Run candidates|Edit plan)$/ }).count(), 0)
    await capture(step)
  }
  await page.goto(archived)
  await readOnly(archived, 'v1-pinned')
  await page.reload()
  await readOnly(archived, 'v1-reload')
  await enter(at('link', 'Open current plan · v2'))
  await answer.waitFor()
  assert.equal(page.url(), current)
  await capture('current')
  await page.goBack()
  await readOnly(archived, 'v1-back')
  await page.goto(latest)
  await answer.waitFor()
  assert(await answer.isEnabled())
  assert.equal(page.url(), latest)
  await capture('v2-pinned')
  await page.reload()
  await answer.waitFor()
  assert.equal(page.url(), latest)
  await capture('v2-reload')
  await page.goto(current + '?v=99')
  await readOnly(current + '?v=99', 'missing', true)
  await page.goto(owner + '#/projects/workstreams/' + id)
  await answer.waitFor()
  await capture('legacy-alias')
}

async function roles({ page, origin, at, button, enter, capture }) {
  assert(task, 'Task setup required')
  const role = (name) => origin + '/?profile=atlas-' + name
  const latest = '#/tasks/' + task + '?v=2'
  await page.goto(role('owner') + latest)
  const answer = button('Answer question')
  await answer.waitFor()
  const change = async (name) => {
    await enter(button('Switch role'))
    await enter(at('menuitem', 'Atlas ' + name))
    await page.waitForURL(role(name) + '#/fleet')
    await button('Switch role').waitFor()
    await capture(name + '-home')
  }
  await change('viewer')
  await page.goto(role('viewer') + latest)
  const checkViewer = async (step) => {
    await at('heading', 'Export shipped orders as CSV for finance.').waitFor()
    assert.equal(page.url(), role('viewer') + latest)
    assert.equal(await answer.and(page.locator(':enabled')).count(), 0)
    await capture(step)
  }
  await checkViewer('viewer')
  await page.reload()
  await checkViewer('viewer-reload')
  await change('owner')
  await page.goBack()
  await checkViewer('viewer-back')
  await page.goto(role('owner') + latest)
  await answer.waitFor()
  assert(await answer.isEnabled())
  await capture('owner-restored')
}

async function native({ page, origin, at, button, enter, capture }) {
  const home = origin + '/connect/single/'
  await page.goto(home)
  await button('Add compute').waitFor()
  assert(await button('New job').isDisabled())
  assert.equal(await button('Switch role').count(), 0)
  await capture('home')
  await enter(at('link', 'Compute'))
  await page.waitForURL(home + '#/compute')
  await capture('compute')
  await page.reload()
  await at('link', 'Compute').waitFor()
  assert.equal(page.url(), home + '#/compute')
  await capture('reload')
  await page.goBack()
  await button('Add compute').waitFor()
  assert.equal(page.url(), home)
  await capture('back')
}

async function nativeConsole({ page, origin, enter, capture }) {
  await page.goto(origin)
  const badge = page.getByText('Virtax native', { exact: true })
  await badge.waitFor()
  await capture('home')
  await enter(page.getByRole('navigation').getByRole('button', { name: 'New run' }))
  const dialog = page.getByRole('dialog')
  await dialog.waitFor()
  await capture('confirm')
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  await page.reload()
  await badge.waitFor()
  assert.equal(await dialog.count(), 0)
  await capture('reload')
}

async function main() {
  const browser = await chromium.launch({ channel: 'chrome', args: ['--renderer-process-limit=2', '--disable-background-networking'] })
  record.browser = browser.version()
  try {
    await scenario(browser, 'live', 'live', live)
    await scenario(browser, 'fleet', 'fleet', fleet)
    await scenario(browser, 'keyboard', 'cloud', keyboard)
    const api = await browser.newContext()
    const res = await api.request.get(urls.cloud + '/api/jobs', { headers: { 'X-Relay-Profile': 'atlas-owner' }, maxRedirects: 0 })
    assert.equal(res.status(), 200)
    const nativeQueue = await res.json()
    await api.close()
    assert.deepEqual(nativeQueue.workspace.pools, [])
    nativeQueue.workspace.simulated = false
    await scenario(browser, 'native', 'native', native, { '/connect/single/api/jobs': nativeQueue })
    await scenario(browser, 'console', 'console', nativeConsole, { '/api/runs': { provider: 'virtax', runs: [] } })
    await scenario(browser, 'history', 'cloud', history)
    await scenario(browser, 'roles', 'cloud', roles)
    if (compare) {
      for (const id of new Set([...Object.keys(compare), ...Object.keys(record.states)])) {
        if (JSON.stringify(compare[id]) !== JSON.stringify(record.states[id])) record.differences.push(id)
      }
      if (record.differences.length) {
        console.error('Changed states:', record.differences)
        process.exitCode = 1
      }
    }
    console.log('Captured', Object.keys(record.states).length, 'states')
  } finally {
    save()
    await browser.close()
  }
}
main().catch((error) => {
  console.error(redact(error.stack))
  process.exitCode = 1
})
