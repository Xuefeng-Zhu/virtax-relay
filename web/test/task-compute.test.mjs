import { test, after } from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { sameTarget, TargetHistory, TaskCompute } = await vite.ssrLoadModule('/src/TaskCompute.tsx')
const pin = {
  kind: 'virtax',
  pool: 'test-pool',
  generation: 7,
  worker: 'test-worker',
  image: 'a'.repeat(64),
  grant: 'test-grant',
  allocation: 'b'.repeat(64),
}
const ready = { state: 'ready', pin }
const local = { state: 'local', pin: { kind: 'local' } }
const page = (target, props = {}) =>
  renderToStaticMarkup(
    React.createElement(TaskCompute, {
      session: { available: true, started: false, target },
      owner: true,
      ...props,
    }),
  )
test('No pool, sample and denied roles never authorize a GitHub task', () => {
  assert.match(page(undefined), /Set up Virtax/)
  assert.doesNotMatch(page(undefined), /New GitHub task/)
  assert.doesNotMatch(
    page(ready, { owner: false }),
    /test-worker|test-pool|New GitHub task|Set up Virtax/,
  )
  assert.doesNotMatch(
    page(ready, { error: true }),
    /test-worker|test-pool|New GitHub task|Pool ready/,
  )
  assert.match(page(ready, { detail: true }), /simulated scheduling slot/)
})
test('Only the exact native pin may continue, local requires an explicit distinct choice', () => {
  assert.equal(sameTarget(pin, ready), true)
  for (const key of Object.keys(pin)) {
    assert.equal(sameTarget(pin, { ...ready, pin: { ...pin, [key]: 'changed' } }), false, key)
  }
  assert.equal(sameTarget(pin, local), false)
  assert.equal(sameTarget(local.pin, ready), false)
  assert.equal(sameTarget(local.pin, local), true)
  assert.match(page(local), /Local development/)
  assert.doesNotMatch(page(local), /Pool ready/)
  assert.match(page(ready), /New GitHub task/)
})
for (const state of ['unsupported', 'disconnected', 'revoked', 'busy', 'unconfigured']) {
  test(state + ' status blocks the target even if a prior pin was cached', () => {
    const stale = { state, pin }
    assert.equal(sameTarget(pin, stale), false)
    assert.doesNotMatch(page(stale), /New GitHub task|Pool ready|test-pool/)
  })
}
test('A bound run shows history, verified steps and unconfirmed guest requests separately', () => {
  assert.doesNotMatch(
    page(ready, { session: { started: true, available: true, target: ready } }),
    /New GitHub task/,
  )
  const v = {
    target: pin,
    events: [
      { kind: 'guest_intent', step: 'A1', nonce: 'a' },
      { kind: 'guest_verified', step: 'A1', nonce: 'a', screens: ['x', 'y'] },
      { kind: 'guest_intent', step: 'B1', nonce: 'b' },
    ],
  }
  const html = renderToStaticMarkup(
    React.createElement(TargetHistory, { v, current: { state: 'revoked' } }),
  )
  for (const label of [
    '1 verified stage',
    '2 browser frames',
    'no verified reply',
    'unavailable or has changed',
  ])
    assert.ok(html.includes(label))
  assert.doesNotMatch(html, /Pool ready/)
})
