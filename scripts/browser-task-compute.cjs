// Real local demo entry. Check the default before any simulated pool has been linked.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs')
const assert = require('node:assert/strict')
const path = require('node:path')
const port = Number(process.argv[2])
const output = process.argv[3]
assert(Number.isSafeInteger(port) && port > 1024 && port <= 65535 && output)
const origin = 'http://127.0.0.1:' + port
fs.mkdirSync(output)
async function main() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage({
      serviceWorkers: 'block',
      viewport: { width: 1440, height: 940 },
    })
    const issues = []
    page.on('pageerror', (e) => issues.push(e.message))
    page.on('response', (r) => {
      if (r.status() >= 400) issues.push(r.status() + ' ' + new URL(r.url()).pathname)
    })
    await page.route('**/*', (route) => {
      const r = route.request()
      if (new URL(r.url()).origin !== origin || r.method() !== 'GET') {
        issues.push('Unexpected request ' + r.method())
        return route.abort()
      }
      return route.continue()
    })
    page.setDefaultTimeout(8000)
    async function shot(name, width = 1440) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : width === 320 ? 740 : 940 })
      await page.evaluate(() => document.fonts.ready)
      await page.waitForTimeout(160)
      assert(await page.evaluate(() => document.body.scrollWidth <= innerWidth), name + ' overflow')
      await page.screenshot({ path: path.join(output, name + '.png') })
      console.log('PASS', name)
    }
    const panel = page.getByRole('region', { name: 'GitHub task compute' })
    await page.goto(origin)
    await page.getByText('Open projects', { exact: true }).first().click()
    await panel.getByText('Setup required').waitFor()
    await shot('01-projects')
    for (const w of [390, 320]) await shot('02-projects-' + w, w)
    const setup = panel.getByRole('link', { name: 'Set up Virtax' })
    await setup.focus()
    await page.keyboard.press('Enter')
    await panel.getByText('Authorize one pool').waitFor()
    await shot('03-compute-320', 320)
    await shot('04-compute-390', 390)
    await shot('05-compute')
    await panel.getByRole('button', { name: 'Check again' }).click()
    await page.reload()
    await panel.getByText('Setup required').waitFor()
    assert.equal(await panel.getByText('New GitHub task').count(), 0)
    await page.goBack()
    await setup.waitFor()
    console.log('PASS reload and back, no launch')
    await page.goto(origin + '/?profile=atlas-viewer#/compute')
    await panel.getByText('Owner required').waitFor()
    assert.equal(await panel.getByText('Set up Virtax').count(), 0)
    await shot('06-viewer')
    assert.deepEqual(issues, [])
    console.log('PASS restricted role, local GETs only')
  } finally {
    await browser.close()
  }
}
main().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
