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
      const file =
        pathname === '/'
          ? 'index.html'
          : pathname === '/completed/'
            ? 'completed/index.html'
            : decodeURIComponent(pathname.slice(1))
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
const KEY = 'nextjs-todo-app:todos:v1',
  SETTLE = 140
const SHOT_OPS = new Set(['inspect', 'open', 'home', 'reopen', 'reload'])
const titleOk = (t) => typeof t === 'string' && /^[A-Za-z0-9 ,.-]{1,32}$/.test(t)
function validate(dir, titles, steps) {
  assert(typeof dir === 'string' && dir, 'dir required')
  assert(Array.isArray(titles) && Array.isArray(steps), 'titles/steps must be arrays')
  for (const t of titles) assert(titleOk(t), 'invalid title ' + JSON.stringify(t))
  assert(new Set(titles).size === titles.length, 'titles must be unique')
  assert(steps.length <= 20, 'steps length must be <= 20')
  for (const s of steps) {
    assert(typeof s === 'string', 'step must be a string')
    const m = /^(add|done|reopen):(\d+)$/.exec(s)
    if (m) {
      if (m[1] !== 'reopen') assert(+m[2] < titles.length, 'index out of range: ' + s)
      continue
    }
    assert(/^(open|home|reload)$/.test(s), 'invalid step ' + JSON.stringify(s))
  }
}
async function waitHydrated(page) {
  await page.waitForLoadState('load').catch(() => {})
  if (new URL(page.url()).pathname === '/completed/')
    return page.locator('main h1').first().waitFor({ state: 'visible' })
  return page
    .locator('[aria-live="polite"]', { hasText: /active,\s*[0-9]+ done/ })
    .first()
    .waitFor({ state: 'visible' })
}
async function snap(page, op, issue) {
  const pathname = new URL(page.url()).pathname
  const path = pathname === '/completed/' ? '/completed/' : '/'
  if (pathname !== '/' && pathname !== '/completed/') issue = issue || 'unexpected path ' + pathname
  const rows =
    path === '/completed/'
      ? await page.locator('main li:visible').evaluateAll((ls) =>
          ls.map((li) => {
            const s = li.querySelector('span')
            return [(s ? s.textContent || '' : '').trim(), false]
          }),
        )
      : await page.locator('ul[aria-label="Tasks"] li:visible').evaluateAll((ls) =>
          ls.map((li) => {
            const l = li.querySelector('label[for^="c-"]'),
              c = li.querySelector('input[type="checkbox"]')
            return [(l ? l.textContent || '' : '').trim(), !!(c && c.checked)]
          }),
        )
  const store = await page.evaluate((k) => {
    try {
      const v = JSON.parse(localStorage.getItem(k) || '[]')
      return (Array.isArray(v) ? v : []).map((t) => [t.id, t.title, !!t.completed, t.createdAt])
    } catch {
      return []
    }
  }, KEY)
  if (path === '/completed/') {
    for (const row of rows) row[1] = store.some((item) => item[1] === row[0] && item[2])
  }
  const links = await page
    .locator('a[href]:visible')
    .evaluateAll((as) =>
      as.map((a) => ({ label: (a.textContent || '').trim(), href: a.getAttribute('href') })),
    )
  const controls = await page
    .locator('button:visible, input[placeholder]:visible, textarea[placeholder]:visible')
    .evaluateAll((es) =>
      es
        .map((e) =>
          /^(INPUT|TEXTAREA)$/.test(e.tagName)
            ? e.getAttribute('placeholder') || ''
            : (e.textContent || '').trim() || e.getAttribute('aria-label') || '',
        )
        .filter((s) => s),
    )
  const png =
    SHOT_OPS.has(op.split(':')[0]) || issue
      ? (await page.screenshot({ type: 'png' })).toString('base64')
      : ''
  return { op, path, rows, store, links, controls, issue: issue || '', png }
}
async function explore({ dir, titles = [], steps = [] } = {}) {
  validate(dir, titles, steps)
  const server = serve(dir)
  await new Promise((res, rej) => {
    server.once('error', rej)
    server.listen(0, '127.0.0.1', res)
  })
  const base = 'http://127.0.0.1:' + server.address().port
  const browser = await chromium.launch({
    channel: 'chrome',
    args: [
      '--disable-background-networking',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
    ],
  })
  const frames = [],
    errors = [],
    pages = new Set()
  let context
  try {
    context = await browser.newContext({
      viewport: { width: 900, height: 640 },
      colorScheme: 'light',
      reducedMotion: 'reduce',
      serviceWorkers: 'block',
    })
    context.on('page', (p) => {
      pages.add(p)
      if (pages.size > 1) errors.push('unexpected extra page')
    })
    await context.route('**/*', (route) => {
      const req = route.request()
      let u
      try {
        u = new URL(req.url())
      } catch {
        return route.abort()
      }
      if (!/^https?:$/.test(u.protocol)) return route.continue()
      return req.method() === 'GET' && u.origin === base ? route.continue() : route.abort()
    })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    page.on('pageerror', (e) => errors.push('pageerror: ' + e.message))
    page.on('crash', () => errors.push('page crashed'))
    let issue = ''
    try {
      await page.goto(base + '/', { waitUntil: 'load' })
      await waitHydrated(page)
      await page.waitForTimeout(SETTLE)
    } catch {
      issue = 'home page did not hydrate'
    }
    frames.push(await snap(page, 'inspect', issue))
    const added = new Set()
    for (const step of steps) {
      if (issue) break
      const [name, arg] = step.split(':'),
        i = arg === undefined ? -1 : +arg
      issue = ''
      try {
        if (name === 'add') {
          if (added.has(i)) issue = 'duplicate ' + step
          else {
            await page.locator('#new-title').fill(titles[i])
            await page.getByRole('button', { name: 'Add task' }).click()
            added.add(i)
          }
        } else if (name === 'done') {
          if (!added.has(i)) issue = 'done before add ' + step
          else {
            const texts = await page
              .locator('ul[aria-label="Tasks"] li:visible label[for^="c-"]')
              .allTextContents()
            const row = texts.findIndex((t) => t.trim() === titles[i])
            if (row < 0) issue = 'missing row for ' + step
            else
              await page
                .locator('ul[aria-label="Tasks"] li:visible input[type="checkbox"]')
                .nth(row)
                .click()
          }
        } else if (name === 'open' || name === 'home') {
          const href = name === 'open' ? '/completed/' : '/'
          const link = page.locator(`a[href="${href}"]:visible`).first()
          try {
            await link.waitFor({ state: 'visible', timeout: 2500 })
          } catch {
            issue = 'missing link ' + href
          }
          if (!issue) {
            await link.click()
            await waitHydrated(page)
          }
        } else if (name === 'reload') {
          await page.reload({ waitUntil: 'load' })
          await waitHydrated(page)
        } else if (name === 'reopen') {
          const rows = page.locator('main li:visible')
          if ((await rows.count()) <= i) issue = 'missing archive row ' + i + ' for ' + step
          else await rows.nth(i).locator('button').first().click()
        }
      } catch (e) {
        issue =
          issue ||
          String((e && e.message) || e)
            .split('\n')[0]
            .slice(0, 160)
      }
      if (!issue) await page.waitForTimeout(SETTLE)
      frames.push(await snap(page, step, issue))
    }
    if (errors.length) throw new Error('browser errors: ' + errors.join(' | '))
    return frames
  } finally {
    if (context) await context.close().catch(() => {})
    await browser.close().catch(() => {})
    await new Promise((res) => server.close(res))
  }
}
if (require.main === module) {
  let input = {}
  try {
    input = JSON.parse(fs.readFileSync(0, 'utf8') || '{}')
  } catch {}
  explore(input).then(
    (frames) => process.stdout.write(JSON.stringify(frames)),
    (err) => {
      process.stdout.write(JSON.stringify({ error: String((err && err.message) || err) }))
      process.exitCode = 1
    },
  )
}
module.exports = { explore }
