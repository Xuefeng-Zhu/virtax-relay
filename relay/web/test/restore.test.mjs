import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({ server: { middlewareMode: true, ws: false, hmr: false, watch: null } })
after(() => vite.close())
const { RestoreEvidence } = await vite.ssrLoadModule('/src/RestoreEvidence.tsx')
const state = { marker: 'a'.repeat(32), sha256: 'b'.repeat(64), progress: 2 }
const result = {
  state,
  policy_version: 2,
  allowed: false,
  budget: { held: 0, spent: 1, limit: 2 },
  receipt_count: 1,
}
const restore = {
  kind: 'restore',
  status: 'succeeded',
  params: { branch_id: 'main', checkpoint_id: 'cp' },
  result,
}
function render(operations, checkpoints = [{ id: 'cp', state }]) {
  const run = {
    provider: 'emulator',
    operations,
    checkpoints,
    policy: { version: 4, allowed: true },
    budget: { held: 1, spent: 1, limit: 2 },
    branches: [{ id: 'main', state: { progress: 7 } }],
  }
  return renderToStaticMarkup(createElement(RestoreEvidence, { run, branchId: 'main', inspect() {} }))
}

test('observations stay historical after changes on this or another branch', () => {
  const other = { ...restore, params: { ...restore.params, branch_id: 'other' }, status: 'review' }
  assert.equal(render([other]), '')
  const html = render([restore, { ...restore, kind: 'mutate' }, other])
  assert.match(html, /Simulated restore · CP 01 · State matched/)
  assert.match(html, /Policy v2 · Reports revoked · 1\/2 spent · 0 held · 1 receipt/)
  assert.match(html, /progress \(2\)/)
})
for (const status of ['review', 'failed', 'denied', 'pending', 'running', 'queued']) {
  test(`latest ${status} restore hides previous success even with matching candidate fields`, () => {
    for (const candidate of [null, result]) {
      const html = render([restore, { ...restore, status, result: candidate }])
      assert.doesNotMatch(html, /State matched|Reports revoked/)
      assert.match(html, /data-matched="false"/)
      assert.match(html, /View evidence/)
    }
  })
}
test('incomplete records and differences cannot pass', () => {
  assert.match(render([restore], []), /Evidence incomplete/)
  for (const change of [
    { progress: 0 },
    { progress: 1.5 },
    { sha256: '' },
    { marker: [state.marker] },
  ]) {
    const candidate = { ...result, state: { ...state, ...change } }
    assert.match(render([{ ...restore, result: candidate }]), /Evidence incomplete/)
  }
  const different = { ...result, state: { ...state, sha256: 'c'.repeat(64) } }
  assert.match(render([{ ...restore, result: different }]), /State mismatch/)
})
test('inconsistent policy, receipt, or budget data is never reported as fact', () => {
  for (const change of [
    { policy_version: 0 },
    { allowed: 1 },
    { receipt_count: -1 },
    { receipt_count: NaN },
    { budget: {} },
    { budget: { limit: 1, spent: 1, held: 1 } },
  ]) {
    assert.match(
      render([{ ...restore, result: { ...result, ...change } }]),
      /Policy observation missing/,
    )
  }
})
