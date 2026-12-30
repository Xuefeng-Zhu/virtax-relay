// The same Catalog component as Projects. All reads are intercepted, including GitHub metadata.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'vite'

const skip = process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome'

test(
  'GitHub account selection, version changes and file consent at three widths',
  { skip },
  async (t) => {
    const { chromium } = await import('playwright')
    const entry = process.cwd() + '/test/github-entry.js'
    const [{ output }] = await build({
      configFile: false,
      logLevel: 'error',
      define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry, name: 'CatalogTest', formats: ['iife'] } },
      plugins: [
        {
          name: 'catalog-test',
          resolveId: (id) => (id === entry ? entry : null),
          load(id) {
            if (id === entry)
              return `
        import {createElement} from 'react'
        import {createRoot} from 'react-dom/client'
        import '/src/style.css'
        import {Catalog} from '/src/Catalog.tsx'
        const root = createRoot(document.getElementById('root'))
        window.newGrant = generation=>root.render(createElement(Catalog,{
          profile:'atlas-owner',pools:[{id:'linux',name:'Atlas Linux',generation,status:'ready'}],busy:false,link:()=>{}
        }))
        window.newGrant(1)
      `
          },
        },
      ],
    })
    const browser = await chromium.launch({ channel: 'chrome' })
    t.after(() => browser.close())
    const page = await browser.newPage()
    page.setDefaultTimeout(6000)
    const errors = [],
      requested = []
    page.on('pageerror', (e) => errors.push(e.message))
    const repo = 'fixture/' + 'Editor'.repeat(10)
    const revision = 'a'.repeat(40)
    const path = 'folder/'.repeat(5) + 'package.nls.json'
    const origin = 'http://127.0.0.1:18996'
    const api = '/api/repository'
    await page.route('**/*', async (route) => {
      const r = route.request()
      const url = new URL(r.url())
      if (url.origin === origin && url.pathname === '/' && r.isNavigationRequest())
        return route.fulfill({ contentType: 'text/html', body: '<div id="root"></div>' })
      if (url.origin === origin && r.headers()['x-relay-profile'] === 'atlas-owner') {
        if (r.method() === 'GET') {
          if (url.pathname === api) return route.fulfill({ json: { enabled: true, runs: [] } })
          if (url.pathname === api + '/imports')
            return route.fulfill({
              json: { enabled: true, github_account: true, sources: [], pins: [] },
            })
        }
        if (
          r.method() === 'POST' &&
          r.headers()['idempotency-key']?.startsWith('relay.ui1:atlas:owner:')
        ) {
          const body = r.postDataJSON()
          const op = url.pathname.slice(api.length)
          requested.push({ op, body })
          if (body.consent === true) {
            if (op === '')
              return route.fulfill({
                status: 409,
                json: { detail: 'Test destination refused the run.' },
              })
            if (op === '/github/owned')
              return route.fulfill({ json: { login: 'fixture', repos: [repo], more: false } })
            if (op === '/github/inspect')
              return route.fulfill({
                json: { repo, default_branch: 'main', branches: ['main', 'next'] },
              })
            if (op === '/github/files')
              return route.fulfill({
                json: { repo, branch: body.branch, revision, paths: [path], truncated: false },
              })
            if (op === '/github/pin')
              return route.fulfill({ status: 409, json: { detail: 'Branch moved.' } })
            if (op === '/import')
              return route.fulfill({
                json: {
                  repo,
                  revision,
                  path,
                  sha256: 'b'.repeat(64),
                  license_path: 'LICENSE',
                  fields: { title: 'Example title' },
                },
              })
          }
        }
      }
      errors.push(r.url())
      return route.abort()
    })
    await page.goto(origin)
    for (const asset of output) {
      if (asset.type === 'asset' && asset.fileName.endsWith('.css'))
        await page.addStyleTag({ content: asset.source })
      if (asset.type === 'chunk') await page.addScriptTag({ content: asset.code })
    }
    const button = (name) => page.getByRole('button', { name, exact: true })
    const fit = async () => {
      for (const width of [1440, 390, 320]) {
        await page.setViewportSize({ width, height: 900 })
        assert.equal(
          await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
          0,
        )
        assert.deepEqual(
          await page.locator('input:visible,select:visible,button:visible').evaluateAll((nodes) =>
            nodes
              .filter((n) => {
                const b = n.getBoundingClientRect()
                return b.left < -1 || b.right > innerWidth + 1
              })
              .map((n) => n.outerHTML.slice(0, 75)),
          ),
          [],
        )
      }
    }
    await button('Show my repositories').waitFor()
    assert.equal(requested.length, 0)
    await button('Show my repositories').press('Enter')
    await button(repo.split('/')[1]).waitFor()
    await fit()
    await button(repo.split('/')[1]).click()
    await button('Review revision').click()
    const file = page.getByLabel('GitHub file')
    await file.selectOption(path)
    const consent = page.getByRole('checkbox', { name: /Read this public file/ })
    await consent.check()
    await fit()
    await page.getByLabel('GitHub branch').selectOption('next')
    assert.equal(await consent.count(), 0)
    await button('Review revision').click()
    await file.selectOption(path)
    assert.equal(await consent.isChecked(), false)
    await button('Save revision').click()
    await page.getByText('Branch moved.').waitFor()
    assert.equal(await file.count(), 0)
    await button('Review revision').click()
    await file.selectOption(path)
    assert.equal(await button('Import file').isDisabled(), true)
    await consent.check()
    await button('Import file').click()
    await page.getByText('Define the change', { exact: true }).waitFor()
    assert.deepEqual(requested.at(-1), {
      op: '/import',
      body: { repo, revision, path, consent: true },
    })
    assert.equal(requested.filter((x) => x.op === '/import').length, 1)
    assert.equal(await page.evaluate(() => window.scrollY), 0)
    const approval = page.getByRole('alertdialog', { name: 'Prepare this run?' })
    const prepare = button('Prepare run')
    const approve = page.getByRole('checkbox', { name: /Public-only Mistral/ })
    const submissions = () => requested.filter((r) => r.op === '')
    await approve.check()
    await prepare.click()
    await approval.waitFor()
    assert((await approval.innerText()).includes(revision))
    if (process.env.RELAY_CAPTURE_DIR) {
      for (const width of [1440, 390, 320]) {
        await page.setViewportSize({ width, height: 844 })
        await page.screenshot({ path: process.env.RELAY_CAPTURE_DIR + '/scope-' + width + '.png' })
      }
    }
    assert(
      await approval
        .getByRole('button', { name: 'Cancel' })
        .evaluate((b) => b === document.activeElement),
    )
    assert(
      await approval.evaluate(
        (d) => d.clientWidth >= d.scrollWidth && d.getBoundingClientRect().right <= innerWidth,
      ),
    )
    await page.keyboard.press('Escape')
    await approval.waitFor({ state: 'detached' })
    await page.waitForFunction(() => document.activeElement?.textContent === 'Prepare run')
    assert.equal(submissions().length, 0)
    await prepare.click()
    await approval.waitFor()
    await page.evaluate(() => window.newGrant(2))
    await approval.waitFor({ state: 'detached' })
    assert(await prepare.isDisabled())
    assert.equal(submissions().length, 0)
    await page.getByLabel('Compute pool').selectOption('linux')
    await approve.check()
    await prepare.click()
    await approval.waitFor()
    assert.match(await approval.innerText(), /generation 2/)
    await approval.getByRole('button', { name: 'Prepare run' }).click()
    await page.getByText('Test destination refused the run.').waitFor()
    assert.equal(submissions().length, 1)
    assert.equal(submissions()[0].body.pool_generation, 2)
    assert.equal(submissions()[0].body.revision, revision)
    assert.deepEqual(errors, [])
  },
)
