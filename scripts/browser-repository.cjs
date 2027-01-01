// Verify a fresh local controller without any model or mutation: node scripts/browser-repository.cjs http://127.0.0.1:8744
const assert = require('node:assert/strict')
const { chromium } = require('../web/node_modules/playwright')

async function verify(origin, page) {
  assert(/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/.test(origin))
  const blocked = [],
    errors = []
  page.setDefaultTimeout(10000)
  page.on('pageerror', (err) => errors.push(err.message))
  page.on('response', (res) => {
    if (res.status() >= 400) errors.push([res.status(), new URL(res.url()).pathname])
  })
  await page.route('**/*', (route) => {
    const req = route.request()
    if (new URL(req.url()).origin !== origin || req.method() !== 'GET') {
      blocked.push(req.method())
      return route.abort()
    }
    return route.continue()
  })
  const role = (kind, name) => page.getByRole(kind, { name, exact: true })
  const enter = async (name) => {
    await role('link', name).focus()
    await page.keyboard.press('Enter')
  }
  const noRun = async () => {
    await page.getByText('history only', { exact: true }).waitFor()
    assert(await role('button', 'Prepare run').isDisabled())
    assert(await page.locator('.prx-checkbox input').isDisabled())
  }
  await page.goto(origin)
  await enter('Open projects')
  await enter('Public repository · vercel/ms exercise')
  const id = '/?profile=atlas-owner#/projects/repo'
  await page.waitForURL(origin + id)
  await noRun()
  assert(await role('button', 'Connect compute').isVisible())
  const selects = page.locator('select.prx-select')
  assert(await selects.nth(1).isDisabled())
  await selects.first().selectOption('vercel/ms')
  await selects.nth(1).selectOption('1c6264b795492e8fdecbc82cb8802fcfbfc08d26')
  await role('textbox', 'Requirement').fill('Support fortnight and fn without private input.')
  await role('button', 'Add example').click()
  await role('textbox', 'Input 3').fill('3fn')
  await role('textbox', 'Expected 3').fill('3628800000')
  await noRun()
  const feedback = role('combobox', 'Test feedback')
  assert.equal(await feedback.inputValue(), '0')
  assert.equal(await feedback.locator('option').count(), 4)
  await feedback.focus()
  // Type-ahead selects the named option without opening a platform-specific native menu.
  await page.keyboard.type('Allow up', { delay: 45 })
  assert.equal(await feedback.inputValue(), '3')
  await role('textbox', 'Input 3').fill('2ftn')
  await role('textbox', 'Expected 3').fill('2419200000')
  assert.match(await page.locator('.prx-checkbox').innerText(), /Up to 3 Vibe Pro sessions/)
  await feedback.selectOption('2')
  await noRun()
  assert.match(await page.locator('.prx-checkbox').innerText(), /Up to 2 Vibe Pro sessions/)
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 900 })
    await page.evaluate(() => document.fonts.ready)
    assert((await page.evaluate(() => document.documentElement.scrollWidth)) <= width)
    const label = await page.locator('.prx-checkbox span').first().boundingBox()
    assert(label.width > 100 && label.height < 220)
  }
  await feedback.selectOption('0')
  assert.match(await page.locator('.prx-checkbox').innerText(), /One Vibe Pro session/)
  await page.goBack()
  await role('heading', 'Software projects').waitFor()
  await page.goForward()
  await noRun()
  await page.reload()
  await noRun()
  for (const profile of ['atlas-viewer', 'atlas-operator', 'cedar-owner']) {
    await page.goto(origin + id.replace('atlas-owner', profile))
    await noRun()
    assert.equal(await role('button', 'Connect compute').count(), profile === 'cedar-owner' ? 1 : 0)
    assert(!(await role('textbox', 'Requirement').inputValue()).includes('without private input'))
  }
  assert.deepEqual(blocked, [])
  assert.deepEqual(errors, [])
  console.log(
    'PASS default-off, feedback limits, alias, keyboard, pin selection, editing, 3 widths, back/forward, reload, 4 profiles, only loopback GETs',
  )
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    await verify(process.argv[2], await browser.newPage())
  } finally {
    await browser.close()
  }
})().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
