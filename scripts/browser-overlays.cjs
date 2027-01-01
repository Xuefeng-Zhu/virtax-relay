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
  const menu = at('button', 'Switch role')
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
  async function navigateTabs(listName, firstName, nextName) {
    const list = at('tablist', listName)
    const first = list.getByRole('tab', { name: firstName, exact: true })
    const next = list.getByRole('tab', { name: nextName, exact: true })
    await first.focus()
    await key('ArrowRight')
    const panel = page.getByRole('tabpanel', { name: nextName, exact: true })
    await panel.waitFor()
    assert(await focused(next))
    assert.equal(await next.getAttribute('aria-selected'), 'true')
    assert.equal(await next.getAttribute('aria-controls'), await panel.getAttribute('id'))
    assert.equal(await panel.getAttribute('aria-labelledby'), await next.getAttribute('id'))
    await key('Home')
    await page.getByRole('tabpanel', { name: firstName, exact: true }).waitFor()
    assert(await focused(first))
    assert(
      await first.evaluate((el) => {
        const css = getComputedStyle(el)
        return css.outlineStyle !== 'none' && parseFloat(css.outlineOffset) < 0
      }),
      listName + ' focus ring fits the scroll area',
    )
  }
  await page.setViewportSize({ width: 1440, height: 940 })
  await page.goto(origin)
  await at('tablist', 'Recorded run detail').waitFor()
  await page.evaluate(() => document.fonts.ready)
  await capture('landing', 1440)
  await navigateTabs('Recorded run detail', 'Checks', 'Outcome')
  await page.goto(origin + '/#/evidence/single')
  await navigateTabs('Recorded branch details', 'Tests', 'Diff')
  await page.goto(origin + '/#/evidence/pair')
  await navigateTabs('Recovery details', 'Tests', 'Files')
  await page.goto(sample + (id ? 'projects/workstreams/' + id : 'projects'))
  await menu.waitFor()
  await page.evaluate(() => document.fonts.ready)
  if (id) {
    await at('tab', 'Review').waitFor()
    const review = page.getByRole('tablist')
    const comparison = page.getByRole('region', { name: 'Acceptance checks table' })
    await comparison.waitFor()
    assert.equal(await comparison.locator('table[data-slot="table"]').count(), 1)
    assert.equal(await comparison.locator('th[scope="col"]').count(), 4)
    assert.equal(await page.locator('button button, a button, button a').count(), 0)
    for (const width of [1440, 390, 320]) {
      await page.setViewportSize({ width, height: width === 1440 ? 940 : 844 })
      await capture('review', width)
    }
    await navigateTabs(await review.getAttribute('aria-label'), 'Review', 'Changes')
    await capture('focused-review', 320)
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
    assert.equal(await pop.getByRole('menuitem').count(), 4)
    for (const role of ['owner', 'operator', 'viewer']) {
      assert(await at('menuitem', 'Atlas ' + role).isVisible())
    }
    assert.equal(await at('menuitem', 'Atlas owner').getAttribute('aria-current'), 'page')
    assert.equal(await pop.getByText(/Cedar/).count(), 0)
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
  const options = palette.getByRole('option')
  const selected = palette.getByRole('option', { selected: true })
  const optionIds = () => options.evaluateAll((nodes) => nodes.map((n) => n.dataset.value))
  const initial = await optionIds()
  assert.deepEqual(initial.slice(-2), ['templates', 'evidence'])
  const goTo = palette.getByRole('group', { name: 'Go to' })
  assert.deepEqual(await goTo.getByRole('option').allInnerTexts(), ['Templates', 'Evidence'])
  const checkSelection = async (value) => {
    assert.equal(await selected.getAttribute('data-value'), value)
    assert.equal(await query.getAttribute('aria-activedescendant'), await selected.getAttribute('id'))
  }
  await checkSelection(initial[0])
  await key('ArrowDown')
  await checkSelection(initial[1])
  for (const name of ['Home', 'Projects', 'Tasks', 'Blueprints', 'Reviews', 'Settings']) {
    await query.fill(name)
    await goTo.getByRole('option', { name, exact: true, selected: true }).waitFor()
    await query.clear()
    assert.deepEqual(await optionIds(), initial)
    await checkSelection(initial[0])
  }
  await query.fill('no-such-result-195')
  assert.equal(await options.count(), 0)
  assert.equal(await query.getAttribute('aria-activedescendant'), null)
  await query.fill('   ')
  assert.deepEqual(await optionIds(), initial)
  await checkSelection(initial[0])
  await query.fill('Compute')
  await palette.getByRole('option', { name: 'Compute', exact: true, selected: true }).waitFor()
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
    assert.equal(await page.locator('.rxRailAction').count(), 0)
    assert.equal(await page.locator('main').getByRole('button', { name: 'New job' }).count(), 1)
    await at('button', 'New job').click()
    const form = at('dialog', 'New job')
    const task = at('combobox', 'Task')
    await task.click()
    assert(await task.evaluate((n) => n.matches(':open')))
    await capture('choices', 1440)
    await key('Escape')
    await form.waitFor()
    assert(!(await task.evaluate((n) => n.matches(':open'))))
    await task.selectOption('invoice')
    assert.equal(await task.inputValue(), 'invoice')
    await task.selectOption('duration')
    await form.getByText('Advanced options', { exact: true }).click()
    const title = form.getByLabel('Title', { exact: true })
    await title.fill('Compare revised test thresholds')
    assert.equal(await title.getAttribute('data-slot'), 'input')
    assert.equal(
      await form.getByRole('button', { name: 'Queue job' }).getAttribute('type'),
      'submit',
    )
    assert.equal(
      await form.getByRole('button', { name: 'Close', exact: true }).getAttribute('type'),
      'button',
    )
    await capture('form', 1440)
    await dismiss(form, at('button', 'New job'))
  }
  await at('link', 'Projects').click()
  const samples = page.locator('.rxSamples > summary')
  await samples.waitFor()
  if (!(await page.locator('.rxSamples[open]').count())) await samples.click()
  await page.getByLabel('Change title', { exact: true }).focus()
  await key('Control+k')
  assert.equal(await palette.count(), 0)
  await menu.click()
  await at('menuitem', 'Switch workspace').click()
  await at('link', 'Cedar viewer').click()
  await page.waitForURL(origin + '/?profile=cedar-viewer#/fleet')
  await menu.click()
  assert.equal(await at('menuitem', 'Cedar viewer').getAttribute('aria-current'), 'page')
  assert.equal(await page.getByRole('menu').getByText(/Atlas/).count(), 0)
  await dismiss(page.getByRole('menu'), menu)
  await trigger.click()
  await query.waitFor()
  assert.equal(await at('button', 'New job').count(), 0)
  if (id) {
    await query.fill(id.slice(3, 11))
    assert.equal(await palette.getByRole('option').count(), 0)
  }
  assert.deepEqual(errors, [])
  console.log(
    'PASS landing and recorded tabs, review and form, 1440/390/320, Escape + focus, editable and nested shortcut guards, scoped read-only navigation, profile switch, no writes, warnings or errors',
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
