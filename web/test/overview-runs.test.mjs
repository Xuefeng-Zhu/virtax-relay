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
const { InboxView, Overview } = await vite.ssrLoadModule('/src/Overview.tsx')
const { sampleView } = await vite.ssrLoadModule('/src/nativeGrant.ts')
const { route } = await vite.ssrLoadModule('/src/Fleet.tsx')
const { reviewLinks, WorkIndex, stageInfo } = await vite.ssrLoadModule('/src/WorkIndex.tsx')
const { WorkspaceSettings, Compute } = await vite.ssrLoadModule('/src/Cloud.tsx')

const pool = { id: 'cluster', name: 'Atlas cluster', generation: 1, status: 'ready' }
const queue = {
  tenant: 'atlas',
  role: 'viewer',
  workspace: { tenant: 'atlas', role: 'viewer', simulated: true, pools: [pool] },
  capacity: { used: 0, slots: 2, active: 0, queue_limit: 8, queued: 0 },
  jobs: [],
}
const closed = {
  id: 'run_' + 'a'.repeat(32),
  manifest: { title: 'Repair parser', task: 'duration', artifact: 'duration.py', model: 'fixture' },
  created_at: '2026-12-28T14:00:00Z',
  status: 'completed',
  stage: 'Complete',
  receipt_id: 'ci_12345678',
}
const paused = {
  id: 'tr_' + 'b'.repeat(32),
  name: 'office-stock',
  version: 1,
  tenant: 'atlas',
  role: 'viewer',
  pool_id: 'cluster',
  pool_generation: 1,
  node_id: 'worker-1',
  created_at: '2026-12-28T14:10:00Z',
  deadline_at: '2026-12-28T14:25:00Z',
  status: 'paused',
  completed: 1,
  rows: [{}, {}],
}
const draw = (jobs, overrides = {}) =>
  renderToStaticMarkup(
    createElement(Overview, {
      mode: 'runs',
      observations: {},
      view: { key: 'all', query: '' },
      queue: { ...queue, jobs },
      templates: [paused],
      ...overrides,
    }),
  )

test('Home counts workstream decisions even with an empty job queue', () => {
  const view = { templates: [], mode: 'overview', hasWork: true }
  const one = draw([], { ...view, workPending: 1 })
  assert.match(one, /1 item needs review/)
  assert.doesNotMatch(one, /No pending decisions/)
  assert.match(draw([], { ...view, workPending: 2 }), /2 items need review/)
  assert.doesNotMatch(draw([], { ...view, workUnavailable: true }), /No pending decisions/)
})

test('The rail lists the current spec once and separates selections from pending reviews', () => {
  const entry = (id, stage, selection = null) => ({
    id,
    title: 'Parse fortnight durations',
    version: 2,
    versions: [
      { number: 2, stage, selection },
      { number: 1, stage: 'review' },
    ],
  })
  const links = reviewLinks([
    entry('ws_done', 'selected', { branch: 'B', sha256: 'a'.repeat(64) }),
    entry('ws_new', 'review'),
    entry('ws_run', 'running'),
    entry('ws_test', 'tested'),
    entry('ws_hold', 'held'),
    entry('ws_stop', 'blocked'),
    entry('ws_bad', 'selected'),
  ])
  assert.deepEqual(
    links.filter((l) => !l.done).map((l) => l.id),
    ['ws_new', 'ws_test', 'ws_hold', 'ws_stop'],
  )
  assert.deepEqual(
    links.filter((l) => l.done).map((l) => l.id),
    ['ws_done'],
  )
  assert.equal(new Set(links.map((l) => l.subtitle)).size, links.length)
  for (const link of links) assert.equal(link.href, '#/projects/workstreams/' + link.id)
})

test('Runs orders by creation and links a pinned inventory run to its own detail without an approval', () => {
  const html = draw([closed])
  assert.match(html, /<h1>Tasks<\/h1>/)
  assert.doesNotMatch(html, /Operations summary|href="#\/approvals"/)
  assert.match(html, /latest 50 inventory runs/)
  assert.match(html, /office-stock · v1.*Review checkpoint.*Repair parser/)
  assert(html.includes('href="#/templates/' + paused.id + '"'))
  assert.match(html, /Last on worker-1/)
  assert.match(draw([closed], { view: { key: 'paused', query: 'Atlas cluster' } }), /1 of 2 runs/)
  assert.doesNotMatch(draw([closed], { view: { key: 'receipts', query: '' } }), /office-stock/)
  const changed = { ...paused, pool_generation: 2 }
  assert.match(draw([], { templates: [changed] }), /Review new grant/)
  const failed = {
    ...paused,
    status: 'completed',
    artifact_hash: 'a'.repeat(64),
    report: { passed: false },
  }
  assert.match(draw([], { templates: [failed] }), /Checks failed/)
})

test('Overview prioritizes holds and offers full history without changing built-in capacity', () => {
  const jobs = [
    closed,
    ...Array.from({ length: 5 }, (_, i) => ({ ...closed, id: 'other_' + i, receipt_id: null })),
  ]
  const hold = { ...closed, id: 'held', unresolved: true, status: 'cancelled', receipt_id: null }
  const html = draw([...jobs, hold], { mode: 'overview' })
  assert.match(html, /<h1>Home<\/h1>/)
  assert.match(html, /href="#\/runs"/)
  assert.match(html, /0 \/ 2 in use/)
  assert.match(html, /1 active template run/)
  assert.match(html, /6 of 8 runs/)
  assert.match(html, /Outcome unknown.*office-stock/)
  assert.match(draw([...jobs, hold]), /8 of 8 runs/)
  assert.match(draw([], { mode: 'overview' }), /Inventory run paused/)
})

test('An unavailable or mismatched inventory response never leaks names, IDs or actions', () => {
  for (const override of [
    { templatesUnavailable: true },
    { templates: [{ ...paused, tenant: 'cedar' }] },
    { templates: [{ ...paused, role: 'owner' }] },
  ]) {
    const html = draw([closed], override)
    assert.match(html, /Inventory runs unavailable/)
    assert.match(html, /Repair parser/)
    assert.doesNotMatch(html, /office-stock|tr_bbbbbbbb|worker-1/)
  }
  const native = draw([], {
    queue: { ...queue, workspace: { ...queue.workspace, simulated: false } },
  })
  assert.doesNotMatch(native, /Inventory|office-stock|templates\//)
  assert.match(
    draw([], { queue: { ...queue, workspace: { ...queue.workspace, pools: [] } }, templates: [] }),
    /Check compute/,
  )
})

test('Approval history contains only confirmed receipts, independent of cleanup or a held request', () => {
  const jobs = [
    { ...closed, status: 'blocked', reason: 'Cleanup not confirmed' },
    { ...closed, id: 'ambiguous', status: 'cancelled', unresolved: true, receipt_id: null },
    {
      ...closed,
      id: 'invoice',
      manifest: { title: 'Check order', task: 'invoice', artifact: 'PO exception' },
      receipt_id: 'po_example',
    },
    { ...closed, id: 'cancelled', status: 'cancelled', receipt_id: null },
  ]
  const html = renderToStaticMarkup(
    createElement(InboxView, { queue: { ...queue, jobs }, observations: {} }),
  )
  assert.match(html, /Outcome unknown.*Cleanup not confirmed.*Approval history/)
  assert.match(html, /Published to test CI.*ci_12345678/)
  assert.match(html, /PO exception recorded.*po_example/)
  assert.equal(html.match(/View receipt/g).length, 2)
  assert.doesNotMatch(html, /Approve revision|Record exception|Publish to test CI/)
})

test('history URLs keep both the inbox and the original Fleet links valid', () => {
  assert.equal(route('#/runs').page, 'runs')
  assert.equal(route('#/compute/' + closed.id, true).id, closed.id)
  assert.equal(route('#/compute/' + closed.id).id, '')
  assert.equal(route('#/compute/' + closed.id + '/extra', true).id, '')
  for (const page of ['fleet', 'runs', 'approvals']) {
    assert.deepEqual(route('#/' + page + '/' + closed.id), { page, id: closed.id, receipt: false })
    assert.equal(route('#/' + page + '/' + closed.id + '/extra').id, '')
  }
  assert.equal(route('#/approvals/' + closed.id, true, true).id, '')
  assert.equal(route('#/runs/' + closed.id, true, true).id, closed.id)
  assert.equal(route('#/runs/' + paused.id, true).id, '')
})

test('a stale local read hides dispatch and readiness without changing an actual grant', () => {
  const p = {
    ...pool,
    active_jobs: 1,
    capacity: 1,
    used: 1,
    nodes: [
      {
        id: 'worker-1',
        name: 'Test node',
        cpu: 1,
        memory_mib: 512,
        capacity: 1,
        used: 1,
        active_run_id: closed.id,
      },
    ],
  }
  const job = {
    ...closed,
    status: 'running',
    placement: { pool_id: p.id, node_id: 'worker-1', status: 'ready', generation: 1 },
  }
  const sample = { ...queue, workspace: { ...queue.workspace, pools: [p] }, jobs: [job] }
  const failed = sampleView(sample, true)
  assert.equal(failed.workspace.pools[0].status, 'offline')
  assert.equal(failed.jobs[0].placement.status, 'offline')
  const compute = (s) =>
    renderToStaticMarkup(createElement(Compute, { ws: s.workspace, jobs: s.jobs }))
  assert.doesNotMatch(compute(failed), /Current dispatch|data-state="ready"/)
  assert.match(compute(sampleView(sample, false)), /Current dispatch/)
  assert.equal(job.placement.status, 'ready')
  assert.equal(p.generation, 1)
})

test('Compute offers a single sample job entry only for authorized roles', () => {
  const render = (role, workspace = {}, options = {}) => renderToStaticMarkup(
    createElement(Compute, {
      ws: {
        ...queue.workspace, role, profile: 'atlas-' + role, operator_enabled: true,
        pools: [{ ...pool, nodes: [], capacity: 1, used: 0 }],
        ...workspace,
      },
      sampleJob: () => {},
      ...options,
    }),
  )
  const job = /aria-label="New job"/g
  for (const role of ['owner', 'operator']) {
    assert.equal(render(role).match(job)?.length, 1)
    assert.doesNotMatch(render(role, { pools: [] }), job)
    const first = render(role, {}, { firstJob: () => {} })
    assert.match(first, /Run first job/)
    assert.doesNotMatch(first, job)
  }
  assert.doesNotMatch(render('viewer'), job)
  assert.doesNotMatch(render('operator', { operator_enabled: false }), job)
  assert.doesNotMatch(render('owner', { simulated: false }), job)
})

test('sample settings expose the existing operator switch only to the owner', () => {
  const settings = (role, simulated = true, busy = false) =>
    renderToStaticMarkup(
      createElement(WorkspaceSettings, {
        ws: { ...queue.workspace, role, operator_enabled: true, simulated },
        busy,
      }),
    )
  for (const role of ['viewer', 'operator']) {
    assert.doesNotMatch(settings(role), /<button|Revoke operator access/)
    assert.match(settings(role), /test profiles/)
  }
  assert.match(settings('owner'), /Revoke operator access/)
  assert.match(settings('owner', true, true), /disabled=""/)
  assert.equal(settings('owner', false), '')
})

function task(id, stage, lane) {
  return {
    id,
    title: 'Parse fortnight durations',
    version: 1,
    versions: [
      {
        number: 1,
        stage,
        pool_id: 'cluster',
        pool_generation: 1,
        run_id: 'wr_' + id,
        selection: stage === 'selected' ? { branch: 'B' } : null,
      },
    ],
    task: {
      id,
      project: 'vercel/ms',
      state: stage,
      lane,
      run_ids: ['wr_' + id],
      delivery: stage === 'selected' ? 'draft_ready' : 'none',
    },
  }
}
function desk(items, view = 'runs', canCreate = false) {
  return renderToStaticMarkup(
    createElement(WorkIndex, {
      index: { items, loading: false, error: false, pending: 0 },
      view,
      canCreate,
    }),
  )
}
test('Only confirmed empty task lists show the first-task prompt', () => {
  const drawList = (state) => renderToStaticMarkup(
    createElement(WorkIndex, {
      index: { items: [], pending: 0, ...state },
      view: 'runs',
      canCreate: true,
    }),
  )
  const loading = drawList({ loading: true })
  assert.match(loading, /role="status"/)
  assert.doesNotMatch(loading, /No project tasks yet|Retry/)
  const failed = drawList({ error: true })
  assert.match(failed, /role="alert"/)
  assert.match(failed, />Retry</)
  assert.doesNotMatch(failed, /No project tasks yet|data-slot="loading"/)
  const empty = drawList({})
  assert.match(empty, /No project tasks yet/)
  assert.match(empty, /href="#\/projects"/)
  assert.doesNotMatch(empty, /role="alert"|data-slot="loading"/)
})

test('Only local sample routing resolves the project task board', () => {
  assert.equal(route('#/tasks', true, false).page, 'runs')
  assert.equal(route('#/tasks', true, true).page, 'fleet')
  assert.equal(route('#/tasks', false, false).page, 'fleet')
  const card = task('ws_current', 'approved', 'planning')
  const html = desk([card])
  assert.match(html, /Approved · start run/)
  assert.match(html, /href="#\/tasks\/ws_current"/)
  assert.doesNotMatch(html, /New task|draggable/)
  assert.match(desk([], 'runs', true), /New task/)
  assert.match(desk([], 'runs', false), /A workspace owner or operator/)
})
test('Held outcomes take precedence on Home even behind four completed exports', () => {
  const items = Array.from({ length: 5 }, (_, i) => task('ws_done' + i, 'selected', 'done'))
  items.push(task('ws_hold', 'held', 'review'))
  const html = desk(items, 'fleet')
  assert.match(html, /Needs investigation/)
  assert.ok(html.indexOf('ws_hold') < html.indexOf('ws_done0'))
  assert.equal((html.match(/data-run-id=/g) || []).length, 4)
})
test('Projection binds the current version and never counts an uncertain selection as complete', () => {
  const item = task('ws_held', 'selected', 'review')
  item.versions.push({ number: 2, stage: 'approved' })
  Object.assign(item.task, { state: 'unknown', delivery: 'none' })
  assert.equal(reviewLinks([item])[0].done, false)
  const html = desk([item])
  assert.match(html, /Check record/)
  assert.doesNotMatch(html, /Draft ready|Selected B/)
  assert.equal(stageInfo({ stage: 'running' }, { lane: 'verifying' }).label, 'Checking fixes')
  delete item.task
  assert.doesNotMatch(desk([item]), /Task board/)
})
