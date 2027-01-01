// Black-box native field QA. The worker never receives expected results.
// Import as static markup only. No repo scripts, assets, submissions or service workers.
const { chromium } = require('../web/node_modules/playwright')
const { existsSync, readFileSync } = require('node:fs')
const assert = require('node:assert/strict')

async function inspect({ html, id, values, first }) {
  assert(typeof html === 'string' && Buffer.byteLength(html) <= 25000)
  assert(/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(id))
  assert(Array.isArray(values) && values.length >= 2 && values.length <= 8)
  assert(values.every((s) => typeof s === 'string' && s.length <= 60))
  assert(Number.isInteger(first) && first >= 0 && first < values.length)
  const executablePath = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].find((file) => existsSync(file))
  const browser = await chromium.launch({
    executablePath,
    args: [
      '--disable-background-networking',
      '--disable-component-update',
      '--host-resolver-rules=MAP * ~NOTFOUND',
    ],
  })
  try {
    const ctx = await browser.newContext({
      javaScriptEnabled: false,
      offline: true,
      serviceWorkers: 'block',
      acceptDownloads: false,
    })
    const url = 'https://relay-form.invalid/document'
    let loaded = false
    await ctx.route('**/*', (route) => {
      const req = route.request()
      if (
        loaded ||
        req.url() !== url ||
        req.method() !== 'GET' ||
        req.resourceType() !== 'document'
      )
        return route.abort()
      loaded = true
      return route.fulfill({
        status: 200,
        contentType: 'text/html; charset=utf-8',
        headers: {
          'Content-Security-Policy':
            "sandbox allow-same-origin; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
          'X-DNS-Prefetch-Control': 'off',
        },
        body: html,
      })
    })
    const p = await ctx.newPage()
    p.setDefaultTimeout(4400)
    await p.goto(url, { waitUntil: 'domcontentloaded' })
    assert(loaded)
    const input = p.locator('#' + id)
    assert.equal(await input.count(), 1)
    assert((await input.isVisible()) && (await input.isEditable()))
    assert(
      await input.evaluate(
        (el) =>
          el instanceof HTMLInputElement && !!el.form && !el.form.noValidate && el.willValidate,
      ),
    )
    const visit = [first, ...values.map((_, i) => i).filter((i) => i !== first)]
    const observations = []
    for (const index of visit) {
      await input.fill(values[index])
      await input.press('Tab')
      assert.equal(await input.inputValue(), values[index], 'Chrome changed the test value')
      const result = await input.evaluate((el) => {
        const valid = el.checkValidity()
        const state = el.validity
        const reason = valid
          ? 'valid'
          : state.valueMissing
            ? 'missing'
            : state.patternMismatch
              ? 'pattern'
              : state.typeMismatch
                ? 'type'
                : 'other'
        return { valid, reason }
      })
      assert.equal(p.url(), url)
      assert.equal(ctx.pages().length, 1)
      observations.push({ index, ...result })
    }
    return observations.sort((a, b) => a.index - b.index)
  } finally {
    await browser.close()
  }
}
inspect(JSON.parse(readFileSync(0, 'utf8')))
  .then((result) => process.stdout.write(JSON.stringify(result)))
  .catch((error) => {
    console.error(error.name, 'Could not confirm field behavior in Chrome')
    process.exitCode = 1
  })
