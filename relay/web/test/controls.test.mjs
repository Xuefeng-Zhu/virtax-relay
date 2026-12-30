import assert from 'node:assert/strict'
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
const { CheckTable } = await server.ssrLoadModule('/src/ui.tsx')
const { SectionTabs } = await server.ssrLoadModule('/src/SectionTabs.tsx')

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
