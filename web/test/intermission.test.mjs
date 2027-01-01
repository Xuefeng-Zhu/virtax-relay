import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const { QueueForm } = await vite.ssrLoadModule('/src/Fleet.tsx')
const { match, nextStep } = await vite.ssrLoadModule('/src/Overview.tsx')
const { SweepProgress, scheduleEvents, wakeEvidence } =
  await vite.ssrLoadModule('/src/Intermission.tsx')
const draw = (component, props) => renderToStaticMarkup(createElement(component, props))
const id = 'run_' + '1'.repeat(32)
const urgent = 'run_' + '2'.repeat(32)
const job = {
  id,
  manifest: { title: 'Parser', task: 'duration', priority: 'batch' },
  stage: 'Duration sweep',
  status: 'running',
  intermission: {
    phase: 'allocated',
    total: 16,
    completed: 3,
    interruptions: 0,
    reason: 'Allocated',
    peer_id: null,
  },
}

test('duration priority is optional, defaults to Standard and is only selectable by an operator', () => {
  const form = (props) => draw(QueueForm, { role: 'operator', ...props })
  assert.match(form(), /checked="" value="standard"/)
  assert.match(form(), /Effect budget/)
  assert.match(form({ urgent: true }), /checked="" value="urgent"/)
  assert.doesNotMatch(form({ urgent: true }), /Effect budget/)
  for (const props of [
    { initial: 'invoice' },
    { initial: 'fee' },
    { role: 'agent' },
    { role: 'read' },
  ]) {
    assert.doesNotMatch(form({ ...props, urgent: true }), /Intermission|Urgent|name="schedule"/)
  }
})

test('only a running batch that can yield offers an urgent shortcut, with bounded peer links', () => {
  const show = (change = {}, queueUrgent = () => {}) =>
    draw(SweepProgress, {
      job: { ...job, intermission: { ...job.intermission, ...change } },
      queueUrgent,
    })
  assert.match(show(), /Queue urgent job/)
  assert.match(show(), /768 cases checked/)
  for (const change of [
    { phase: 'suspended' },
    { completed: 0 },
    { completed: 16 },
    { interruptions: 1 },
  ])
    assert.doesNotMatch(show(change), /Queue urgent job/)
  assert.doesNotMatch(show({}, null), /Queue urgent job/)
  assert.match(show({ peer_id: urgent }), new RegExp('fleet/' + urgent))
  for (const peer_id of [id, urgent + '/receipt', 'https://example.invalid'])
    assert.doesNotMatch(show({ peer_id }), /href=/)
})

test('automatic preemption and operator holds stay distinct in Fleet and event history', () => {
  const suspended = {
    ...job,
    intermission: { ...job.intermission, phase: 'suspended', interruptions: 1 },
  }
  const manual = { ...suspended, status: 'paused' }
  assert(match(suspended, 'working', 'preempted'))
  assert(!match(suspended, 'paused', ''))
  assert(match(manual, 'paused', 'batch'))
  assert.equal(nextStep(manual).title, 'Paused by operator · 3/16')
  assert.equal(nextStep(suspended).title, 'Preempted · 3/16')
  const labels = (...kinds) => scheduleEvents(kinds.map((kind) => ({ kind }))).map((e) => e.label)
  assert.deepEqual(
    labels('intermission_check', 'dispatch', 'intermission_suspended', 'intermission_resumed'),
    ['Preempted', 'Resumed automatically'],
  )
  assert.deepEqual(
    labels('intermission_suspended', 'paused', 'intermission_wake', 'intermission_resumed'),
    ['Preempted', 'Paused by operator', 'Wake requested', 'Resumed by operator'],
  )
  assert.deepEqual(labels('intermission_resumed'), ['Wake verified'])
})

test('a matching wake requires the latest emulated branch, machine, generation and state', () => {
  const params = { branch_id: 'main', generation: 1 }
  const result = { branch_id: 'main', machine_id: 'm' }
  const state = { progress: 2, marker: 'observed', sha256: 'file' }
  const op = { status: 'succeeded', params }
  const before = { ...op, kind: 'inspect', result: { branch_id: 'main', state } }
  const sleep = { ...op, kind: 'hibernate', result }
  const wake = { ...op, kind: 'wake', result: { ...result, state } }
  const evidence = (...operations) => wakeEvidence({ provider: 'emulator', operations })
  assert.equal(evidence(before, sleep, wake).matched, true)
  assert.equal(evidence(before, sleep, wake, sleep), undefined)
  for (const override of [
    { status: 'review' },
    { params: { ...params, generation: 2 } },
    { result: { ...wake.result, machine_id: 'other' } },
    { result: { ...wake.result, branch_id: 'another' } },
    { result: { ...result, state: null } },
  ])
    assert.equal(evidence(before, sleep, { ...wake, ...override }), undefined)
  for (const change of [{ marker: 'another' }, { sha256: 'other' }, { progress: 3 }])
    assert.equal(
      evidence(before, sleep, { ...wake, result: { ...result, state: { ...state, ...change } } })
        .matched,
      false,
    )
})
