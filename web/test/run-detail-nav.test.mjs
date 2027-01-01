import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { JobView, RunAudit, branchOrigin } = await vite.ssrLoadModule('/src/JobDetail.tsx')
const { selected: run } = JSON.parse(
  readFileSync(new URL('../../results/byoc-web/web.json', import.meta.url), 'utf8'),
)
const job = {
  id: run.id,
  created_at: run.created_at,
  deadline_at: run.deadline_at,
  status: 'review',
  stage: 'Review artifacts',
  actions: [],
  manifest: { task: 'duration', title: 'Compare fixes', artifact: 'duration.py' },
}
const draw = (type, observed = run, task = job, native = true) =>
  renderToStaticMarkup(
    createElement(type, { data: { run: observed, job: task, events: [] }, native }),
  )

test('run navigation preserves the actual controls and only links supported evidence', () => {
  const compared = draw(JobView)
  assert.match(compared, /Explore run.*Timeline.*Compare.*Outputs.*Audit/)
  assert.match(compared, /Last worker · .*Forked from CP 01/)
  assert.match(compared, /Download duration.py/)
  assert.doesNotMatch(compared, /Test worker loss|Approve exact revision|Select result|>Pause</)
  const queued = draw(
    JobView,
    { ...run, branches: [], selected: null },
    { ...job, status: 'queued' },
  )
  assert.match(queued, /Explore run.*Timeline.*Audit/)
  assert.doesNotMatch(queued, /> Compare<|> Outputs<|Download duration.py/)
})

test('the branch origin must match the current branch generation, VM and verified Point use', () => {
  const branch = run.branches[2]
  const origin = branchOrigin(run, branch)
  assert.equal(origin.kind, 'fork')
  for (const mismatch of [{ machine_id: 'old' }, { generation: 2 }, { checkpoint_id: 'old' }])
    assert.equal(branchOrigin(run, { ...branch, ...mismatch }), undefined)
  for (const mismatch of [
    { run_id: 'another' },
    { status: 'pending' },
    { result: { ...origin.result, state: { ...origin.result.state, marker: 'another' } } },
  ]) {
    const operations = run.operations.map((o) => (o === origin ? { ...o, ...mismatch } : o))
    assert.equal(branchOrigin({ ...run, operations }, branch), undefined)
  }
})

test('branch ledger separates historical observations, pending cleanup and unconfirmed resources', () => {
  const branch = run.branches[0]
  const machine = run.resources.find((r) => r.id === branch.machine_id)
  for (const [patch, status] of [
    [{ destroyed: false, removing: false }, 'Retained in ledger'],
    [{ destroyed: true, removing: false }, 'Removed'],
    [{ destroyed: false, removing: true }, 'Removal pending'],
    [{ destroyed: true, removing: true }, 'Unconfirmed'],
    [{ run_id: 'another' }, 'Unconfirmed'],
    [{ kind: 'point' }, 'Unconfirmed'],
  ]) {
    const html = draw(RunAudit, {
      ...run,
      branches: [branch],
      resources: [{ ...machine, ...patch }],
    })
    assert.match(html, /Branch machines.*Last observed/)
    assert(html.includes(branch.machine_id) && html.includes(branch.worker_id))
    assert(html.includes(status))
    assert.doesNotMatch(html, /<button|<form|<input|Live worker|Current worker/)
  }
})

test('the audit is read only and reports current policy separately from historical approval', () => {
  const op = {
    kind: 'approve',
    status: 'succeeded',
    id: 'approval-1',
    created_at: run.created_at,
    params: {
      policy_version: 2,
      base_revision: 'past-rev',
      artifact_sha256: 'original',
      extra: 'ignored-field',
    },
  }
  const html = draw(
    RunAudit,
    {
      ...run,
      operations: [op],
      policy: { allowed: false, version: 3 },
      budget: { limit: 1, spent: 0, held: 1 },
    },
    job,
    false,
  )
  assert.match(html, /Current policy.*v3 · Reporting revoked.*0 spent · 1 held/)
  assert.match(html, /approval-1.*Policy version.*2.*past-rev.*original/)
  assert.doesNotMatch(html, /ignored-field|<button|<form|<input/)
})
