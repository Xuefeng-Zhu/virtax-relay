// Read-only sample acceptance. A request barrier makes the loading state deterministic.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('../web/node_modules/playwright')
const [origin, dir, id] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin) && /^ws_[a-f0-9]{32}$/.test(id))
fs.mkdirSync(dir, { recursive: true })
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  const p = await browser.newPage({
    viewport: { width: 1440, height: 940 },
    reducedMotion: 'reduce',
    serviceWorkers: 'block',
  })
  const checks = [],
    errors = []
  const check = (name, value) => {
    assert(value, name)
    checks.push(name)
  }
  const at = (role, name) => p.getByRole(role, { name, exact: true })
  const btn = (name) => at('button', name)
  const shell = p.locator('[data-slot=sidebar-wrapper]')
  const rail = p.locator('[data-slot=sidebar]')
  const menu = at('navigation', 'Workspace')
  const checkSidebar = async (state) => {
    const labels = await rail.locator('[data-slot=sidebar-menu-button]').evaluateAll(
      (links) => links.map((link) => link.getAttribute('aria-label')),
    )
    assert.deepEqual(labels, [
      'Home', 'Projects', 'Tasks', 'Blueprints', 'Reviews', 'Compute', 'Settings',
    ])
    check(
      state + ' omits Templates and Evidence',
      (await rail.locator('a[href="#/templates"], a[href="#/evidence"]').count()) === 0,
    )
  }
  const shot = async (name) => {
    await p.evaluate(() => document.fonts.ready)
    check(name + ' has no error overlay', !(await p.locator('vite-error-overlay').count()))
    await p.screenshot({ path: path.join(dir, name + '.png'), animations: 'disabled' })
    check(
      name + ' fits',
      await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    )
  }
  const size = (width) => p.setViewportSize({ width, height: width < 500 ? 768 : 940 })
  p.setDefaultTimeout(7000)
  p.on('pageerror', (e) => errors.push(e.message))
  p.on('console', (m) => {
    if (['warning', 'error'].includes(m.type())) errors.push(m.text().slice(0, 150))
  })
  let release
  const gate = new Promise((resolve) => {
    release = resolve
  })
  await p.route('**/*', async (route) => {
    const r = route.request(),
      u = new URL(r.url())
    if (u.origin !== origin || r.method() !== 'GET') {
      errors.push('Unexpected request')
      return route.abort()
    }
    if (u.pathname === '/api/workstreams/' + id) await gate
    return route.continue()
  })
  const url = origin + '/?profile=atlas-owner#/projects/workstreams/' + id
  try {
    await p.goto(url, { waitUntil: 'domcontentloaded' })
    const busy = p.locator('[data-slot=loading]').filter({ hasText: 'Loading task' })
    await busy.waitFor()
    check(
      'Skeleton conveys loading once',
      (await busy.getAttribute('role')) === 'status' &&
        (await busy.locator('[aria-hidden=true][data-slot=skeleton]').count()) === 3,
    )
    check(
      'Reduced motion',
      await busy
        .locator('[data-slot=spinner]')
        .evaluate((el) => getComputedStyle(el).animationName === 'none'),
    )
    await shot('skeleton')
    release()
    await at('tab', 'Review').waitFor()
    const crumbs = at('navigation', 'Breadcrumb')
    check('One current leaf', (await crumbs.locator('[aria-current=page]').count()) === 1)
    check(
      'Semantic trail',
      (await crumbs.locator('ol a').first().getAttribute('href')) === '#/projects',
    )
    check('Default 216', Math.round((await rail.boundingBox()).width) === 216)
    await checkSidebar('Expanded desktop')
    const toggle = btn('Collapse sidebar')
    await toggle.focus()
    await toggle.press('Enter')
    const small = btn('Expand sidebar')
    await small.waitFor()
    check('Keyboard retains focus', await small.evaluate((e) => e === document.activeElement))
    await p.keyboard.press('Escape')
    const link = menu.getByRole('link', { name: 'Reviews', exact: true })
    await link.hover()
    await at('tooltip', 'Reviews').waitFor()
    check('Collapsed 68', Math.round((await rail.boundingBox()).width) === 68)
    check('Selection remains visible', (await link.getAttribute('aria-current')) === 'page')
    check(
      'Icons survive',
      (await rail.locator('.clSwitch .clMonogram svg').isVisible()) &&
        (await link.locator('svg').isVisible()),
    )
    await checkSidebar('Collapsed desktop')
    await shot('compact')
    await p.keyboard.press('Escape')
    await p.getByRole('tooltip').waitFor({ state: 'hidden' })
    await p.mouse.move(500, 40)
    await menu.getByRole('link', { name: 'Projects', exact: true }).focus()
    await at('tooltip', 'Projects').waitFor()
    await p.keyboard.press('Escape')
    await p.reload()
    await small.waitFor()
    check('Reload retained collapse', (await shell.getAttribute('data-state')) === 'collapsed')
    await btn('Switch workspace').click()
    await p.getByRole('menu').waitFor()
    await p.keyboard.press('Escape')
    await p.getByRole('menu').waitFor({ state: 'hidden' })
    await btn('Open command palette').click()
    await at('dialog', 'Command palette').waitFor()
    await p.keyboard.press('Escape')
    await at('dialog', 'Command palette').waitFor({ state: 'hidden' })
    await size(1051)
    check('1051 compact', await small.isVisible())
    for (const width of [1050, 390, 320]) {
      await size(width)
      check(
        'Mobile toggle ' + width,
        !(await small.isVisible()) && (await btn('Open workspace navigation').isVisible()),
      )
      await btn('Open workspace navigation').click()
      check('Mobile label ' + width, await menu.locator('.rxNavLabel').first().isVisible())
      await checkSidebar('Mobile ' + width)
      check(
        'One mobile identity ' + width,
        (await rail.locator('.rxAccountRole:visible').count()) === 1,
      )
      await shot('mobile-menu-' + width)
      await p.keyboard.press('Escape')
      await btn('Open workspace navigation').waitFor()
    }
    await size(1110)
    await small.click()
    check('Medium restores 184', Math.round((await rail.boundingBox()).width) === 184)
    await size(1440)
    await p.mouse.move(500, 40)
    await p.getByRole('tooltip').waitFor({ state: 'hidden' })
    await shot('expanded')
    await crumbs.getByRole('link').first().click()
    await at('link', 'New task').waitFor()
    await p.goBack()
    await at('tab', 'Review').waitFor()
    check('Back restores review', p.url() === url)
    await p.setViewportSize({ width: 1250, height: 460 })
    await btn('Collapse sidebar').click()
    const settings = menu.getByRole('link', { name: 'Settings', exact: true })
    await settings.focus()
    check(
      'Short screen focus',
      await settings.evaluate((el) => {
        const r = el.getBoundingClientRect()
        return r.y >= 0 && r.bottom <= innerHeight
      }),
    )
    await size(1440)
    for (const name of ['Templates', 'Evidence']) {
      await p.keyboard.press('ControlOrMeta+k')
      const palette = at('dialog', 'Command palette')
      await palette.getByRole('combobox').fill(name)
      await palette.getByRole('option', { name, exact: true, selected: true }).waitFor()
      await p.keyboard.press('Enter')
      const target = origin + '/?profile=atlas-owner#/' + name.toLowerCase()
      await p.waitForURL(target)
      await at('heading', name).waitFor()
      check(name + ' opens from search', (await p.title()) === name + ' · Relay')
      await p.reload()
      await at('heading', name).waitFor()
      check(name + ' direct link survives reload', p.url() === target)
    }
    await size(390)
    for (const name of ['Templates', 'Evidence']) {
      await btn('Open workspace navigation').click()
      await btn('Open command palette').click()
      await at('dialog', 'Command palette').getByRole('option', { name, exact: true }).click()
      await at('heading', name).waitFor()
      check('Mobile search opens ' + name + ' and closes navigation', !(await menu.isVisible()))
    }
    check('Clean console and no outbound requests or writes', !errors.length)
    console.log(JSON.stringify({ checks, errors }, null, 2))
  } catch (err) {
    console.error(checks, errors)
    await p.screenshot({ path: path.join(dir, 'failure.png') })
    throw err
  } finally {
    release()
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
