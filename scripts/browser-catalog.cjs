// Run against an empty, default-off ./demo --cloud. Never grant, import or run.
const assert = require('node:assert/strict')
const { chromium } = require('../web/node_modules/playwright')

async function exercise(origin, page) {
  assert(/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/.test(origin) && new URL(origin).origin === origin)
  const role = (kind, name) => page.getByRole(kind, { name, exact: true })
  const enter = async (kind, name) => {
    await role(kind, name).focus()
    await page.keyboard.press('Enter')
  }
  const errors = []
  const requests = []
  page.setDefaultTimeout(10000)
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (!r.ok() && r.status() !== 304) errors.push(r.status())
  })
  await page.route('**/*', (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin || request.method() !== 'GET') {
      errors.push('Unexpected write or external request')
      return route.abort()
    }
    if (url.pathname === '/api/repository/imports')
      requests.push(request.headers()['x-relay-profile'])
    return route.continue()
  })
  await page.goto(origin)
  await enter('link', 'Open projects')
  await enter('link', 'GitHub catalog')
  const catalog = '/?profile=atlas-owner#/projects/catalog'
  await page.waitForURL(origin + catalog)
  const importFile = role('button', 'Import file')
  const consent = page.locator('#catx-import-consent')
  const repo = page.locator('#catx-repo')
  const revision = page.locator('#catx-revision')
  const example = async () => {
    await enter('button', 'Use VS Code example')
    assert.equal(await repo.inputValue(), 'microsoft/vscode')
    assert.equal(await revision.inputValue(), '138f619c86f1199955d53b4166bef66ef252935c')
    assert.equal(
      await page.locator('#catx-path').inputValue(),
      'extensions/configuration-editing/package.nls.json',
    )
    assert(!(await consent.isChecked()))
    assert(await importFile.isDisabled())
  }
  await example()
  await page
    .getByText('Agent generation is off or already used for this session.', { exact: true })
    .waitFor()
  assert.equal(await page.getByText('One run spent for this restart.').count(), 0)
  await consent.check()
  await revision.fill('a'.repeat(40))
  await consent.and(page.locator(':not(:checked)')).waitFor()
  await consent.check()
  assert(await importFile.isDisabled())
  await page.getByText('Public import is not enabled.', { exact: true }).waitFor()
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 880 })
    const diff = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    assert.equal(diff, 0)
    const box = await importFile.boundingBox()
    assert(box && box.x >= 0 && box.x + box.width <= width)
  }
  await page.goBack()
  await role('heading', 'Software projects').waitFor()
  await page.goForward()
  await example()
  await page.reload()
  await repo.waitFor()
  assert.equal(await repo.inputValue(), '')
  const profiles = ['atlas-owner', 'atlas-operator', 'atlas-viewer', 'cedar-owner']
  for (const profile of profiles.slice(1)) {
    await page.goto(origin + catalog.replace('atlas-owner', profile))
    await page.getByText('Public import is not enabled.', { exact: true }).waitFor()
    assert.equal(await repo.inputValue(), '')
    await example()
    await consent.check()
    assert(await importFile.isDisabled())
  }
  assert.deepEqual([...new Set(requests)].sort(), profiles.sort())
  assert.deepEqual(errors, [])
  console.log(
    'PASS public catalog default-off, explicit consent invalidation, keyboard, 3 widths, reload, history and 4 profiles, loopback GET only',
  )
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    await exercise(process.argv[2], await browser.newPage())
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
