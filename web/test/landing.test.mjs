// RELAY_TEST_FLEET_UI=1 npm --prefix web test. Vite inlines the local fonts.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'
import { build } from 'vite'

const skip = process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome'

test('the landing page guides visitors without contacting a worker', { skip }, async (t) => {
  const { chromium } = await import('playwright')
  const entry = process.cwd() + '/test/landing-entry.js'
  const [{ output }] = await build({
    configFile: false,
    logLevel: 'error',
    define: { 'process.env.NODE_ENV': '"production"' },
    build: { write: false, lib: { entry, name: 'LandingTest', formats: ['iife'] } },
    plugins: [
      {
        name: 'landing-test',
        resolveId(id) {
          if (id === entry) return entry
        },
        load(id) {
          if (id === entry)
            return `
              import {createElement} from 'react'
              import {createRoot} from 'react-dom/client'
              import '/src/style.css'
              import '/src/fleet.css'
              import {StartPage} from '/src/FirstUse.tsx'
              createRoot(document.getElementById('root')).render(createElement(StartPage))
            `
        },
      },
    ],
  })
  const browser = await chromium.launch({ channel: 'chrome' })
  t.after(() => browser.close())
  const page = await browser.newPage({
    viewport: { width: 1440, height: 844 },
    reducedMotion: 'reduce',
  })
  page.setDefaultTimeout(5000)
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  const origin = 'http://relay.test'
  await page.route('**/*', (route) => {
    const request = route.request()
    if (request.method() === 'GET') {
      if (request.url() === origin + '/' && request.isNavigationRequest())
        return route.fulfill({
          contentType: 'text/html',
          body: '<!doctype html><div id="root"></div>',
        })
      if (request.url() === origin + '/symbol.svg')
        return route.fulfill({ path: 'public/symbol.svg' })
    }
    errors.push(request.method() + ' ' + request.url())
    return route.abort()
  })
  await page.goto(origin)
  await page.addStyleTag({ content: output.find((o) => o.fileName.endsWith('.css')).source })
  await page.addScriptTag({ content: output.find((o) => o.type === 'chunk').code })
  const link = (name) => page.getByRole('link', { name, exact: true })
  const title = page.getByRole('heading', {
    level: 1,
    name: /Define the fix\.\s*Verify the result\./,
  })
  await title.waitFor()
  await page.evaluate(() => document.fonts.ready)
  for (const [name, href] of [
    ['Open projects', '/?profile=atlas-owner#/projects'],
    ['Set up a VM', '#/compute/single'],
    ['Try sample', '/?profile=atlas-owner#/fleet'],
    ['Sample workspaces', '#profiles'],
  ]) {
    assert.equal(await link(name).count(), 1, name)
    assert.equal(await link(name).getAttribute('href'), href)
  }
  // Check what a visitor actually sees against the immutable trial records.
  const record = (name) =>
    JSON.parse(readFileSync(new URL('../../results/' + name + '.json', import.meta.url), 'utf8'))
  const { selected: run } = record('byoc-web/web')
  const { trail } = record('byoc-web/tunnel')
  const instant = (kind) => trail.find((event) => event.kind === kind).ns
  const gap = Math.round((instant('rebuilt') - instant('dropped')) / 1e9)
  assert((await page.locator('.lpCase p').innerText()).includes(gap + ' seconds'))
  const rows = page.locator('.lpBranch')
  assert.equal(await rows.count(), run.branches.length)
  for (const [i, { name, state }] of run.branches.entries()) {
    const row = rows.nth(i)
    assert.equal(
      (await row.innerText()).replace(/\s/g, ''),
      name + state.passed + '/' + state.total,
    )
    assert.equal(await row.locator('[data-pass=true]').count(), state.passed)
  }
  const chosen = run.branches.find((b) => b.id === run.selected.branch_id)
  const preview = page.locator('.lr-card')
  const samples = preview.locator('tbody tr')
  assert.equal(await samples.count(), 3)
  for (const row of await samples.all()) {
    const input = await row.locator('th').textContent()
    const values = await row.locator('td').allTextContents()
    for (const [i, name] of ['candidate-a', 'candidate-b'].entries()) {
      const branch = run.branches.find((b) => b.name === name)
      const check = branch.state.tests.find((t) => t.input === input)
      assert.equal(values[0], String(check.expected))
      assert.equal(values[i + 1], check.passed ? 'Passed' : 'Failed')
    }
  }
  const outcome = preview.getByRole('tab', { name: 'Outcome' })
  await outcome.click()
  assert((await preview.innerText()).includes(chosen.state.sha256.slice(0, 12)))
  await outcome.press('ArrowLeft')
  await preview.getByRole('table').waitFor()
  assert.equal(
    await preview.getByRole('tab', { name: 'Checks' }).getAttribute('aria-selected'),
    'true',
  )
  const selected = await page.locator('.lpSelected').innerText()
  assert(selected.includes(chosen.name) && selected.includes(chosen.state.sha256.slice(0, 12)))
  const { source, restored, final } = record('byoc-pair/report')
  assert.equal(source.progress - restored.progress, 1)
  assert.equal(final.progress, source.progress)
  assert.match(await page.locator('a[href="#/evidence/pair"]').innerText(), /One step replayed/)
  const trials = [1, 2, 3].flatMap((n) => record('intermission-window/batch' + n + '/summary').arms)
  assert(
    (await page.locator('a[href="#/evidence/priority"]').innerText()).includes(
      trials.length + ' trials',
    ),
  )
  const anchor = (id) =>
    page
      .locator(`header a[href="#${id}"]:visible, [role="menuitem"][href="#${id}"]:visible`)
      .first()
  for (const id of ['how-it-works', 'evidence', 'compute']) {
    await anchor(id).click()
    await page.waitForFunction((id) => {
      const target = document.getElementById(id)
      return (
        location.hash === '#' + id &&
        document.activeElement === target &&
        scrollY > 0 &&
        target.getBoundingClientRect().top < innerHeight
      )
    }, id)
  }
  await link('Set up a VM').click()
  await page.getByRole('heading', { name: 'Connect a Linux VM' }).waitFor()
  await link('Relay home').click()
  await title.waitFor()
  assert.equal(new URL(page.url()).hash, '#/fleet')
  const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)
  for (const width of [1440, 608, 390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    assert(await fits(), 'landing overflows at ' + width)
    if (width > 390) continue
    const menu = page.getByRole('button', { name: 'Open menu', exact: true })
    await menu.click()
    for (const id of ['how-it-works', 'evidence', 'compute']) await anchor(id).waitFor()
    assert(await fits(), 'menu overflows at ' + width)
    await page.keyboard.press('Escape')
    // Radix returns focus on unmount, after the trigger becomes visible.
    await menu.and(page.locator(':focus')).waitFor({ timeout: 1500 })
    assert(await menu.evaluate((el) => document.activeElement === el))
    assert(!(await anchor('how-it-works').isVisible()))
  }
  await page.getByRole('button', { name: 'Open menu' }).click()
  await anchor('evidence').click()
  await page.waitForURL('**/#evidence')
  assert.equal(await page.locator('#landing-nav').isVisible(), false)
  assert.deepEqual(errors, [])
})
