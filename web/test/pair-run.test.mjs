import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { PairRun, pairEvidence } = await vite.ssrLoadModule('/src/PairRun.tsx')
const { validate, allowed, reconciled } = await vite.ssrLoadModule('/src/links.ts')
const read = (name) =>
  JSON.parse(readFileSync(new URL('../../results/byoc-pair/' + name + '.json', import.meta.url)))
const [stop] = read('interruption')
const report = read('report')
const draw = (state, props = {}) =>
  renderToStaticMarkup(
    createElement(PairRun, { state, recorded: false, busy: false, onRelease() {}, ...props }),
  )

// Model a read at each event boundary, keeping observations only after the
// corresponding event. The three saved snapshots below are also tested intact.
function at(index) {
  const s = structuredClone(report)
  s.events = s.events.slice(0, index + 1)
  s.stage = s.events.at(-1).kind
  const seen = (kind) => s.events.some((e) => e.kind === kind)
  if (!seen('released')) delete s.inventory
  if (seen('dead') && !seen('rejoined')) s.nodes[0].health = 'dead'
  if (!seen('complete')) s.final = null
  if (!seen('verified')) {
    s.generation = 1
    s.restored = null
    s.worker = seen('running') && !seen('fenced') ? 'worker-1' : null
  }
  if (!seen('fenced')) s.chosen = null
  if (!seen('queued')) s.run_id = null
  const samples = [...s.points, s.source]
  const attempts = s.events.filter((e) => e.kind === 'running').length
  s.points = s.points.slice(0, Math.floor(attempts / 2))
  if (!attempts) s.source = null
  else {
    const { ready, id, ...fields } = samples[Math.floor((attempts - 1) / 2)]
    s.source = { ...fields, machine_id: s.source.machine_id }
  }
  return s
}
const rejoined = () => at(report.events.findIndex((e) => e.kind === 'rejoined'))

test('the recorded source, replay and release remain read only', () => {
  for (const state of [read('armed'), read('complete'), report]) {
    assert.equal(validate('pair', state), state)
    const view = draw(state, { recorded: true })
    assert.match(view, /Recorded AWS · Read only/)
    assert.doesNotMatch(view, /Release resources/)
  }
  const view = draw(report, { recorded: true, stopRequestedAt: stop.at })
  for (const match of [
    'Point 2',
    'Memory',
    'Replay',
    '466 ms',
    '643 ms',
    '28.4 s',
    'Final inventory',
    '8/8',
  ])
    assert.ok(view.includes(match), match)
  assert.doesNotMatch(draw(read('armed')), /Restore verified|Including replay|From stop request/)
  assert.doesNotMatch(draw(read('complete')), /From stop request/)
})

test('all pair service phases render and only the matching stage admits a command', () => {
  const permits = { inventory: 'link', linked: 'run', rejoined: 'release' }
  for (const [i, e] of report.events.entries()) {
    const state = at(i)
    assert.equal(validate('pair', state), state)
    for (const action of ['link', 'run', 'release'])
      assert.equal(
        allowed('pair', state, action),
        permits[e.kind] === action,
        e.kind + ' ' + action,
      )
    assert.equal(draw(state).includes('Release resources'), e.kind === 'rejoined')
  }
  const pending = { command: 'release', run: report.run_id }
  assert.equal(reconciled('pair', rejoined(), pending), false)
  assert.equal(reconciled('pair', report, pending), true)
  assert.equal(reconciled('pair', report, { ...pending, run: 'run_' + 'a'.repeat(32) }), false)
})

test('release is disabled during a pending request, absent for archives and absent on review', () => {
  const s = rejoined()
  assert.match(draw(s, { busy: true }), /<button[^>]*disabled=""[^>]*>.*Release resources/)
  assert.doesNotMatch(draw(s, { recorded: true }), /Release resources/)
  assert.doesNotMatch(draw(s, { onRelease: undefined }), /Release resources/)
  s.error = 'TimeoutError'
  s.stage = 'blocked'
  s.events.push({ ...s.events.at(-1), kind: 'blocked', detail: 'Review required' })
  assert.equal(validate('pair', s), s)
  assert.equal(allowed('pair', s, 'release'), false)
  assert.match(draw(s), /Review required/)
  assert.doesNotMatch(draw(s), /Release resources/)
})

test('restore and replay witnesses must agree across the correct two machines', () => {
  const proof = pairEvidence(report)
  assert.ok(proof.recovery && proof.replay && proof.gap === 1)
  for (const mutate of [
    (s) => (s.restored.sha256 = 'a'.repeat(64)),
    (s) => (s.final.marker = 'e'.repeat(32)),
    (s) => (s.chosen = s.points[0].id),
    (s) => (s.points[1].ready = false),
    (s) => (s.final.machine_id = s.source.machine_id),
    (s) => (s.generation = 1),
    (s) => (s.source.machine_id = s.restored.machine_id),
    (s) => (s.final = null),
    (s) => (s.events = s.events.filter((e) => e.kind !== 'verified')),
    (s) => (s.final.passed = 7),
  ]) {
    const s = rejoined()
    mutate(s)
    assert.throws(() => validate('pair', s))
    assert.equal(allowed('pair', s, 'release'), false)
    assert.equal(pairEvidence(s).replay, false)
    assert.match(draw(s), /Review required/)
    assert.doesNotMatch(draw(s), /Release resources/)
  }
})

test('reject incomplete or contradictory private worker responses before rendering', () => {
  for (const mutate of [
    (s) => delete s.source.sha256,
    (s) => delete s.run_id,
    (s) => (s.run_id = ['run_' + '1'.repeat(32)]),
    (s) => (s.stage = 'other'),
    (s) => (s.worker = 'worker-1'),
    (s) => (s.nodes[1].id = 'worker-1'),
    (s) => (s.nodes[0].cpu = null),
    (s) => (s.nodes[0].health = 'dead'),
    (s) => (s.checks[0].ok = 'true'),
    (s) => (s.checks[0].detail = {}),
    (s) => (s.checks = []),
    (s) => (s.safe_to_drain = true),
    (s) => (s.pool_bytes = -1),
    (s) => (s.points[1].passed = 12),
    (s) => (s.points[0] = null),
    (s) => (s.points[1].id = s.points[0].id),
    (s) => (s.points[0].progress = 0),
    (s) => (s.events[0].at = '?'),
    (s) => (s.events[1].ms = -1),
    (s) => (s.events[0].detail = {}),
    (s) => (s.events = s.events.filter((e) => e.kind !== 'fenced')),
    (s) => delete s.restored,
    (s) => delete s.inventory,
    (s) => (s.inventory.points = 1),
  ]) {
    const s = structuredClone(report)
    mutate(s)
    assert.throws(() => validate('pair', s), String(mutate))
  }
  const denied = at(0)
  denied.checks[0].ok = false
  assert.equal(validate('pair', denied), denied)
  assert.equal(allowed('pair', denied, 'link'), false)
  assert.throws(() => validate('priority', report))
})

test('priority permits an empty initial event log and held preflight failures, rejects partial success', () => {
  const ready = {
    version: '0.1.25',
    stage: 'ready',
    run_id: null,
    events: [],
    error: null,
    worker: { id: 'worker-0', cpu: 4, memory_mib: 8192, pool_bytes: 2 ** 30 },
    metrics: null,
    progress_mib: 0,
    total_mib: 384,
    cut_mib: 96,
    continuity_verified: false,
    cleanup_verified: false,
  }
  assert.equal(validate('priority', ready), ready)
  assert.equal(allowed('priority', ready, 'run'), true)
  assert.throws(() => validate('pair', ready))
  const blocked = {
    ...ready,
    stage: 'blocked',
    worker: null,
    error: 'Preflight failed',
    events: [{ kind: 'blocked', detail: 'Check host', ms: 0 }],
  }
  assert.equal(validate('priority', blocked), blocked)
  assert.equal(allowed('priority', blocked, 'run'), false)
  const running = {
    ...ready,
    run_id: report.run_id,
    stage: 'running',
    progress_mib: 96,
    events: [{ kind: 'marker', detail: 'At barrier', ms: 200 }],
  }
  assert.equal(validate('priority', running), running)
  const done = {
    ...running,
    stage: 'complete',
    progress_mib: 384,
    continuity_verified: true,
    cleanup_verified: true,
    events: [...running.events, { kind: 'complete', detail: 'Complete', ms: 999 }],
    metrics: {
      low_sha256: 'b'.repeat(64),
      urgent_sha256: 'c'.repeat(64),
      urgent_result_ms: 400,
      urgent_placement_ms: 300,
      release_confirmed_ms: 100,
      resume_ms: 100,
      total_ms: 999,
      replayed_mib: 0,
    },
  }
  assert.equal(validate('priority', done), done)
  for (const delta of [
    { metrics: null },
    { cleanup_verified: false },
    { continuity_verified: false },
    { metrics: { ...done.metrics, total_ms: '999' } },
    { worker: null },
    { progress_mib: 96 },
  ])
    assert.throws(() => validate('priority', { ...done, ...delta }))
})
