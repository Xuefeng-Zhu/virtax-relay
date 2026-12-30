// Only read the local sample. Optional third argument is a previously tested workstream.
const assert = require('node:assert/strict')
const { chromium } = require('../web/node_modules/playwright')
const path = require('node:path')
const fs = require('node:fs')
const [origin, directory, id] = process.argv.slice(2)
assert(/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/.test(origin) && new URL(origin).origin === origin)
assert(directory && (!id || /^ws_[a-f0-9]{32}$/.test(id)))
fs.mkdirSync(directory, { recursive: true })

async function test(page) {
  const errors = []
  page.setDefaultTimeout(6500)
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('console', (m) => {
    if (['error', 'warning'].includes(m.type())) errors.push(m.text().slice(0, 180))
  })
  await page.route('**/*', (route) => {
    const req = route.request()
    if (req.method() === 'GET' && new URL(req.url()).origin === origin) return route.continue()
    errors.push('unexpected write or external request')
    return route.abort()
  })
  const at = (role, name) => page.getByRole(role, { name, exact: true })
  const trigger = at('button', 'Open command palette')
  const menu = at('button', 'Switch workspace')
  const palette = at('dialog', 'Command palette')
  const query = palette.getByRole('combobox')
  const key = (k) => page.keyboard.press(k)
  const focused = (el) => el.evaluate((n) => n === document.activeElement)
  const dismiss = async (el, returnTo) => {
    await key('Escape')
    await el.waitFor({ state: 'detached' })
    if (returnTo)
      await page.waitForFunction(
        (n) => n === document.activeElement,
        await returnTo.elementHandle(),
      )
  }
  const sample = origin + '/?profile=atlas-owner#/'
  await page.goto(sample + (id ? 'projects/workstreams/' + id : 'projects'))
  await menu.waitFor()
  await page.evaluate(() => document.fonts.ready)
  const capture = async (name, w) => {
    await page.screenshot({
      path: path.join(directory, name + '-' + w + '.png'),
      animations: 'disabled',
    })
    const overflow = await page.evaluate(() =>
      [
        document.documentElement,
        ...document.querySelectorAll('[role=menu],[role=dialog],[role=listbox]'),
      ]
        .filter((n) => {
          const r = n.getBoundingClientRect()
          return (
            n.scrollWidth > n.clientWidth + 1 ||
            r.right > innerWidth + 1 ||
            r.left < -1 ||
            (n !== document.documentElement && (r.top < -1 || r.bottom > innerHeight + 1))
          )
        })
        .map((n) => [n.getAttribute('role'), n.scrollWidth, n.clientWidth]),
    )
    assert.deepEqual(overflow, [], name + ' ' + w + ' ' + JSON.stringify(overflow))
  }
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: width === 1440 ? 940 : 710 })
    if (width === 390) await at('button', 'Open workspace navigation').click()
    await trigger.click()
    await query.waitFor()
    assert(await focused(query))
    await capture('palette', width)
    await query.fill('no-such-result-195')
    assert.equal(await palette.getByRole('option').count(), 0)
    await dismiss(palette, trigger)
    if (width === 390) await at('button', 'Close workspace navigation').click()
    await menu.focus()
    await key('Enter')
    const pop = page.getByRole('menu')
    await pop.waitFor()
    assert.equal(await pop.getByRole('menuitem').count(), 7)
    await key('Control+k')
    assert.equal(await palette.count(), 0)
    await capture('workspaces', width)
    await dismiss(pop, menu)
  }
  await page.setViewportSize({ width: 1440, height: 940 })
  if (id) {
    await key('Meta+k')
    await query.fill(id.slice(3, 11))
    await palette.getByRole('option').first().waitFor()
    assert.equal(await palette.getByRole('option').count(), 1)
    await capture('filtered', 1440)
    await dismiss(palette, menu)
  }
  await key('Control+k')
  await query.waitFor()
  assert.equal(await query.inputValue(), '')
  await key('ArrowDown')
  assert.equal(await palette.getByRole('option', { selected: true }).innerText(), 'Projects')
  await query.fill('Compute')
  await key('Enter')
  await page.waitForURL(sample + 'compute')
  await at('button', 'Add compute').click()
  const setup = at('dialog', 'Add compute')
  await setup.waitFor()
  await key('Control+k')
  assert.equal(await palette.count(), 0)
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: width === 1440 ? 940 : 710 })
    await capture('compute', width)
  }
  await dismiss(setup, at('button', 'Add compute'))
  await page.setViewportSize({ width: 1440, height: 940 })
  if (id) {
    await at('button', 'New job').click()
    const form = at('dialog', 'New job')
    const task = at('combobox', 'Task')
    await task.click()
    assert(await task.evaluate(n=>n.matches(':open')))
    await capture('choices', 1440)
    await key('Escape')
    await form.waitFor()
    assert(!(await task.evaluate(n=>n.matches(':open'))))
    await task.selectOption('invoice')
    assert.equal(await task.inputValue(), 'invoice')
    await dismiss(form, at('button', 'New job'))
  }
  await at('link', 'Projects').click()
  await page.getByLabel('Change title', { exact: true }).focus()
  await key('Control+k')
  assert.equal(await palette.count(), 0)
  await menu.click()
  await at('menuitem', 'Cedar viewer').click()
  await page.waitForURL(origin + '/?profile=cedar-viewer#/fleet')
  await trigger.click()
  await query.waitFor()
  assert.equal(await at('button', 'New job').count(), 0)
  if (id) {
    await query.fill(id.slice(3, 11))
    assert.equal(await palette.getByRole('option').count(), 0)
  }
  assert.deepEqual(errors, [])
  console.log(
    'PASS 1440/390/320, Escape + focus, editable and nested shortcut guards, scoped read-only navigation, profile switch, no writes, warnings or errors',
  )
}

;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    const page = await browser.newPage({ reducedMotion: 'reduce' })
    try {
      await test(page)
    } catch (error) {
      await page.screenshot({ path: path.join(directory, 'failure.png') })
      throw error
    }
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
