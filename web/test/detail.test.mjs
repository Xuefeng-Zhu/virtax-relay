import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { pointTrail, OperationInspection, Receipt } = await vite.ssrLoadModule('/src/JobDetail.tsx')
const { Graph, graphLayout } = await vite.ssrLoadModule('/src/Graph.tsx')
const draw = (component, props) => renderToStaticMarkup(createElement(component, props))

const at = '2026-12-29T10:16:59Z'
const state = {
  sha256: 'original',
  progress: 1,
  marker: 'memory-1',
  passed: 3,
  total: 8,
  tests: [],
}
const branch = {
  id: 'branch',
  name: 'candidate-b',
  generation: 2,
  state: { ...state, sha256: 'retested' },
}
const params = { branch_id: branch.id, generation: 1 }
const point = {
  id: 'cp',
  ...params,
  state,
  point_id: 'sim_pt',
  simulated: true,
  shared_ready: true,
  created_at: at,
}
const resource = { id: point.point_id, kind: 'point', operation_id: 'op_capture' }
const capture = {
  id: resource.operation_id,
  kind: 'checkpoint',
  params,
  created_at: at,
  status: 'succeeded',
  result: {
    checkpoint_id: point.id,
    point_id: point.point_id,
    simulated: true,
    shared_ready: true,
    evidence: 'verified before capture',
  },
}
const restore = {
  id: 'op_restore',
  kind: 'worker_loss',
  created_at: at,
  status: 'succeeded',
  params,
  result: {
    checkpoint_id: point.id,
    point_id: point.point_id,
    state,
    branch_id: branch.id,
    generation: 2,
    replay_gap: 1,
  },
}
const run = {
  provider: 'emulator',
  resources: [resource],
  branches: [branch],
  checkpoints: [point],
  operations: [
    { id: 'start', kind: 'start', status: 'succeeded', result: params, params: {} },
    capture,
    { id: 'lost', kind: 'mutate', status: 'succeeded', params },
    restore,
  ],
}

test('recovery navigates to the actual source Point rather than the discarded edit', () => {
  const { nodes } = graphLayout(run)
  assert.deepEqual(nodes.at(-1).from, { track: 0, column: 1 })
  const html = draw(Graph, { run, active: branch })
  assert.match(html, /aria-label="CP 01 on candidate-b"/)
  assert.match(html, /Simulated recovery from CP 01 on candidate-b/)
  assert.match(html, /aria-haspopup="dialog"/)
  const inspection = draw(OperationInspection, { run, op: capture })
  assert.match(inspection, /Requested · Gen 1/)
  assert.match(inspection, /Ready · simulated/)
  assert.match(inspection, /Restored · candidate-b · Gen 2/)
  assert.match(inspection, /original/)
  assert.doesNotMatch(inspection, /retested/)
  assert.match(inspection, /Previous operation/)
  assert.match(inspection, /Next operation/)
})

test('pending or conflicting ownership never counts as a ready Point', () => {
  const pending = {
    ...capture,
    status: 'pending',
    allocation: { point_id: point.point_id },
    result: null,
  }
  const html = draw(OperationInspection, { run: { ...run, operations: [pending] }, op: pending })
  assert.match(html, /Requested · Gen 1/)
  assert.doesNotMatch(html, /Ready · simulated|Restored ·/)
  for (const change of [
    { resources: [{ ...resource, operation_id: 'op_other' }] },
    { provider: 'virtax' },
    { checkpoints: [{ ...point, shared_ready: false }] },
    { checkpoints: [{ ...point, generation: 2 }] },
    { checkpoints: [] },
  ])
    assert.notEqual(pointTrail({ ...run, ...change }, capture).state, 'Ready · simulated')
})

test('history retains old observations after removal and rejects unmatched restoration evidence', () => {
  const archived = pointTrail({ ...run, resources: [{ ...resource, destroyed: true }] }, restore)
  assert.equal(archived.resource, 'Removed')
  assert.deepEqual(archived.uses, [restore])
  for (const operations of [
    [restore, capture],
    [capture, { ...restore, params: { ...params, branch_id: 'another' } }],
  ]) {
    assert.deepEqual(pointTrail({ ...run, operations }, capture).uses, [])
  }
  for (const result of [
    { point_id: 'unrelated' },
    { state: { ...state, marker: 'different' } },
    { state: { ...state, sha256: 'different' } },
    { state: { ...state, progress: 2 } },
  ]) {
    const operations = [capture, { ...restore, result: { ...restore.result, ...result } }]
    assert.deepEqual(pointTrail({ ...run, operations }, capture).uses, [])
  }
})

test('receipt links display the original binding on both paths, including post-cleanup lookup', () => {
  const params = {
    generation: 1,
    approval_id: 'approved',
    policy_version: 3,
    base_revision: 'base',
    artifact_sha256: 'submitted',
  }
  const original = { kind: 'publish', status: 'review', id: 'op_original', params }
  const lookup = {
    kind: 'reconcile_ci',
    status: 'succeeded',
    id: 'op_lookup',
    params: { publication_id: original.id },
    result: { receipt_id: 'receipt_1', lookup: true, revision: 'accepted' },
  }
  for (const effect_key of ['ci/publish', 'po/exception']) {
    const item = { id: 'receipt_1', created_at: at, effect_key, operation_id: original.id }
    const html = draw(Receipt, { run: { operations: [original, lookup] }, item })
    assert.match(html, /<details id="receipt"><summary>Receipt details<\/summary>/)
    assert.match(html, /Request op_original/)
    assert.match(html, /Approval approved/)
    assert.match(html, /SHA-256 submitted/)
    assert.match(html, /Commit accepted/)
    assert.match(html, /Receipt recovered by lookup/)
    const wrong = { ...lookup, params: { publication_id: 'other' } }
    assert.doesNotMatch(
      draw(Receipt, { run: { operations: [original, wrong] }, item }),
      /Commit accepted|recovered by lookup/,
    )
  }
})
