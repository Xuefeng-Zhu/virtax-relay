import { assertButtonDisabled } from './form-assertions.mjs'
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { JobView, QueueForm, jobsAPI, publicationPlan, suggested } =
  await vite.ssrLoadModule('/src/Fleet.tsx')
const { Unauthorized, Rejected } = await vite.ssrLoadModule('/src/model.ts')

const id = 'run_' + 'a'.repeat(32)
const time = '2026-12-28T00:00:00Z'
const manifest = {
  title: 'Repair parser',
  task: 'duration',
  artifact: 'duration.py',
  model: 'fixture',
  oracle: 'Duration grammar · milliseconds',
}
const job = {
  id,
  manifest,
  status: 'review',
  stage: 'Review artifacts',
  actions: ['pause', 'cancel', 'select', 'worker_loss', 'revoke'],
  reason: 'Awaiting decision',
  created_at: time,
  deadline_at: time,
}
function branch(name, actual) {
  return {
    id: name,
    name,
    generation: 1,
    phase: 'running',
    worker_id: 'local-01',
    machine_id: name + '-vm',
    state: {
      tests: [{ name: 'Milliseconds', input: '5ms', expected: 5, actual, passed: actual === 5 }],
      passed: actual === 5 ? 1 : 0,
      total: 1,
      sha256: 'a'.repeat(64),
      progress: 1,
      diff: '- bad\n+ good',
      source: 'good',
    },
  }
}
const candidate = branch('candidate-b', 5)
const run = {
  id,
  task: 'duration',
  branches: [branch('main', 300000), branch('candidate-a', 300000), candidate],
  checkpoints: [],
  resources: [],
  reservations: [],
  operations: [],
  receipts: [],
  selected: null,
  ci: { base_revision: 'e'.repeat(64) },
  budget: { limit: 2, held: 0, spent: 0 },
  policy: { allowed: true, version: 3 },
}
const selected = { branch_id: candidate.id, generation: 1, sha256: candidate.state.sha256 }
const binding = {
  branch_id: candidate.id,
  generation: 1,
  artifact_sha256: candidate.state.sha256,
  policy_version: 3,
  base_revision: run.ci.base_revision,
}
const approval = { id: 'op_approve', kind: 'approve', status: 'succeeded', params: binding }
const publication = { id: 'op_publish', kind: 'publish', status: 'review', params: binding }
const draw = (changes = {}, states = {}) =>
  renderToStaticMarkup(
    createElement(JobView, {
      data: {
        job: { ...job, ...changes },
        run: { ...run, ...states },
        events: [{ kind: 'dispatch', detail: 'Slot 1 · start', at: time }],
      },
    }),
  )

test('native result selection keeps test evidence and download without publication or simulated controls', () => {
  const view = (pinned) =>
    renderToStaticMarkup(
      createElement(JobView, {
        native: true,
        data: { job, run: { ...run, provider: 'virtax', selected: pinned }, events: [] },
      }),
    )
  const review = view(null)
  assert.match(review, /Private Virtax/)
  assert.doesNotMatch(review, /AWS Virtax/)
  assert.match(review, /Milliseconds/)
  assert.match(review, /Select result/)
  const finished = view(selected)
  assert.match(finished, /Download duration.py/)
  assert.match(finished, /Selected result/)
  for (const html of [review, finished])
    assert.doesNotMatch(html, /Local fixture|Synthetic CI|Approve|Test worker loss|Revoke/i)
})

test('file selection is distinct from approval, optional publication and resource cleanup', () => {
  const resources = [
    { kind: 'machine', id: candidate.machine_id, destroyed: false },
    { kind: 'point', id: 'cp1', destroyed: false },
    { kind: 'point', id: 'cp2', destroyed: true },
  ]
  const saving = draw({ status: 'running', stage: 'Select', actions: ['cancel'] })
  assert.match(saving, /Saving file/)
  assert.doesNotMatch(saving, /Download duration.py|Selected result|Approve exact revision/)
  const committed = draw({ status: 'running', stage: 'Select', actions: ['cancel'] }, { selected })
  assert.match(committed, /File selected.*Download duration.py/)
  assert.doesNotMatch(committed, /Saving file|Approve exact revision/)
  const saved = draw({ actions: ['approve', 'cancel'] }, { selected, resources })
  assert.match(saved, /File selected/)
  assert.match(saved, /1 VM · 1 Point retained/)
  assert.match(saved, /Download duration.py.*Optional exercise.*Approve exact revision/)
  assert.doesNotMatch(saved, /Publish to test CI|Accepted once|Compute released/)
  const approved = draw(
    { actions: ['publish', 'cancel'] },
    { selected, resources, operations: [approval] },
  )
  assert.match(approved, /Revision approved.*Publish to test CI/)
  assert.doesNotMatch(approved, /Accepted once/)
  const cleaned = draw(
    { actions: [], status: 'cancelled', stage: 'Resources released' },
    {
      selected,
      resources: resources.map((r) => ({ ...r, destroyed: true })),
    },
  )
  assert.match(cleaned, /Download duration.py.*Job resources released. File retained./)
  assert.doesNotMatch(cleaned, /Approve exact revision|Cancel job|Accepted once/)
  const ambiguous = draw(
    { actions: [], status: 'blocked', stage: 'Cleanup blocked' },
    { selected, resources },
  )
  assert.match(ambiguous, /Release unconfirmed/)
  assert.doesNotMatch(ambiguous, /Job resources released|Approve exact revision|Cancel job/)
})

test('file test counts only come from the pinned generation and hash', () => {
  const counts = /1\/1 tests passed/
  assert.match(draw({ actions: [] }, { selected }), counts)
  for (const patch of [{ generation: 7 }, { sha256: 'stale' }]) {
    const seen = draw({ actions: [] }, { selected: { ...selected, ...patch } })
    assert.doesNotMatch(seen, counts)
    assert.match(seen, /Download duration.py/)
  }
})

test('queue form restricts model sources and presents supported task defaults', () => {
  const form = (role) => renderToStaticMarkup(createElement(QueueForm, { role }))
  const operator = form('operator')
  assert.match(operator, /maxLength="64"/i)
  assert.match(operator, /Duration parser/)
  assert.match(operator, /Parking fee/)
  assert.doesNotMatch(operator, /Recorded model replay/)
  assert.match(operator, /min="60" max="3600"/)
  assert.match(form('agent'), /Recorded model replay/)
  assert.doesNotMatch(form('agent'), /Duration parser/)
  assertButtonDisabled(form('read'), 'Queue job')
})

test('the queue is visible before machine creation and actions follow server permissions', () => {
  const html = draw(
    { status: 'queued', queue_position: 2, actions: ['pause', 'cancel'] },
    { branches: [] },
  )
  assert.match(html, /Queue position 2/)
  assert.match(html, /Slot 1 · start/)
  assert.match(html, /Pause/)
  assert.doesNotMatch(html, /Select result|Test worker loss|Resume/)
  assert.doesNotMatch(
    draw({ actions: [] }),
    /Select result|Test worker loss|Revoke reporting|Pause|Cancel job/,
  )
})

test('the inspector prioritizes a passing candidate and retains observed failing values', () => {
  assert.equal(suggested(run), candidate)
  const html = draw()
  assert.match(html, /Inspect candidate-b/)
  assert.match(html, /300000/)
  assert.match(html, /Select result/)
  assert.match(html, /Test worker loss/)
  const noGood = draw({}, { branches: [branch('candidate-a', 2)] })
  assert.match(noGood, /Inspect a running branch with all tests passing/)
  assertButtonDisabled(noGood, 'Select result')
  assert.equal(
    publicationPlan({
      ...run,
      selected,
      resources: [{ id: candidate.machine_id, destroyed: true }],
    }).binding,
    undefined,
  )
})

test('publication requires the pinned generation, hash, policy, budget and current HEAD', () => {
  const ready = { ...run, selected, operations: [approval] }
  const plan = publicationPlan(ready)
  assert.deepEqual(plan.binding, binding)
  assert.equal(plan.approval, approval.id)
  const actions = ['publish', 'approve']
  assert.match(draw({ actions }, ready), /Publish to test CI/)
  for (const patch of [
    { selected: { ...selected, generation: 2 } },
    { selected: { ...selected, sha256: 'old' } },
    { ci: { base_revision: null } },
    { policy: { version: 4, allowed: false } },
    { budget: { limit: 2, spent: 1, held: 1 } },
  ]) {
    const state = { ...ready, ...patch }
    assert.equal(publicationPlan(state).binding, undefined)
    assert.doesNotMatch(draw({ actions }, state), /Publish to test CI|Approve exact revision/)
  }
  const stale = draw({ actions }, { ...ready, ci: { base_revision: 'd'.repeat(64) } })
  assert.match(stale, /Approve new revision/)
  assert.doesNotMatch(stale, /Publish to test CI/)
})

test('an unresolved CI effect offers lookup and remains visible after revocation and cleanup', () => {
  const pending = {
    selected,
    operations: [approval, publication],
    policy: { allowed: false, version: 4 },
    reservations: [{ effect_key: 'ci/publish', status: 'sent', operation_id: publication.id }],
  }
  const html = draw({ actions: ['reconcile'] }, pending)
  assert.match(html, /Look up receipt/)
  assert.doesNotMatch(html, /Publish to test CI|Accepted once/)
  const receipt = { id: 'ci_123', operation_id: publication.id, effect_key: 'ci/publish' }
  const lookup = {
    id: 'op_lookup',
    kind: 'reconcile_ci',
    status: 'succeeded',
    params: { publication_id: publication.id },
    result: { receipt_id: receipt.id, lookup: true, revision: 'abc' },
  }
  const resolved = draw(
    { actions: [], status: 'completed' },
    {
      ...pending,
      receipts: [receipt],
      operations: [...pending.operations, lookup],
      resources: [{ id: candidate.machine_id, destroyed: true }],
      ci: { base_revision: null },
    },
  )
  assert.match(resolved, /Receipt recovered by lookup/)
  assert.match(resolved, /Accepted once/)
  assert.match(resolved, /Commit abc/)
  assert.doesNotMatch(resolved, /Look up receipt|Publish to test CI/)
})

test('the recovery observation exposes the original replay gap and source-drain limit', () => {
  const op = {
    id: 'op_recovery',
    kind: 'worker_loss',
    status: 'succeeded',
    params: { branch_id: candidate.id },
    result: {
      generation: 2,
      previous_worker_id: 'local-01',
      worker_id: 'local-02',
      replay_gap: 1,
      checkpoint_id: 'cp1',
    },
    elapsed_ms: 23.5,
  }
  const html = draw({}, { operations: [op], checkpoints: [{ id: 'cp1' }] })
  assert.match(html, /Recovered candidate-b from CP 01/)
  assert.match(html, /Replay gap 1 edit · 23.5 ms/)
  assert.match(html, /Simulated · Source drain unverified/)
})

test('same-origin submissions use the original key across retries and surface capacity rejection', async (t) => {
  const calls = []
  const token = 'only-a-fixture'
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, options })
    if (calls.length === 1) throw new Error('lost ack')
    if (calls.length === 2) return Response.json({ id })
    if (calls.length === 3)
      return Response.json({ detail: 'Active job limit reached' }, { status: 429 })
    return Response.json({}, { status: 401 })
  })
  const intent = { key: 'key-1', body: { action: 'pause' }, path: '/' + id + '/actions' }
  await assert.rejects(jobsAPI(intent.path, token, intent), /lost ack/)
  assert.deepEqual(await jobsAPI(intent.path, token, intent), { id })
  assert.deepEqual(calls[0], calls[1])
  const { url, options } = calls[0]
  assert.equal(url, '/api/jobs/' + id + '/actions')
  assert.equal(options.redirect, 'error')
  assert.equal(options.credentials, 'omit')
  assert.equal(options.mode, 'same-origin')
  assert.equal(options.headers.Authorization, 'Bearer ' + token)
  assert.equal(options.headers['Idempotency-Key'], intent.key)
  assert.deepEqual(JSON.parse(options.body), { action: 'pause' })
  await assert.rejects(
    jobsAPI('', token),
    (e) => e instanceof Rejected && e.message === 'Active job limit reached',
  )
  await assert.rejects(jobsAPI('', token), Unauthorized)
})

const { route } = await vite.ssrLoadModule('/src/Fleet.tsx')
const { held, match, needsReview, priority, nextStep, InboxView, Overview } =
  await vite.ssrLoadModule('/src/Overview.tsx')

test('only valid run and receipt paths identify a job, including inbox back links', () => {
  assert.deepEqual(route('#/approvals/' + id + '/receipt'), {
    page: 'approvals',
    id,
    receipt: true,
  })
  assert.equal(route('#/evidence').page, 'evidence')
  for (const value of [
    '../other',
    'run_bad',
    id + '/actions',
    id + '?token',
    '/' + id,
    id + '/receipt/extra',
  ]) {
    assert.equal(route('#/fleet/' + value).id, '')
  }
})

test('a hold outranks active reviews after cancellation, but a pending send is not yet a manual hold', () => {
  const cancelled = { ...job, status: 'cancelled', unresolved: true, actions: [] }
  const active = { ...cancelled, status: 'publishing' }
  assert(held(cancelled))
  assert(!held(active))
  assert(!needsReview(active))
  assert(match(cancelled, 'review', 'parser'))
  assert(match(cancelled, 'finished', ''))
  assert.equal(nextStep(cancelled).kind, 'hold')
  const entries = [active, job, cancelled].sort(priority)
  assert.deepEqual(entries, [cancelled, job, active])
  const resolved = { ...cancelled, unresolved: false, receipt_id: 'ci_127aecba' }
  assert(match(resolved, 'receipts', '127AEC'))
  assert(!needsReview(resolved))
})

test('a stored receipt never conceals blocked resource cleanup in the inbox', () => {
  const blocked = {
    ...job,
    status: 'blocked',
    reason: 'Deletion not confirmed',
    receipt_id: 'ci_127aecba',
  }
  const queue = { jobs: [blocked], role: 'read' }
  const html = renderToStaticMarkup(createElement(InboxView, { queue, observations: {} }))
  assert.match(html, /Needs investigation/)
  assert.match(html, /Deletion not confirmed/)
  assert.match(html, /Only operators can act/)
  assert.doesNotMatch(html, /Approve revision|Publish to test CI/)
})

test('a current selection needs exact approval again if the base or policy changes', () => {
  const pinned = { ...run, selected, operations: [approval] }
  const decide = (changes) => nextStep(job, { job, run: { ...pinned, ...changes } })
  assert.equal(decide({}).kind, 'approved')
  assert.equal(decide({ ci: { base_revision: 'c'.repeat(64) } }).title, 'Reapprove base')
  assert.equal(decide({ policy: { allowed: true, version: 4 } }).kind, 'approval')
  for (const changes of [
    { ci: { base_revision: null } },
    { policy: { allowed: false, version: 4 } },
    { selected: { ...selected, generation: 2 } },
  ]) {
    assert.equal(decide(changes).kind, 'blocked')
  }
  assert.equal(nextStep(job, { job: { ...job, id: 'another' }, run: pinned }).kind, 'pending')
})

test('visibility and counts use returned jobs and capacity, including the tenant slot cap', () => {
  const queue = {
    tenant: 'test',
    role: 'read',
    capacity: {
      slots: 3,
      used: 1,
      active: 6,
      queue_limit: 8,
      tenant_slots: 2,
      tenant_used: 1,
      per_run: 1,
      queued: 2,
    },
    jobs: [job],
  }
  const draw = (queue) =>
    renderToStaticMarkup(
      createElement(Overview, {
        queue,
        observations: { [id]: { job, run } },
        view: { key: 'all', query: '' },
      }),
    )
  const html = draw(queue)
  assert.match(html, /1 run needs review/)
  assert.match(html, /1 \/ 3 in use/)
  assert.match(html, /Tenant slots 1\/2/)
  assert.match(html, /Live Virtax worker data unavailable/)
  assert.match(draw({ ...queue, jobs: [] }), /No runs yet/)
  assert.doesNotMatch(draw({ ...queue, jobs: [] }), /Choose a first job/)
  const agent = draw({ ...queue, role: 'agent', jobs: [] })
  assert.match(agent, /Parking fee/)
  assert.doesNotMatch(agent, /Duration parser|Invoice reconciliation/)
})

test('browser intents are tied to the observed role and tenant and fit the API key limit', async () => {
  const { workspaceKey } = await vite.ssrLoadModule('/src/Fleet.tsx')
  const now = workspaceKey({ tenant: 'red', role: 'operator' })
  assert.equal(now, 'relay.ui1:red:operator:')
  assert.notEqual(now, workspaceKey({ tenant: 'blue', role: 'operator' }))
  assert.notEqual(now, workspaceKey({ tenant: 'red', role: 'agent' }))
  assert(
    (workspaceKey({ tenant: 'x'.repeat(64), role: 'operator' }) + crypto.randomUUID()).length <=
      128,
  )
})
