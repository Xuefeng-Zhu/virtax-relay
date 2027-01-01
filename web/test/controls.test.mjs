import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { after, test } from 'node:test'
import { createElement as h } from 'react'
import { renderToStaticMarkup as render } from 'react-dom/server'
import { createServer } from 'vite'
import { assertButtonDisabled } from './form-assertions.mjs'

const server = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => server.close())
const ui = (name) => server.ssrLoadModule('/src/components/ui/' + name + '.tsx')
const { Button } = await ui('button')
const { Input } = await ui('input')
const { Textarea } = await ui('textarea')
const { Badge } = await ui('badge')
const { statusTone } = await server.ssrLoadModule('/src/status.ts')
const { CheckTable, EmptyState, ErrorState } = await server.ssrLoadModule('/src/ui.tsx')
const { SectionTabs } = await server.ssrLoadModule('/src/SectionTabs.tsx')

const { Trail } = await ui('breadcrumb')
const { Loading } = await ui('skeleton')
const { ExecutionDetails } = await server.ssrLoadModule('/src/ExecutionDetails.tsx')

const chrome = {
  skip: process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome',
}

async function controlsPage(t, markup, reducedMotion) {
  const { chromium } = await import('playwright')
  const browser = await chromium.launch({ channel: 'chrome' })
  t.after(() => browser.close())
  const page = await browser.newPage({ reducedMotion })
  await page.setContent(markup)
  for (const file of ['ui', 'style', 'relaySystem', 'controls', 'navigation', 'motion']) {
    const content = await readFile(new URL('../src/' + file + '.css', import.meta.url), 'utf8')
    await page.addStyleTag({ content })
  }
  return page
}

test('secondary controls cannot submit a form implicitly and button-like links stay links', () => {
  const auxiliary = render(h(Button, { disabled: true }, 'Remove example'))
  assert.match(auxiliary, /type="button"/)
  assertButtonDisabled(auxiliary, 'Remove example')
  const submit = render(h(Button, { type: 'submit', variant: 'default', form: 'spec' }, 'Save'))
  assert.match(submit, /type="submit"/)
  assert.match(submit, /form="spec"/)
  const download = render(
    h(Button, { asChild: true }, h('a', { href: '#/draft', download: true }, 'Export')),
  )
  assert.match(download, /^<a [^>]*href="#\/draft"/)
  assert.match(download, / download=""/)
  assert.doesNotMatch(download, /<button| type=/)
})

test(
  'pressed feedback wins over hover, keyboard focus is visible and disabled controls stay still',
  chrome,
  async (t) => {
    const variants = ['default', 'outline', 'secondary', 'destructive', 'ghost', 'link', 'plain']
    const buttons = variants.map((variant) => render(h(Button, { variant }, variant))).join('')
    const field = render(h(Input, { 'aria-label': 'Filter' }))
    const markup = buttons + '<fieldset disabled>' + buttons + '</fieldset>' + field
    const page = await controlsPage(t, markup, 'reduce')

    const appearance = (locator) =>
      locator.evaluate((el) => {
        const { backgroundColor, color, borderColor, opacity, cursor } = getComputedStyle(el)
        return { backgroundColor, color, borderColor, opacity, cursor }
      })
    const focused = () => page.evaluate(() => getComputedStyle(document.activeElement).outline)
    await page.keyboard.press('Tab')
    const ring = await focused()
    assert.match(ring, /2px solid/)
    for (const variant of variants) {
      const button = page.locator('button[data-variant="' + variant + '"]')
      const enabled = button.first()
      const disabled = button.last()
      const idle = await appearance(enabled)
      await enabled.hover()
      const hover = await appearance(enabled)
      assert.notDeepEqual(hover, idle, variant)
      await page.mouse.down()
      assert.notDeepEqual(await appearance(enabled), hover, variant)
      await page.mouse.up()
      const unavailable = await appearance(disabled)
      assert.equal(unavailable.cursor, 'not-allowed')
      assert.ok(Number(unavailable.opacity) < 1)
      await disabled.hover()
      assert.deepEqual(await appearance(disabled), unavailable)
      await page.mouse.down()
      assert.deepEqual(await appearance(disabled), unavailable)
      await page.mouse.up()
    }
    await page.locator('button:enabled').last().focus()
    await page.keyboard.press('Tab')
    assert.equal(await page.locator('input:focus-visible').count(), 1)
    assert.equal(await focused(), ring)
  },
)

test('hover transitions stop on press or focus and reduced motion stops loading animations', chrome, async (t) => {
  const markup = render(
    h(
      'main',
      null,
      h(Button, null, 'Open'),
      h(Button, { disabled: true }, 'Save'),
      h(Input, { 'aria-label': 'Filter' }),
      h(Loading, { rows: 1 }, 'Loading reviews'),
    ),
  )
  const page = await controlsPage(t, markup, 'no-preference')
  const button = page.locator('button:enabled')
  const input = page.locator('input')
  const disabled = page.locator('button:disabled')
  const loading = page.getByRole('status')
  const animations = (locator) => locator.evaluate((el) => el.getAnimations({ subtree: true }).length)
  const hover = async (control, property) => {
    await control.hover()
    const { properties, durations, easing } = await control.evaluate((el) => {
      const style = getComputedStyle(el)
      return {
        properties: style.transitionProperty.split(', '),
        durations: style.transitionDuration.split(', '),
        easing: style.transitionTimingFunction,
      }
    })
    assert.ok(properties.includes(property))
    for (const name of properties) assert.match(name, /^(color|[a-z-]+-color|box-shadow|opacity)$/)
    for (const duration of durations) assert.equal(duration, '0.12s')
    return easing
  }

  const easing = await hover(button, 'background-color')
  await page.mouse.down()
  assert.equal(await animations(button), 0)
  await page.mouse.up()
  await disabled.hover()
  assert.equal(await animations(disabled), 0)
  assert.equal(await hover(input, 'border-color'), easing)
  await input.focus()
  assert.equal(await animations(input), 0)
  assert.equal(await animations(loading), 2)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await button.hover()
  assert.equal(await animations(page.locator('main')), 0)
})

test('typed fields retain constraints and accessible validation without extra form controls', () => {
  const markup = render(
    h(
      'form',
      null,
      h(Input, { type: 'number', min: 1, max: 8, name: 'budget', required: true, defaultValue: 3 }),
      h(Textarea, {
        name: 'spec',
        maxLength: 200,
        defaultValue: 'First\nSecond',
        'aria-invalid': true,
        'aria-describedby': 'problem',
      }),
      h(Input, { type: 'checkbox', name: 'approval', disabled: true }),
    ),
  )
  assert.equal((markup.match(/<input /g) ?? []).length, 2)
  for (const text of [
    'type="number"',
    'min="1"',
    'max="8"',
    'required=""',
    'name="budget"',
    'value="3"',
    'name="spec"',
    'First\nSecond',
    'aria-invalid="true"',
    'aria-describedby="problem"',
  ])
    assert.ok(markup.includes(text), text)
  assert.match(markup, /<input\b(?=[^>]*type="checkbox")(?=[^>]*disabled="")[^>]*>/)
  assert.doesNotMatch(markup, / checked=/)
})

test('current run and compute states stay distinct and unknown states do not imply readiness', () => {
  for (const [states, expected] of [
    [['ready', 'verified', 'published'], 'positive'],
    [['busy', 'checking', 'running'], 'info'],
    [['interrupted', 'paused', 'stale', 'held', 'awaiting_agent', 'disconnected'], 'warning'],
    [['revoked', 'blocked', 'expired', 'rejected'], 'danger'],
    [['unlinked', 'not ready', 'unknown', 'constructor', '__proto__'], 'neutral'],
  ])
    for (const state of states) {
      const label = render(
        h(Badge, { variant: statusTone(state), 'aria-live': 'polite', 'data-state': state }, state),
      )
      assert.match(label, new RegExp('data-variant="' + expected + '"'))
      assert.ok(label.includes('aria-live="polite"') && label.includes('>' + state + '</span>'))
    }
})

test('comparison has one keyboard scroll region and distinct row and column headers', () => {
  const markup = render(
    h(CheckTable, {
      label: 'Candidate examples',
      headers: ['Input', 'Expected'],
      rows: [{ key: 'a', cells: ['2m', '120000'] }],
      highlight: [1],
    }),
  )
  assert.equal((markup.match(/role="region"/g) ?? []).length, 1)
  assert.match(markup, /aria-label="Candidate examples"[^>]*><table /)
  assert.equal((markup.match(/scope="col"/g) ?? []).length, 2)
  assert.match(markup, /scope="row"[^>]*>2m<\/th>/)
  assert.match(markup, /<td [^>]*class="ruiTable__hl"[^>]*>120000<\/td>/)
})

test('branch tabs mount the selected evidence once and keep the filter outside the tablist', () => {
  const html = render(
    h(
      SectionTabs,
      {
        value: 'history',
        items: [
          { id: 'tests', label: 'Tests', disabled: true },
          { id: 'history', label: 'History' },
        ],
        label: 'Branch',
        onChange() {},
        extra: h(Button, {}, 'Filter'),
      },
      'Selected proof',
    ),
  )
  assert.equal(html.split('Selected proof').length, 2)
  assert.match(html, /role="tablist"[^>]*aria-label="Branch"/)
  assert.match(html, /<button\b(?=[^>]*role="tab")(?=[^>]*disabled="")[^>]*>Tests</)
  assert.match(html, /<button\b(?=[^>]*role="tab")(?=[^>]*aria-selected="true")[^>]*>History</)
  assert.ok(
    html.indexOf('Filter') > html.indexOf('History</button></div>') &&
      html.includes('History</button></div>'),
  )
})

test('trails link to ancestors only, with one inert current page', () => {
  const html = render(
    h(Trail, {
      items: [
        { label: 'Projects', href: '#/projects' },
        { label: 'A&B' },
        { label: 'Audit', href: '#/unsupported' },
      ],
    }),
  )
  assert.match(html, /aria-label="Breadcrumb"/)
  assert.equal(html.match(/aria-current="page"/g)?.length, 1)
  assert.equal(html.match(/href=/g)?.length, 1)
  assert.match(html, /href="#\/projects"/)
  assert.match(html, /A&amp;B/)
})
test('state messages keep heading levels, decorative icons and recovery actions accessible', () => {
  const empty = render(h(EmptyState, { title: 'No tasks yet' }))
  assert.match(empty, /<h2[^>]*>No tasks yet<\/h2>/)
  assert.doesNotMatch(empty, /role="alert"|<button/)
  const inline = render(h(EmptyState, { compact: true, title: 'No matches' }))
  assert.match(inline, /data-compact="true"/)
  assert.doesNotMatch(inline, /<h[1-6]/)
  const error = render(h(ErrorState, {
    page: true,
    title: 'Tasks unavailable',
    description: 'Please try again.',
    action: h(Button, null, 'Retry'),
  }))
  assert.equal(error.match(/role="alert"/g)?.length, 1)
  assert.match(error, /<h1[^>]*>Tasks unavailable<\/h1>/)
  assert.match(error, /Please try again\./)
  assert.match(error, /<button[^>]*type="button"[^>]*>Retry<\/button>/)
  for (const message of [empty, inline, error]) {
    assert.match(message, /aria-hidden="true"><svg/)
  }
})

test('one loading announcement, decorative bounded skeletons, no spurious actions', () => {
  const html = render(h(Loading, { rows: 99 }, 'Loading reviews'))
  assert.equal(html.match(/role="status"/g)?.length, 1)
  assert.equal(html.match(/data-slot="skeleton" aria-hidden="true"/g)?.length, 4)
  assert.ok(!html.includes('button'))
  assert.doesNotMatch(render(h(Loading, { rows: 0 }, 'Saving')), /skeleton/)
})

test('a local run cannot claim a VM snapshot or imply selection from success alone', () => {
  const sha256 = 'a'.repeat(64)
  const final = { number: 2, sha256, passed: true, checks_passed: 56, checks_total: 56 }
  const execution = {
    run_id: 'wr_example',
    runtime: 'local-fork',
    source: 'workstream',
    workflow_version: 1,
    stage: 'tested',
    status: 'completed',
    capabilities: [],
    events: [],
    checkpoints: [{ id: 'cp_process', kind: 'local-fork', generation: 1, readiness: 'released' }],
    branches: [
      {
        name: 'B',
        generation: 1,
        attempts: [{ ...final, number: 1, passed: false, checks_passed: 48 }, final],
      },
    ],
  }
  const detail = (selected) =>
    render(h(ExecutionDetails, { execution: { ...execution, selected } }))
  assert.equal(render(h(ExecutionDetails)), '')
  const html = detail({ branch: 'B', sha256 })
  assert.equal(html.match(/>Selected</g)?.length, 1)
  assert.match(html, /no VM snapshot/)
  assert.match(html, /48\/56 passed/)
  assert.match(html, /56\/56 passed/)
  assert.doesNotMatch(html, /Restore verified|<button/)
  for (const candidate of [null, { branch: 'A', sha256 }, { branch: 'B', sha256: 'other' }])
    assert.doesNotMatch(detail(candidate), />Selected</)
})

test('checkpoint readiness and current resource state do not infer a verified restore', () => {
  const execution = {
    run_id: 'example',
    source: 'fleet',
    workflow_version: 1,
    runtime: 'emulator',
    stage: 'review',
    status: 'paused',
    events: [],
    branches: [],
    capabilities: [],
    checkpoints: ['requested', 'shared-ready', 'released'].map((readiness, i) => ({
      id: 'c' + i,
      kind: 'emulator-point',
      readiness,
      generation: 1,
      restored_verified: i === 2,
    })),
  }
  const html = render(h(ExecutionDetails, { execution }))
  for (const state of ['requested', 'shared-ready', 'released']) assert.ok(html.includes(state))
  assert.equal(html.match(/Restore verified/g)?.length, 1)
  assert.doesNotMatch(html, /Virtax|Available actions|<button/)
})
