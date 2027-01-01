import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { projectPasses, AcceptanceReview } = await vite.ssrLoadModule('/src/Factory.tsx')

const spec = { spec_sha256: '1'.repeat(64), base_sha256: '2'.repeat(64) }
const examples = [
  { input: '2m15s', expected: '135000' },
  { input: '5soops', expected: 'ValueError' },
]
const brief = { project: 'synthetic/timers', goal: 'Convert time', examples }
const checks = examples.map((e) => ({ ...e, actual: e.expected, ok: true }))
const b = { branch_id: 'b', passed: 2, total: 2, checks }
const job = { manifest: { ...spec, artifact: 'duration.py', brief }, status: 'review' }
const data = {
  job,
  acceptance: { ...spec, branches: [b] },
  run: { branches: [{ name: 'candidate-b', id: 'b' }] },
}
const html = (props) => renderToStaticMarkup(createElement(AcceptanceReview, { data: props }))

test('legacy jobs have no project gate or project panel', () => {
  const legacy = { job: { manifest: {} } }
  assert(projectPasses(legacy, 'b'))
  assert.equal(html(legacy), '')
})

test('a passing row is bound to the branch, requirement and starting file', () => {
  assert(projectPasses(data, 'b'))
  assert(!projectPasses(data, 'a'))
  assert(!projectPasses({ ...data, acceptance: undefined }, 'b'))
  for (const key of Object.keys(spec)) {
    const stale = { ...data, acceptance: { ...data.acceptance, [key]: '0'.repeat(64) } }
    assert(!projectPasses(stale, 'b'))
    assert(html(stale).includes('role="alert"'))
  }
})

test('positive counters alone cannot satisfy a requirement', () => {
  for (const invalid of [
    [checks[0]],
    [checks[0], checks[0]],
    [{ ...checks[0], ok: false }, checks[1]],
    [{ ...checks[0], actual: '999' }, checks[1]],
    [{ ...checks[0], expected: '999' }, checks[1]],
  ]) {
    const acceptance = { ...spec, branches: [{ ...b, checks: invalid }] }
    assert(!projectPasses({ ...data, acceptance }, 'b'))
  }
})

test('partial matches still explain why no candidate qualifies', () => {
  const branches = ['a', 'b'].map((id) => ({
    id,
    name: 'candidate-' + id,
    state: { passed: id === 'a' ? 6 : 8, total: 8 },
  }))
  const results = branches.map(({ id }) => ({
    ...b,
    branch_id: id,
    passed: 1,
    checks: [{ ...checks[0], actual: '999', ok: false }, checks[1]],
  }))
  const review = {
    job,
    run: { branches },
    acceptance: { ...spec, branches: results },
  }
  const warning = 'No candidate passes both the original tests and your examples'
  assert(html(review).includes(warning))
  // A matches every example but misses regressions. B misses one example.
  results[0] = { ...b, branch_id: 'a' }
  assert(html(review).includes(warning))
  results[1] = b
  assert(!html(review).includes(warning))
  assert(!html(data).includes(warning))
})
