import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
const vite = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { checksFor, matchesReview, compatibilityMessage } =
  await vite.ssrLoadModule('/src/BriefTask.tsx')
const { decisionFor } = await vite.ssrLoadModule('/src/WorkIndex.tsx')
const v = {
  number: 1,
  stage: 'review',
  design: {
    plan: {
      checks: ['Keep the original item', 'Optional action'],
      question: { ask: 'Which order?', options: [{ check: 'Old first' }, { check: 'New first' }] },
    },
  },
  plan_state: 'ready',
  decision: null,
}
const decision = (properties) => decisionFor({ versions: [{ ...v, ...properties }] })
test('Inbox never asks for approval of an unanswered or pending plan', () => {
  assert.equal(decision({}), 'Answer a question')
  assert.equal(decision({ plan_state: 'pending' }), undefined)
  assert.equal(decision({ stage: 'held' }), 'Blocked')
  assert.equal(decision({ decision: 0 }), 'Review plan')
  assert.equal(decision({ design: { plan: { question: null } } }), 'Review plan')
  assert.equal(decision({ stage: 'tested' }), 'Review result')
})
test('Only the chosen outcome, retained checks and additional requirement enter scope', () => {
  assert.deepEqual(
    checksFor({ ...v, excluded: [1], amendment: 'Persist this order', decision: 1 }),
    ['Keep the original item', 'New first', 'Persist this order'],
  )
  assert.deepEqual(checksFor(v, 0), ['Keep the original item', 'Optional action', 'Old first'])
  assert.equal(checksFor(v).length, 2)
})
test('The review gate requires exact provenance and per-check observations', () => {
  const source = { repo: 'workspace/project', revision: 'revision' }
  const proof = () => ({
    path: 'app/page.tsx',
    draft: {
      repo: source.repo,
      path: 'app/page.tsx',
      base: source.revision,
      sha256: 'hash',
      body: 'Notes',
    },
    issue: { criteria: [{ frame: 1, covers: [1] }] },
    verdict: { assessment: [{ id: 1, frame: 1, actual: 'Value changed', status: 'pass' }] },
    after: [{}, { png: 'sample' }],
    before: [{}, { png: 'sample' }],
  })
  const accepts = (r) => matchesReview(r, source, 'hash', ['Value updates'])
  assert.equal(accepts(proof()), true)
  for (const mutate of [
    (r) => (r.draft = undefined),
    (r) => (r.draft.sha256 = 'stale'),
    (r) => (r.path = 'wrong'),
    (r) => (r.draft.base = 'wrong'),
    (r) => (r.draft.repo = 'other'),
    (r) => (r.draft.body = ''),
    (r) => (r.after[1].png = ''),
    (r) => r.before.pop(),
    (r) => (r.issue.criteria[0].covers = []),
    (r) => (r.verdict.assessment[0].frame = 0),
    (r) => (r.verdict.assessment[0].actual = ' '),
    (r) => (r.verdict.assessment[0].status = 'untested'),
    (r) => (r.verdict.assessment[0].status = 'fail'),
    (r) => (r.verdict.assessment = []),
  ]) {
    const r = proof()
    mutate(r)
    assert.ok(!accepts(r))
  }
})
test('Source refusal explains the next supported action', () => {
  assert.match(compatibilityMessage('suspicious file name'), /different reviewed revision/)
  assert.match(compatibilityMessage('missing package-lock.json'), /lockfile/)
  assert.equal(compatibilityMessage('Next.js 15 or 16 required'), 'Next.js 15 or 16 required')
})

test('pasting a branch link keeps its precise ref, including slashes', async () => {
  const { githubInput } = await vite.ssrLoadModule('/src/BriefTask.tsx')
  assert.deepEqual(githubInput('https://github.com/sample/flow/tree/review/alpha'), {
    repo: 'sample/flow', branch: 'review/alpha'
  })
  assert.deepEqual(githubInput(' sample/flow '), { repo: 'sample/flow' })
  assert.throws(() => githubInput('https://github.com/sample/flow/tree/main?secret=not-a-token'))
  assert.throws(() => githubInput('https://github.com/sample/flow/tree/../x'))
})

test('a review names the whole objective, including the second decision', async () => {
  const { workTitle } = await vite.ssrLoadModule('/src/WorkIndex.tsx')
  const goal = 'Update the totals after an item changes and preserve the selection when the customer returns to the list.'
  assert.equal(workTitle({title: goal.slice(0,90), versions:[{number:1, design:{plan:{goal}}, brief:goal}]}),goal)
})

test('changed text comes only from the selected step and counts repeated labels', async () => {
  const {changedLines}=await vite.ssrLoadModule('/src/NextFlow.tsx')
  assert.deepEqual(changedLines('4\n4\nOne','4\nOne'),['4'])
  assert.deepEqual(changedLines('Selected 12\nEast','Selected 1\nEast'),['Selected 12'])
  assert.deepEqual(changedLines('a\nb','b\na'),[])
})

const { scopedReady, instruction } = await vite.ssrLoadModule('/src/NextFlow.tsx')
test('Switching a decision uses original slots and preserves the supporting checks', () => {
  const plan = structuredClone(v.design.plan)
  plan.checks = ['Show quota', 'Quota varies', 'Preserve on reload']
  plan.question.options = [{check: 'Variable'}, {check: 'Fixed', replaces: [2]}]
  const task = {design: {protocol: 'scoped-v3', plan}}
  assert.deepEqual(checksFor(task, 0), [...plan.checks, 'Variable'])
  assert.deepEqual(checksFor(task, 1), ['Show quota', 'Preserve on reload', 'Fixed'])
  assert.deepEqual(checksFor(task, 1, 'Confirm', [0]), ['Preserve on reload', 'Fixed', 'Confirm'])
  assert.deepEqual(checksFor({...task, scope_choices: [{}, {error:'Conflict'}]}, 1), [])
  assert.deepEqual(checksFor({...task, decision: 1, effective_scope: {checks:['Pinned']} }), ['Pinned'])
})
test('Browser actions do not read option text as the name of a select', () => {
  const c = {id: 3,kind:'select',name:'ModeAutoManual',options:[{value:'a',label:'Auto'},{value:'b',label:'Manual'}]}
  const frames = [{controls:[c]}, {action:{op:'select',id:3,value:'b'}}]
  assert.equal(instruction(frames, 1), 'Mode → Manual')
  c.name = 'Mode'
  assert.equal(instruction(frames, 1), 'Mode → Manual')
})
test('Region, step, original anchor and readable observations guard a scoped review', () => {
  const ca = {frame:1, area:'Sidebar', covers:[]}
  const a = {frame:1, area:'Sidebar', anchor:true, actual:'present', passed:true}
  assert.equal(scopedReady([ca], [a], [a]), true)
  for(const patch of [{area:'Elsewhere'}, {frame:2}, {actual:' '}, {anchor:false}, {passed:false}]) {
    assert.equal(scopedReady([ca], [a], [{...a, ...patch}]), false)
    assert.equal(scopedReady([ca], [{...a, ...patch}], [a]), false)
  }
  assert.equal(scopedReady([ca], [], [a]), false)
  assert.equal(scopedReady([], [], []), false)
})
