// Browser worker for two verified static exports. Never given the user's expected rows,
// a model reply, a remote URL or permissions to control the Relay dashboard.
const { chromium } = require('../web/node_modules/playwright')
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const assert = require('node:assert/strict')

function serve(dir) {
  const base = fs.realpathSync(dir)
  assert(/^\/private\/tmp\/appbuild-[A-Za-z0-9_-]+\/(?:examples\/react\/dist|out)$/.test(base))
  const mime = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.txt': 'text/plain',
    '.json': 'application/json',
    '.woff2': 'font/woff2',
  }
  return http.createServer((req, res) => {
    const fail = () => {
      res.writeHead(404)
      res.end()
    }
    try {
      if (req.method !== 'GET' || req.headers.host !== '127.0.0.1:' + req.socket.localPort)
        return fail()
      const pathname = new URL(req.url, 'http://127.0.0.1').pathname
      const file = pathname === '/' ? 'index.html' : decodeURIComponent(pathname.slice(1))
      const type = mime[path.extname(file)]
      if (!type || !/^[-A-Za-z0-9._/]+$/.test(file) || file.includes('..')) return fail()
      const full = fs.realpathSync(path.join(base, file))
      if (
        !full.startsWith(base + '/') ||
        !fs.statSync(full).isFile() ||
        fs.statSync(full).size > 5000000
      )
        return fail()
      const bytes = fs.readFileSync(full)
      res.writeHead(200, {
        'Content-Type': type,
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy':
          "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-src 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'",
      })
      res.end(bytes)
    } catch {
      fail()
    }
  })
}
async function run({ dir, adapter, probe }) {
  assert(['react', 'next'].includes(adapter))
  assert(['ship', 'stock', 'return'].includes(probe))
  const a = probe[0].toUpperCase() + probe.slice(1) + ' blue parcel',
    b = a + 's',
    c = 'Check packing slip'
  const next = adapter === 'next'
  const server = serve(dir)
  await new Promise((resolve, reject) =>
    server.once('error', reject).listen(0, '127.0.0.1', resolve),
  )
  const origin = 'http://127.0.0.1:' + server.address().port
  const observed = [],
    frames = []
  let browser
  try {
    browser = await chromium.launch({
      channel: 'chrome',
      args: [
        '--disable-component-update',
        '--disable-background-networking',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      ],
    })
    for (const flow of ['exact', 'case', 'spaces', 'lifecycle']) {
      const ctx = await browser.newContext({
        acceptDownloads: false,
        serviceWorkers: 'block',
        colorScheme: 'light',
        viewport: { width: 880, height: 650 },
        reducedMotion: 'reduce',
      })
      let errors = 0
      await ctx.route('**/*', (r) => {
        const req = r.request(),
          url = new URL(req.url())
        if (url.origin !== origin || req.method() !== 'GET') {
          errors++
          return r.abort()
        }
        return r.continue()
      })
      const p = await ctx.newPage()
      p.setDefaultTimeout(5200)
      p.on('pageerror', () => errors++)
      p.on('dialog', async (d) => {
        errors++
        await d.dismiss()
      })
      const btn = (name) => p.getByRole('button', { name, exact: true })
      const field = p.locator(next ? '#new-title' : 'input.new-todo')
      const labels = p.locator(
        next
          ? 'ul[aria-label="Tasks"] li label[for^="c-"]'
          : '.todo-list [data-testid="todo-item-label"]',
      )
      const item = (title) =>
        p
          .locator('li[data-testid="todo-item"]')
          .filter({ has: p.getByText(title, { exact: true }) })
      const ready = async () => {
        if (next)
          await p
            .locator('header [aria-live="polite"]')
            .filter({ hasText: /active, \d+ done/ })
            .waitFor()
        await field.waitFor()
      }
      const read = async (key) => {
        // Wait through the next paint and pending React effects before observing visible labels.
        await p.evaluate(
          () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))),
        )
        assert.equal(new URL(p.url()).origin, origin)
        assert.equal(ctx.pages().length, 1)
        const titles = (await labels.filter({ visible: true }).allTextContents()).sort()
        observed.push({ key, titles })
        if (['spaces', 'clear'].includes(key)) {
          await field.blur()
          const bytes = await p.screenshot({ animations: 'disabled' })
          frames.push({ key, png: bytes.toString('base64') })
        }
      }
      const add = async (title) => {
        await field.fill(title)
        if (next) await btn('Add task').click()
        else await field.press('Enter')
        assert.equal(await field.inputValue(), '')
      }
      const filter = async (name) => {
        if (next) {
          const target = p
            .getByRole('group', { name: 'Filter tasks' })
            .getByRole('button', { name: new RegExp('^' + name + '\\s') })
          await target.click()
          assert.equal(await target.getAttribute('aria-pressed'), 'true')
        } else {
          const link = p.getByRole('link', {
            name: name === 'Done' ? 'Completed' : name,
            exact: true,
          })
          await link.click()
          await p
            .locator('.filters a.selected')
            .filter({ hasText: name === 'Done' ? 'Completed' : name })
            .waitFor()
        }
      }
      await p.goto(origin, { waitUntil: 'domcontentloaded' })
      await ready()
      await add(a)
      await labels.first().waitFor()
      if (flow !== 'lifecycle') {
        await add(
          flow === 'case' ? a.toUpperCase() : flow === 'spaces' ? a.replaceAll(' ', '   ') : a,
        )
        await read(flow)
      } else {
        await add(b)
        await read('create')
        if (next) {
          await btn('Edit ' + b).click()
          await p.getByLabel('Task title', { exact: true }).fill(c)
          await btn('Save').click()
        } else {
          await item(b).locator('label').dblclick()
          await p.getByLabel('Edit todo').fill(c)
          await p.getByLabel('Edit todo').press('Enter')
        }
        await read('edit')
        if (next) await p.getByRole('checkbox', { name: a, exact: true }).check()
        else await item(a).locator('.toggle').check()
        await filter('Active')
        await read('active')
        await filter('Done')
        await read('done')
        await filter('All')
        await add(a)
        await filter('Active')
        await read('reopen')
        await filter('All')
        await btn('Clear completed').click()
        await read('clear')
        if (next) {
          await p.reload({ waitUntil: 'domcontentloaded' })
          await ready()
          await read('reload')
          await btn('Delete ' + c).click()
        } else {
          await item(c).hover()
          await item(c).getByRole('button', { name: 'Delete todo' }).click()
        }
        await read('delete')
      }
      assert.equal(errors, 0, 'application error or external request')
      await ctx.close()
    }
    return { observed, frames, chrome: browser.version() }
  } finally {
    await browser?.close()
    server.closeAllConnections()
    await new Promise((resolve) => server.close(resolve))
  }
}
run(JSON.parse(fs.readFileSync(0, 'utf8')))
  .then((x) => process.stdout.write(JSON.stringify(x)))
  .catch((e) => {
    console.error(e.name, String(e.message).slice(0, 420))
    process.exitCode = 1
  })
