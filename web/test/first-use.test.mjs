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
const state = (role = 'owner', status = null, offline = false) =>
  draw(WorkspaceStart, {
    ws: {
      role,
      tenant: 'atlas',
      simulated: true,
      pools: status ? [{ status, name: 'Sample cluster', nodes: [{}], used: 0, capacity: 1 }] : [],
    },
    busy: offline,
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
test('an empty workspace has a single next action derived from current authority', () => {
  assert.match(state(), /Add compute to Atlas/)
  for (const role of ['viewer', 'operator']) {
    assert.match(state(role), /Ask your workspace owner/)
    assert.doesNotMatch(state(role), /<button/)
  }
  assert.doesNotMatch(state('viewer', 'ready'), /<button/)
  assert.match(state('operator', 'ready'), /Run first job/)
  assertButtonDisabled(state('owner', 'ready', true), 'Run first job')
})
test('restoring a page cannot turn an expired or withdrawn grant into a ready state', () => {
  for (const status of ['stale', 'disconnected', 'unlinked']) {
    const output = state('owner', status)
    assert.doesNotMatch(output, /Run first job|Ready for dispatch/)
    assert.match(output, status === 'unlinked' ? /Compute unlinked/ : /Reconnect your compute/)
  }
})
