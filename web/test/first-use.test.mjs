import { assertButtonDisabled } from './form-assertions.mjs'
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { Welcome, WorkspaceStart } = await vite.ssrLoadModule('/src/FirstUse.tsx')
const draw = (type, props) => renderToStaticMarkup(createElement(type, props))
const state = (role = 'owner', status = null, offline = false, overrides = {}, busy = offline) =>
  draw(WorkspaceStart, {
    ws: {
      role,
      tenant: 'atlas',
      profile: 'atlas-' + role,
      simulated: true,
      operator_enabled: true,
      catalog: [
        {
          id: 'linux',
          kind: 'host',
          name: 'Atlas Linux',
          compatible: true,
          nodes: [{ id: 'atlas-linux-1' }],
          checks: [{ ok: true }],
        },
      ],
      pools: status
        ? [{ id: 'cluster', generation: 2, status, name: 'Sample cluster', nodes: [{}], used: 0, capacity: 1 }]
        : [],
      ...overrides,
    },
    busy,
    offline,
  })
test('a fresh start separates private instructions, simulation and past runs without dispatch controls', () => {
  const welcome = draw(Welcome, {})
  for (const entry of [
    '#/compute/single',
    '#/compute/pair',
    '/?profile=atlas-owner#/fleet',
    '#/evidence/single',
    'Read only',
    'Try sample',
  ])
    assert.ok(welcome.includes(entry))
  assert.doesNotMatch(welcome, /\/connect\/|Queue job|api\/jobs/)
  assert.doesNotMatch(draw(Welcome, { sample() {} }), /profile=atlas-owner/)
})
test('owners start with a task and get a simulated computer by default, with manual setup available', () => {
  const home = state()
  assert.match(home, /href="#\/tasks\/new"[^>]*>New task/)
  assert.match(home, /Creating your first task links Atlas Linux/)
  assert.match(home, /href="#\/projects"[^>]*>Open projects/)
  assertButtonDisabled(home, 'Add compute', false)
  assert.doesNotMatch(home, /Prepare compute|Run first job|Ready for dispatch/)
  const unavailable = state('owner', null, false, { catalog: [] })
  assert.doesNotMatch(unavailable, /links Atlas Linux/)
  assert.match(unavailable, /Connect a simulated compute pool/)
  const busy = state('owner', null, false, {}, true)
  assertButtonDisabled(busy, 'New task')
  assertButtonDisabled(busy, 'Add compute')
})
test('only authorized roles get the task shortcut and the optional sample job', () => {
  for (const role of ['viewer', 'operator']) {
    assert.match(state(role), /Ask your workspace owner/)
    assert.doesNotMatch(state(role), /<button|#\/tasks\/new/)
  }
  for (const role of ['owner', 'operator']) {
    const ready = state(role, 'ready')
    assert.match(ready, /href="#\/tasks\/new"[^>]*>New task/)
    assert.match(ready, /Sample cluster is your default compute/)
    assertButtonDisabled(ready, 'Run first job', false)
    assert.doesNotMatch(ready, /Prepare compute|Add compute/)
  }
  assert.doesNotMatch(state('viewer', 'ready'), /<button|#\/tasks\/new/)
  assert.doesNotMatch(
    state('operator', 'ready', false, { operator_enabled: false }),
    /Run first job|#\/tasks\/new/,
  )
  assertButtonDisabled(state('owner', 'ready', true), 'Run first job')
  assert.doesNotMatch(state('owner', 'ready', true), /#\/tasks\/new/)
})
test('private workers keep their original enrollment, cost warning and job flow', () => {
  const fresh = state('owner', null, false, { simulated: false })
  assert.match(fresh, /Add compute to Private Virtax/)
  assert.match(fresh, /Jobs can incur host charges/)
  assert.doesNotMatch(fresh, /#\/tasks\/new|Atlas Linux/)
  const ready = state('owner', 'ready', false, { simulated: false })
  assertButtonDisabled(ready, 'Run first job', false)
  assert.doesNotMatch(ready, /#\/tasks\/new/)
})
test('restoring a page cannot turn an expired or withdrawn grant into a ready state', () => {
  for (const status of ['stale', 'disconnected', 'unlinked']) {
    const output = state('owner', status)
    assert.doesNotMatch(output, /Run first job|Ready for dispatch|#\/tasks\/new/)
    assert.match(output, status === 'unlinked' ? /Compute unlinked/ : /Reconnect your compute/)
  }
})
