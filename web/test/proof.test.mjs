import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { ProofLab } = await vite.ssrLoadModule('/src/ProofLab.tsx')
const { ciPublication } = await vite.ssrLoadModule('/src/model.ts')
const active = {
  id: 'main',
  name: 'main',
  generation: 1,
  phase: 'running',
  state: { sha256: 'a'.repeat(64) },
}
const params = {
  branch_id: 'main',
  generation: 1,
  artifact_sha256: active.state.sha256,
  base_revision: 'f'.repeat(64),
  policy_version: 1,
}
const approval = { kind: 'approve', id: 'op_1', status: 'succeeded', params }
const publication = { kind: 'publish', id: 'op_2', status: 'review', params, attempts: 2 }
const sent = { operation_id: publication.id, effect_key: 'ci/publish', status: 'sent' }
const receipt = { id: 'ci_123', operation_id: publication.id, effect_key: 'ci/publish' }
const lookup = {
  kind: 'reconcile_ci',
  id: 'op_3',
  params: { publication_id: publication.id, branch_id: 'main', generation: 1 },
  status: 'succeeded',
  result: { lookup: true, receipt_id: receipt.id, revision: 'committed', effect_id: 'test-effect' },
}
const run = {
  selected: { branch_id: 'main', generation: 1, sha256: active.state.sha256 },
  policy: { version: 1, allowed: true },
  branches: [active],
  budget: { spent: 0, held: 0, limit: 2 },
  resources: [],
  receipts: [],
  reservations: [],
  ci: { base_revision: params.base_revision },
  operations: [approval],
}
const draw = (patch = {}, role = 'operator') =>
  renderToStaticMarkup(createElement(ProofLab, { run: { ...run, ...patch }, active, role }))
test('only current exact revision approvals expose the local test publish action', () => {
  assert.match(draw(), /Publish to test CI/)
  for (const patch of [
    { policy: { version: 2, allowed: true } },
    { policy: { version: 1, allowed: false } },
    { branches: [{ ...active, generation: 2 }] },
    { budget: { limit: 2, spent: 1, held: 1 } },
    { ci: { base_revision: 'b'.repeat(64) } },
  ]) {
    assert.doesNotMatch(draw(patch), /Publish to test CI/)
  }
  assert.doesNotMatch(draw({}, 'agent'), /Approve exact revision|Publish to test CI|Test recovery/)
})
test('approval requires a reachable base and explicit reapproval after target drift', () => {
  const offline = draw({ ci: { base_revision: null } })
  assert.match(offline, /CI target unavailable/)
  assert.doesNotMatch(offline, /Approve exact revision|Publish to test CI/)
  const ci = { base_revision: 'b'.repeat(64) }
  const changed = draw({ ci })
  assert.match(changed, /CI base changed since approval/)
  assert.match(changed, /Approve new revision/)
  assert.ok(changed.includes(ci.base_revision))
  assert.doesNotMatch(changed, /Publish to test CI/)
  assert.doesNotMatch(draw({ ci }, 'read'), /Approve new revision/)
  const fresh = { ...approval, id: 'op_4', params: { ...params, ...ci } }
  const approved = draw({ ci, operations: [approval, fresh] })
  assert.match(approved, /Publish to test CI/)
  assert.doesNotMatch(approved, /CI base changed/)
})

test('only an operator can check the first sent publication after rewind and revocation', () => {
  const drift = {
    ci: { base_revision: null },
    selected: null,
    branches: [{ ...active, generation: 2 }],
    policy: { version: 5, allowed: false },
    budget: { spent: 1, held: 1, limit: 2 },
    reservations: [sent],
    operations: [
      approval,
      { ...publication, id: 'unrelated' },
      publication,
      { ...publication, id: 'duplicate' },
    ],
  }
  const html = draw(drift)
  assert.match(html, /Unknown outcome · Budget held/)
  assert.match(html, /Look up receipt/)
  assert.doesNotMatch(html, /Publish to test CI|Approve exact revision|Accepted once/)
  const state = ciPublication({ ...run, ...drift })
  assert.equal(state.review, publication)
  assert.deepEqual(state.reconcile, { kind: 'reconcile_ci', ...lookup.params })
  for (const role of ['agent', 'read']) assert.doesNotMatch(draw(drift, role), /Look up receipt/)
})

test('an unrelated or unsent reservation never offers a lookup or blind retry', () => {
  for (const reservations of [
    [],
    [{ ...sent, status: 'released' }],
    [{ ...sent, status: 'held' }],
    [{ ...sent, effect_key: 'other' }],
    [{ ...sent, operation_id: 'other' }],
  ]) {
    const html = draw({ operations: [approval, publication], reservations })
    assert.match(html, /Unknown outcome/)
    assert.doesNotMatch(html, /Look up receipt|Publish to test CI|Accepted once|Budget held/)
  }
})

test('the ledger receipt resolves a historical review and displays the original binding', () => {
  const patch = {
    branches: [{ ...active, generation: 2 }],
    policy: { version: 3, allowed: false },
    ci: { base_revision: null },
    operations: [approval, publication, lookup],
    receipts: [receipt],
    reservations: [{ ...sent, status: 'spent' }],
  }
  const html = draw(patch, 'read')
  assert.match(html, /Accepted once/)
  assert.match(html, /Receipt recovered by lookup/)
  assert.match(html, /main · Gen 1 · Policy v1/)
  assert.match(html, /Committed committed/)
  assert.match(html, /Effect test-effect/)
  assert.ok(html.includes(params.base_revision) && html.includes(params.artifact_sha256))
  assert.doesNotMatch(html, /attempt|Look up receipt|Unknown outcome|Publish to test CI/)
  assert.equal(ciPublication({ ...run, ...patch }).original, publication)
  assert.equal(ciPublication({ ...run, ...patch }).proof, lookup)
  const unrelated = { ...lookup, params: { ...lookup.params, publication_id: 'wrong' } }
  assert.doesNotMatch(
    draw({ ...patch, operations: [publication, unrelated] }),
    /recovered by lookup/,
  )
})

test('a publication can recover directly, but operation results alone do not prove a receipt', () => {
  const operations = [{ ...publication, status: 'succeeded', result: lookup.result }]
  assert.match(draw({ operations, receipts: [receipt] }), /Receipt recovered by lookup/)
  for (const receipts of [[], [{ ...receipt, effect_key: 'report' }]]) {
    assert.doesNotMatch(draw({ operations, receipts }), /Accepted once|Publish to test CI/)
  }
})
test('blocked recovery and empty legacy setup remain distinct', () => {
  assert.equal(draw({ ci: null }), '')
  const html = draw({
    operations: [
      { kind: 'worker_loss', id: 'op_2', params, status: 'review', error: 'No usable Point' },
    ],
  })
  assert.match(html, /Blocked · manual review/)
  assert.doesNotMatch(html, /Recovered CP/)
})
