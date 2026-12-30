import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { JobView, QueueForm } = await vite.ssrLoadModule('/src/Fleet.tsx')
const { invoicePlan } = await vite.ssrLoadModule('/src/Invoice.tsx')

const first = {
  document: {
    invoice_id: 'DEMO-INV-1042',
    po_id: 'DEMO-PO-308',
    version: 1,
    currency: 'USD',
    supplier: 'Example',
    lines: [
      { sku: 'CARTON-24', invoiced_qty: 12, ordered_qty: 10, invoice_cents: 1250, po_cents: 1250 },
      { sku: 'TAPE-6', invoiced_qty: 6, ordered_qty: 6, invoice_cents: 500, po_cents: 500 },
    ],
  },
  result: {
    decision: 'review',
    invoice_total: 18000,
    po_total: 15500,
    variance: 2500,
    exceptions: [{ sku: 'CARTON-24', reason: 'quantity', variance: 2500 }],
  },
  witness: {
    pid: 239,
    seq: 1,
    proof: 'proof-1',
    previous: 'commitment',
    context_sha256: 'context',
  },
  revision: 'a'.repeat(64),
  sha256: 'b'.repeat(64),
}
const next = {
  document: {
    ...first.document,
    version: 2,
    lines: [
      { ...first.document.lines[0], ordered_qty: 12 },
      { ...first.document.lines[1], po_cents: 400 },
    ],
  },
  result: {
    decision: 'review',
    invoice_total: 18000,
    po_total: 17400,
    variance: 600,
    exceptions: [{ sku: 'TAPE-6', reason: 'unit_price', variance: 600 }],
  },
  witness: { ...first.witness, seq: 3, proof: 'proof-3', previous: 'proof-2' },
  revision: 'c'.repeat(64),
  sha256: 'd'.repeat(64),
}
const binding = (state) => ({
  branch_id: 'main-id',
  generation: 1,
  artifact_sha256: state.sha256,
  base_revision: state.revision,
  policy_version: 2,
})
const approve = (state) => ({
  id: 'approve-' + state.document.version,
  kind: 'approve',
  status: 'succeeded',
  params: { ...binding(state), effect_key: 'po/exception' },
})
const at = '2026-12-30T10:00:00Z'
const start = { kind: 'start', status: 'succeeded', result: { state: first } }
const stale = [
  start,
  approve(first),
  { kind: 'wake', status: 'succeeded', result: { state: next } },
]
function job(state = first, run = {}, patch = {}) {
  return {
    job: {
      manifest: { task: 'invoice', title: 'Sample match' },
      created_at: at,
      deadline_at: at,
      id: 'run_123',
      status: 'review',
      stage: 'Review exception',
      actions: ['approve', 'publish', 'pause', 'cancel', 'revoke'],
      ...patch,
    },
    run: {
      task: 'invoice',
      branches: [{ id: 'main-id', name: 'main', generation: 1, state }],
      operations: [start],
      receipts: [],
      reservations: [],
      policy: { version: 2, allowed: true },
      budget: { spent: 0, held: 0, limit: 2 },
      invoice: { document: state.document, revision: state.revision, alive: true },
      ...run,
    },
    events: [{ kind: 'dispatch', detail: 'Check fixture', at }],
  }
}
const draw = (data) => renderToStaticMarkup(createElement(JobView, { data }))

test('invoice is operator-only at creation and opens inside Fleet with its own evidence', () => {
  const form = (role) => renderToStaticMarkup(createElement(QueueForm, { role }))
  assert.match(form('operator'), /Invoice reconciliation/)
  assert.doesNotMatch(form('agent'), /Invoice reconciliation/)
  const html = draw(job())
  assert.match(html, /Local simulation · no payments/)
  assert.match(html, /12 invoiced, 10 authorized/)
  assert.match(html, /\+\$25\.00/)
  assert.match(html, /Approve R1/)
  assert.match(html, /Check fixture/)
  assert.doesNotMatch(html, /Execution graph|Candidate|Record exception|test CI/)
  assert.deepEqual(invoicePlan(job()).approve, { action: 'approve', ...binding(first) })
  assert.match(draw(job(first, { operations: [start, approve(first)] })), /Record exception/)
})

test('only the paused R1 worker can request the independent fixed change', () => {
  const paused = { status: 'paused', actions: ['resume', 'advance', 'cancel'] }
  const operations = [start, approve(first)]
  const ready = job(first, { operations }, paused)
  assert.deepEqual(invoicePlan(ready).advance, { action: 'advance', base_revision: first.revision })
  assert.match(draw(ready), /Change PO to R2/)
  const moved = draw(
    job(
      first,
      { operations, invoice: { revision: next.revision, document: next.document, alive: true } },
      paused,
    ),
  )
  assert.match(moved, /Current PO · R2/)
  assert.match(moved, /R1 approval is stale/)
  assert.match(moved, /10 → 12/)
  assert.match(moved, /\$5\.00 → \$4\.00/)
  assert.match(moved, /Resume/)
  assert.doesNotMatch(moved, /Change PO to R2|Record exception|Approve R2|\+\$6\.00/)
})

test('resume keeps the process evidence and demands a fresh approval for the recomputed result', () => {
  const data = job(next, { operations: stale })
  const html = draw(data)
  assert.match(html, /Variance changed from \+\$25\.00 on R1 to \+\$6\.00 on R2/)
  assert.match(html, /Sequence 1 → 3/)
  assert.match(html, /PID 239/)
  assert.match(html, /Approve R2/)
  assert.doesNotMatch(html, /Record exception/)
  assert.deepEqual(invoicePlan(data).approve, { action: 'approve', ...binding(next) })
  const fresh = job(next, { operations: [...stale, approve(next)] })
  assert.deepEqual(invoicePlan(fresh).publish, {
    action: 'publish',
    ...binding(next),
    approval_id: 'approve-2',
  })
  const ready = draw(fresh)
  assert.match(ready, /Record exception/)
  assert.match(ready, /value="lost_ack" selected/)
  assert.doesNotMatch(ready, /R1 approval is stale/)
})

test('guard against missing or stale evidence, exhausted budget, status and permission drift', () => {
  const approved = approve(next)
  for (const patch of [
    { generation: 2 },
    { artifact_sha256: 'wrong' },
    { policy_version: 1 },
    { branch_id: 'other' },
  ]) {
    const operations = [...stale, { ...approved, params: { ...approved.params, ...patch } }]
    assert.equal(invoicePlan(job(next, { operations })).publish, null)
  }
  for (const patch of [
    { invoice: { revision: null, document: null, alive: true } },
    { invoice: { revision: next.revision, document: next.document, alive: false } },
    { budget: { limit: 2, spent: 1, held: 1 } },
    { policy: { allowed: false, version: 3 } },
    { branches: [] },
  ])
    assert.doesNotMatch(
      draw(job(next, { operations: [...stale, approved], ...patch })),
      /Record exception|Approve R2/,
    )
  assert.doesNotMatch(
    draw(job(next, {}, { actions: [] })),
    /Approve R2|Cancel job|Revoke reporting/,
  )
})

test('an ambiguous external result remains lookup-only, including after cancellation', () => {
  const pending = {
    operations: [...stale, approve(next), { id: 'pub', kind: 'publish', status: 'review' }],
    reservations: [{ operation_id: 'pub', status: 'sent', effect_key: 'po/exception' }],
    policy: { allowed: false, version: 3 },
    budget: { spent: 0, held: 1, limit: 2 },
    invoice: { revision: null, document: null, alive: false },
  }
  const history = { actions: ['reconcile'], status: 'cancelled' }
  const unknown = draw(job(next, pending, history))
  assert.match(unknown, /Look up receipt/)
  assert.match(unknown, /0 spent · 1 held/)
  assert.doesNotMatch(unknown, /Exception recorded once|Record exception/)
  const lookup = {
    kind: 'reconcile_ci',
    params: { publication_id: 'pub' },
    status: 'succeeded',
    result: { lookup: true, receipt_id: 'po_123' },
  }
  const accepted = draw(
    job(
      next,
      {
        ...pending,
        operations: [...pending.operations, lookup],
        receipts: [{ id: 'po_123', effect_key: 'po/exception', operation_id: 'pub' }],
        budget: { spent: 1, held: 0, limit: 2 },
      },
      history,
    ),
  )
  assert.match(accepted, /Exception recorded once/)
  assert.match(accepted, /Receipt recovered by lookup/)
  assert.match(accepted, /1 spent · 0 held/)
  assert.doesNotMatch(accepted, /Look up receipt|Record exception/)
})

const { nextStep } = await vite.ssrLoadModule('/src/Overview.tsx')
test('inbox binds the R2 decision to the newly calculated exception, even if R1 was approved', () => {
  const classify = (data) => nextStep(data.job, data)
  const review = classify(job(next, { operations: stale }))
  assert.equal(review.title, 'Reapprove R2')
  assert.match(review.binding, /Gen 1 · Policy v2 · Base c{10} · Result d{10}/)
  assert.match(review.context, /\+\$6\.00 variance/)
  assert.equal(classify(job(next, { operations: [...stale, approve(next)] })).kind, 'approved')
  assert.equal(
    classify(
      job(first, { invoice: { alive: true, document: next.document, revision: next.revision } }),
    ).kind,
    'blocked',
  )
  assert.equal(classify(job(next, { invoice: { alive: false } })).kind, 'blocked')
})
