import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
const vite = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { readCSV, reviewEvidence, inspectCheck } = await vite.ssrLoadModule('/src/orderEvidence.ts')
const { decisionFor, reviewLinks, WorkIndex } = await vite.ssrLoadModule('/src/WorkIndex.tsx')
const { TaskProgress, PlanChanges } = await vite.ssrLoadModule('/src/TaskPlan.tsx')
const { FileProof } = await vite.ssrLoadModule('/src/OrderFiles.tsx')
const { orderImpact } = await vite.ssrLoadModule('/src/orderEvidence.ts')
const { AgentBinding } = await vite.ssrLoadModule('/src/AgentBinding.tsx')
const { boundaries, outcome, hasJourneyEvidence } = await vite.ssrLoadModule('/src/JourneyTask.tsx')
const { validPages, PageEvidence } = await vite.ssrLoadModule('/src/PageFlow.tsx')
const markup = (c, p) => renderToStaticMarkup(createElement(c, p))
test('Cross-page review requires the final QA decision, browser checks and captures', () => {
  const frame = (op) => ({ op, path: '/', rows: [], store: [], png: 'iVBORw0KGgo=' })
  const trial = (passed, steps) => ({
    passed,
    sha256: 'a'.repeat(64),
    build: { build_ms: 12 },
    frames: steps.map(frame),
    checks: steps.map(() => ({ passed })),
    verdict: { pass: passed, finding: 'Review' },
  })
  const end = trial(true, ['inspect', 'open', 'home'])
  const v = {
    examples: [],
    report: {
      probe: { titles: [], steps: ['open'] },
      follow: { steps: ['home'] },
      install: { packages: 9 },
      branches: [
        { name: 'A', attempts: [trial(false, ['inspect', 'open'])] },
        { name: 'B', attempts: [end] },
      ],
    },
  }
  assert.equal(validPages(v), true)
  assert.match(markup(PageEvidence, { v }), /Observed/)
  end.verdict.pass = false
  assert.equal(validPages(v), false)
  end.verdict.pass = true
  end.checks[1].passed = false
  assert.equal(validPages(v), false)
  end.checks[1].passed = true
  end.frames[1].png = ''
  assert.equal(validPages(v), false)
})
const header = 'Order ID,City,Customer,Status,Items,Total\r\n'
test('CSV evidence preserves quoted commas, multiline Unicode and cents without a fixed column position', () => {
  const data = readCSV(
    header + '17,"Seattle, WA","陈 ""C""\nCo",pending,2,0.10\r\n29,Paris,Joe,pending,3,0.20\r\n',
  )
  assert.equal(data.cents, 30)
  assert.deepEqual(data.ids, ['17', '29'])
  assert.equal(data.rows[0].fields[2], '陈 "C"\nCo')
  assert.equal(readCSV(header).n, 0)
})
test('Invalid samples never become zero-dollar successes', () => {
  for (const x of [
    undefined,
    '',
    'a,b\n',
    header + '1,Seattle',
    header + '1,a,b,c,d,NaN',
    header + '1,",b,c,d,5.00',
    header + '1,a,b,c,d,4.50\n1,b,b,c,d,4.30',
    header + '1,a,b,c,d,1.234',
    header + '1,a,b,c,d,1.00\r',
  ])
    assert.equal(readCSV(x), undefined)
})
const base = 'Order ID,Customer,City,Status,Total,Items\r\n'
const download = base + '27,Demo,King,shipped,0.07,1\r\n'
const version = () => {
  const checks = Object.entries({
    filter: '27',
    pagination: '27',
    format: '27',
    empty: 'Header only',
    access: 'Denied',
    list: '27',
  }).map(([input, expected]) => ({ input, expected, after: expected, passed: true }))
  const samples = { shipped: download, second: download, empty: base, pending: download }
  const result = { checks, samples, sha256: 'a'.repeat(64), passed: true }
  return {
    number: 2,
    stage: 'tested',
    examples: [],
    scope: 'matching',
    blueprint: 'orders',
    approved_by: 'owner',
    run_id: 'wr_one',
    guidance: { answer: 'matching', consistent: true },
    report: {
      mode: 'local-fork',
      proof: { isolated: true },
      branches: ['A', 'B'].map((name) => ({ name, attempts: [structuredClone(result)] })),
    },
  }
}
test('Only the exact selection can be exported', () => {
  const v = version()
  assert.equal(reviewEvidence(v).winners.length, 2)
  v.stage = 'selected'
  assert.equal(reviewEvidence(v).chosen, undefined)
  v.selection = { branch: 'B', sha256: 'b'.repeat(64) }
  assert.equal(reviewEvidence(v).chosen, undefined)
  v.selection.sha256 = 'a'.repeat(64)
  assert.equal(reviewEvidence(v).chosen.name, 'B')
})
test('Missing observations, absent attempts and damaged files are distinct from a recorded failure', () => {
  const v = version(),
    b = v.report.branches[1],
    a = b.attempts[0]
  a.checks[0].passed = false
  assert.equal(inspectCheck('filter', a, false).state, 'Failed')
  assert.equal(reviewEvidence(v).winners.length, 1)
  a.checks.shift()
  assert.equal(inspectCheck('filter', a, false).state, 'Not run')
  assert.equal(reviewEvidence(v).winners.length, 0)
  a.samples.second = 'bad'
  assert.equal(inspectCheck('pagination', a, false).state, 'Unreadable')
  delete b.attempts
  assert.equal(reviewEvidence(v).complete, false)
})
test('The extra byte check catches different line endings with identical displayed IDs', () => {
  const v = version(),
    a = v.report.branches[0].attempts[0]
  a.samples.second = download.replaceAll('\r\n', '\n')
  assert.equal(inspectCheck('consistency', a, false).state, 'Failed')
  assert.deepEqual(
    reviewEvidence(v).winners.map((b) => b.name),
    ['B'],
  )
})
test('A reviewed live result needs both the independent QA decision and the exact browser files', () => {
  const v = version()
  v.blueprint = 'orders_live'
  delete v.guidance
  v.report.probe = 'all-2'
  for (const b of v.report.branches) {
    const a = b.attempts[0]
    a.columns = ['id', 'customer', 'city', 'status', 'total', 'items']
    a.samples.challenge = download
    for (const [input, expected] of [
      ['challenge', '27'],
      ['columns', 'Order ID, Customer, City, Status, Total, Items'],
    ])
      a.checks.push({ input, expected, after: expected, passed: true })
  }
  assert.equal(reviewEvidence(v).complete, false)
  v.report.reviews = ['A1', 'B1'].map((step) => ({
    step,
    verdict: { decision: 'pass', missing_ids: [], shortfall_cents: 0 },
  }))
  assert.deepEqual(
    reviewEvidence(v).winners.map((b) => b.name),
    ['B'],
  )
  delete v.report.branches[0].attempts[0].samples.challenge
  assert.equal(reviewEvidence(v).complete, false)
})
const grant = { id: 'linux', generation: 4 }
function item(id, stage) {
  const v = {
    number: 2,
    pool_id: 'linux',
    pool_generation: 4,
    stage,
    guidance: { answer: stage === 'review' ? null : 'matching', question: 'Include other pages?' },
  }
  return {
    id,
    title: 'Order export',
    version: 2,
    versions: [{ number: 1, stage: 'review' }, v],
    task: { id, state: stage, project: 'Shop', run_ids: [], lane: 'review' },
  }
}
test('Each work item contributes one current decision across views, with no dispatch implied', () => {
  const all = ['review', 'tested', 'held', 'blocked', 'approved', 'running'].map((stage, i) =>
    item('ws_' + i, stage),
  )
  assert.deepEqual(
    all.map((r) => decisionFor(r, [grant])),
    ['Answer a question', 'Review result', 'Blocked', 'Blocked', undefined, undefined],
  )
  assert.equal(reviewLinks(all, [grant]).length, 4)
  assert.equal(decisionFor(all[4], []), 'Blocked')
  for (const view of ['fleet', 'approvals', 'runs']) {
    const html = markup(WorkIndex, { index: { items: all }, grants: [grant], view })
    assert.match(html, /wi-count">4/)
    for (const id of ['ws_0', 'ws_1', 'ws_2', 'ws_3'])
      assert.equal(html.split('href="#/tasks/' + id).length, 2)
    if (view !== 'runs') assert.match(html, /ws_0\?v=2/)
  }
})
test('Scope and checks are diffed in both directions, plan phase survives pending and verification', () => {
  const v = version(),
    before = { ...v, number: 1, scope: 'page', guidance: { answer: 'page', consistent: false } }
  const addition = markup(PlanChanges, { v, previous: before })
  assert.match(addition, /Changed/)
  assert.match(addition, /Added/)
  assert.match(markup(PlanChanges, { v: before, previous: v }), /Removed/)
  assert.match(markup(TaskProgress, { v }), /Verify<small>Compare/)
  assert.match(
    markup(TaskProgress, {
      v: { ...before, stage: 'review', report: null, guidance: { answer: null } },
    }),
    /Plan<small>Question/,
  )
})

test('File equality compares the two downloads from just the selected branch', () => {
  const v = version()
  const same = markup(FileProof, {
    branches: reviewEvidence(v).branches,
    sample: 'second',
    drill: { branch: 'B', key: 'consistency' },
  })
  assert.match(same, /Identical bytes/)
  assert.equal((same.match(/download="branch-B-/g) ?? []).length, 2)
  assert.doesNotMatch(same, /Unexpected|branch-A-|data-relevant/)
  const a = v.report.branches[0].attempts[0]
  a.samples.second = download.replaceAll('\r\n', '\n')
  const view = () =>
    markup(FileProof, {
      branches: reviewEvidence(v).branches,
      sample: 'second',
      drill: { branch: 'A', key: 'consistency' },
    })
  assert.match(view(), /Different bytes/)
  assert.doesNotMatch(view(), /Unexpected/)
  delete a.samples.shipped
  assert.match(view(), /No file recorded/)
  assert.equal(reviewEvidence(v).winners.length, 0)
  v.report.branches[0].attempts = []
  assert.match(view(), /No attempt recorded/)
})

test('Home impact follows one actual page and reverses with the reviewed scope', () => {
  const v = version()
  const a = v.report.branches[0].attempts[0]
  a.samples.shipped = a.samples.second = base
  a.checks.slice(0, 2).forEach((c) => Object.assign(c, { passed: false, after: '' }))
  a.passed = false
  assert.match(
    orderImpact(v),
    /B · 1 order, \$0.07 on either page.*A · page 1 missing #27 · \$0.07 short/,
  )
  v.scope = v.guidance.answer = 'page'
  v.guidance.consistent = false
  const b = v.report.branches[1].attempts[0]
  a.passed = true
  a.samples.shipped = a.samples.second = download
  a.checks.slice(0, 2).forEach((c) => Object.assign(c, { passed: true, after: '27' }))
  b.samples.shipped = download + '99,Demo,King,shipped,15.32,1\r\n'
  b.checks[0].after = '27, 99'
  b.checks[0].passed = b.passed = false
  assert.match(orderImpact(v), /A · 1 order, \$0.07 on page 1.*B · page 1 extra #99 · \$15.32 over/)
  delete b.samples.shipped
  assert.doesNotMatch(orderImpact(v), /\$|missing #/)
})

test('The plan shows the two supplied CLI roles without relying on a provider brand', () => {
  const pair = Object.fromEntries(
    ['qa', 'coding'].map((role) => [
      role,
      {
        model: 'fixture-' + role,
        id: 'test-' + role,
        fingerprint: 'd'.repeat(64),
        protocol: 'relay-cli/1',
        executable: '/ignored/path',
      },
    ]),
  )
  const html = markup(AgentBinding, { pair, pinned: true })
  assert.match(html, /Offline CLI fixture/)
  assert.match(html, /test-qa/)
  assert.match(html, /test-coding/)
  assert.doesNotMatch(html, /Mistral|Vibe|ignored/)
  for (const role of ['coding', 'qa']) {
    const mixed = { ...pair, [role]: { ...pair[role], model: 'reviewed-1' } }
    const notice = markup(AgentBinding, { pair: mixed, pinned: true })
    assert.match(notice, /Mixed · One test fixture/)
    assert.doesNotMatch(notice, /Offline CLI fixture|No model calls/)
  }
})

test('A changed blank answer reverses only the blank expectation', () => {
  const a = { rule: 'minlength', limit: 8, required: false }
  const before = boundaries(a),
    after = boundaries({ ...a, required: true })
  assert.deepEqual(
    before.map((x) => x.expected),
    [1, 0, 1, 1],
  )
  assert.deepEqual(
    after.map((x) => x.expected),
    [0, 0, 1, 1],
  )
  assert.deepEqual(before.slice(1), after.slice(1))
  assert.deepEqual(
    boundaries({ rule: 'max', limit: 12, required: true }).map((x) => x.input),
    ['', '11', '12', '13'],
  )
})
test('Clipping is distinct from rejection and absent evidence', () => {
  const r = { actual: false },
    row = { input: 'abcd', valid: true, value: 'abc' }
  assert.equal(outcome(r, row), 'Clipped')
  assert.equal(outcome(r, { ...row, valid: false }), 'Block')
  assert.equal(outcome(r), 'Missing')
  assert.equal(outcome({ actual: true }, { ...row, value: 'abcd' }), 'Accept')
})
test('History must retain the failed baseline and QA records before approval', () => {
  const attempt = (pass, n) => ({
    passed: pass,
    rows: Array.from({ length: n }, () => ({
      action: 'type',
      input: 'c',
      value: 'c',
      submitted: 'c',
      valid: true,
      shot: 'iVBORw0KGgo',
      hash: 'a'.repeat(64),
    })),
    checks: Array.from({ length: n }, () => ({
      input: 'c',
      action: 'type',
      expected: pass,
      actual: true,
      passed: pass,
    })),
  })
  const p = {
    plan: { raw: '{}' },
    sessions: [1, 2].map(() => ({ qa: { raw: '{}' } })),
    branches: [
      { name: 'A', attempts: [attempt(false, 5)] },
      { name: 'B', attempts: [attempt(true, 6)] },
    ],
  }
  assert.equal(hasJourneyEvidence(p), true)
  assert.equal(hasJourneyEvidence({ ...p, sessions: [] }), false)
  p.branches[0].attempts[0].rows[0].shot = ''
  assert.equal(hasJourneyEvidence(p), false)
})
