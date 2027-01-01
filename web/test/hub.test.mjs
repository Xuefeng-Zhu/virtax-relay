import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { route, reviewLink, link, query, api, previewTicket, accessLost, errorMessage, SessionContext } =
  await vite.ssrLoadModule('/src/hubApi.ts')
const { HubPreview } = await vite.ssrLoadModule('/src/HubPreview.tsx')
const { Snapshots, ServiceDiagnostics } = await vite.ssrLoadModule('/src/HubServices.tsx')

const rolling = {
  mode: 'normal', reason: null, observed_at: 300, interval_seconds: 10, stale: false,
  planned: 3, covered: 2, gap_count: 1, gaps: [{ start: 280, end: 290 }],
}

test('incident-only snapshots hide scheduled coverage and prior rolling probe details', () => {
  for (const reason of [null, 'latency_recovery', 'latency_probe']) {
    const sample = { ...rolling, mode: 'incident', interval_seconds: null, reason }
    const html = renderToStaticMarkup(createElement(Snapshots, { sample }))
    assert.match(html, /Incident only/)
    assert.match(html, /Operators can enable rolling snapshots/)
    assert.doesNotMatch(html, /Schedule|planned|interval|seconds|coverage gap|<button|<input/)
  }
  const sample = { ...rolling, mode: 'incident', reason: 'low_disk', stale: true }
  const stale = renderToStaticMarkup(createElement(Snapshots, { sample }))
  assert.match(stale, /Insufficient disk space/)
  assert.match(stale, /Current capture readiness is unknown/)
  assert.doesNotMatch(stale, /Every 10 seconds|coverage gap/)
})

test('rolling snapshot reports retain cadence and gaps only when reported', () => {
  const html = renderToStaticMarkup(createElement(Snapshots, { sample: rolling }))
  assert.match(html, /2 of 3 planned 10-second intervals/)
  assert.match(html, /Every 10 seconds/)
  assert.match(html, /1 coverage gap/)
  const sample = { ...rolling, mode: 'slow', reason: 'latency_recovery' }
  const recovering = renderToStaticMarkup(createElement(Snapshots, { sample }))
  assert.match(recovering, /Recovering/)
  assert.doesNotMatch(recovering, /Every 10 seconds/)
  assert.match(renderToStaticMarkup(createElement(Snapshots)), /has not been reported/)
})

test('service diagnostic counts keep recovery freshness distinct from the latest signal', () => {
  assert.equal(renderToStaticMarkup(createElement(ServiceDiagnostics)), '')
  const telemetry = {
    logs: 12, spans: 9, traces: 4, recovery_indexes: 1, status: 'current', recovery_status: 'stale',
    samples: [{ detail: 'private sample' }],
  }
  const html = renderToStaticMarkup(createElement(ServiceDiagnostics, { telemetry }))
  assert.match(html, /Latest signal · Current/)
  for (const [name, count] of [['Logs', 12], ['Spans', 9], ['Traces', 4], ['Recovery indexes', '1 · Stale']]) {
    assert.ok(html.includes('<dt>' + name + '</dt><dd>' + count + '</dd>'))
  }
  assert.doesNotMatch(html, /private sample/)
  const missing = { logs: 0, spans: 0, traces: 0, recovery_indexes: 0, status: 'missing', recovery_status: 'missing' }
  const empty = renderToStaticMarkup(createElement(ServiceDiagnostics, { telemetry: missing }))
  assert.match(empty, /Latest signal · Missing/)
  assert.match(empty, /0 · Missing/)
})

const digest = 'a'.repeat(64)
const ticket = { origin: 'https://' + 'b'.repeat(48) + '.example.test', ticket: 't'.repeat(43) }
const waiting = { status: 'waking', retry_after_ms: 1000 }

function previewPane(record, links = true) {
  const props = {
    project: { id: 'shop' },
    record: { id: 'task', live_preview: links ? '#/task' : null, ...record },
    candidate: {
      id: 'b2', digest, version: 2, shared: true, preview: links ? '#/task?candidate=b2' : null,
      comments: [{ name: 'Sam', timestamp: '12:00 UTC', message: 'Checked order 1105' }],
    },
  }
  return renderToStaticMarkup(createElement(SessionContext.Provider, { value: { online: true } },
    createElement(HubPreview, props)))
}

test('closing a Task hides both previews before sealing, retaining feedback without a gateway error', () => {
  for (const status of ['merged', 'abandoned']) {
    for (const links of [true, false]) {
      const html = previewPane({ status }, links)
      assert.match(html, /Waiting for the environment archive/)
      assert.match(html, /Checked order 1105/)
      assert.doesNotMatch(html, /Review v2|Live development|Post feedback|gateway unavailable|Available copies/)
    }
    const archived = previewPane({ status, expires_at: '2027-01-08T00:00:00Z' })
    assert.match(archived, /Available copies/)
    assert.match(archived, /Checked order 1105/)
    assert.doesNotMatch(archived, /Review v2|Live development|Post feedback|Waiting for/)
  }
})

test('an active task keeps its earlier shared build after closing a pull request', () => {
  const active = { status: 'pr_closed', pr_status: 'closed', candidate_id: 'b3' }
  assert.match(previewPane(active), /Review v2/)
  assert.match(previewPane(active), /Post feedback/)
  assert.match(previewPane(active, false), /Preview gateway unavailable/)
  const suspended = previewPane({ status: 'suspended' })
  assert.match(suspended, /Review v2/)
  assert.doesNotMatch(suspended, /Live development/)
})

test('a sleeping fixed preview keeps the same ticket request and respects the wake interval', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.method, options.body, options.headers])
    if (calls.length === 3) return Response.json(ticket)
    return Response.json(waiting, { status: 202 })
  })
  const waking = t.mock.fn()
  const result = previewTicket('session', 'shop', 'b2', digest, new AbortController().signal, waking)
  for (let n = 1; n <= 2; n++) {
    await flush()
    t.mock.timers.tick(999)
    await flush()
    assert.equal(waking.mock.callCount(), n)
    assert.equal(calls.length, n)
    t.mock.timers.tick(1)
  }
  assert.deepEqual(await result, ticket)
  const key = calls[0][3]['Idempotency-Key']
  assert(key)
  assert.deepEqual(calls, Array(3).fill([
    '/api/hub/projects/shop/preview/fixed/b2/ticket', 'POST', JSON.stringify({ digest }),
    { Authorization: 'Bearer session', 'Content-Type': 'application/json', 'Idempotency-Key': key },
  ]))
})

test('closing the preview or switching builds cancels a pending wake before the next POST', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const send = t.mock.method(globalThis, 'fetch', async () => Response.json(waiting, { status: 202 }))
  const controller = new AbortController()
  const result = previewTicket('session', 'shop', 'b2', digest, controller.signal, () => {})
  await flush()
  controller.abort()
  await assert.rejects(result, { name: 'AbortError' })
  t.mock.timers.tick(60_000)
  assert.equal(send.mock.callCount(), 1)
})

test('a revocation or terminal error during startup stops all ticket retries', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  for (const status of [401, 403, 404, 409, 503]) {
    let attempts = 0
    const send = t.mock.method(globalThis, 'fetch', async () => ++attempts === 1
      ? Response.json(waiting, { status: 202 })
      : Response.json({ error: { message: 'Preview unavailable.' } }, { status }))
    const result = previewTicket('session', 'shop', 'b2', digest, new AbortController().signal, () => {})
    await flush()
    t.mock.timers.tick(1000)
    await assert.rejects(result, e => {
      assert.equal(accessLost(e), [401, 403].includes(status))
      return errorMessage(e) === 'Preview unavailable.'
    })
    assert.equal(attempts, 2)
    send.mock.restore()
  }
})

test('live previews and malformed or ambiguous replies never enter the wake loop', async (t) => {
  for (const [pin, status, body] of [
    [undefined, 202, waiting], [digest, 200, waiting], [digest, 202, ticket],
    [digest, 202, { ...waiting, status: 'failed' }],
    [digest, 202, { ...waiting, retry_after_ms: 0 }], [digest, 202, { ...waiting, retry_after_ms: 2.5 }],
  ]) {
    const send = t.mock.method(globalThis, 'fetch', async () => Response.json(body, { status }))
    const result = previewTicket('session', 'shop', 'build', pin, new AbortController().signal, assert.fail)
    await assert.rejects(result, /Preview unavailable/)
    assert.equal(send.mock.callCount(), 1)
    send.mock.restore()
  }
  const send = t.mock.method(globalThis, 'fetch', async () => Response.json(ticket))
  assert.deepEqual(await previewTicket('session', 'shop', 'task', undefined,
    new AbortController().signal, assert.fail), ticket)
  assert.equal(send.mock.calls[0].arguments[0], '/api/hub/projects/shop/preview/live/task/ticket')
  assert.equal(send.mock.calls[0].arguments[1].body, '{}')
})

test('one deadline bounds the entire wake even across successful 202 responses', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  t.mock.method(AbortSignal, 'timeout', ms => {
    const controller = new AbortController()
    setTimeout(() => controller.abort(), ms)
    return controller.signal
  })
  const send = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ ...waiting, retry_after_ms: 60_000 }, { status: 202 }))
  const result = previewTicket('session', 'shop', 'b2', digest, new AbortController().signal, () => {})
  await flush()
  t.mock.timers.tick(60_000)
  await flush()
  t.mock.timers.tick(30_000)
  await assert.rejects(result, /still starting/)
  assert.equal(send.mock.callCount(), 2)
})

test('Historical task versions keep their original scope', () => {
  const old = 'ws_' + 'a'.repeat(32)
  for (const prefix of ['#/tasks/', '#/projects/workstreams/']) {
    const target = route(prefix + old + '?v=3')
    assert.equal(target.legacy, old)
    assert.equal(target.pid, undefined)
    assert.deepEqual([...target.params], [['v', '3']])
    assert.equal(route(prefix + old + '?v=3&candidate=build4'), undefined)
    assert.equal(route(prefix + old + '?v=3&v=4'), undefined)
  }
  assert.equal(route('#/p/acme/tasks/' + old + '?v=3'), undefined)
})

test('Environment and candidate links stay scoped to their collections', () => {
  const path = query(link('acme', 'services', 'api'), { env: 'base', view: 'list', detail: 'full' })
  assert.equal(route(path).params.get('env'), 'base')
  assert.equal(api({ id: 'acme' }, 'services', 'base'), '/projects/acme/services?environment_id=base')
  assert.equal(route('#/p/acme/tasks/t?candidate=build2').params.get('candidate'), 'build2')
  for (const suffix of ['tasks/t?env=prod', 'incidents/i?candidate=c', 'deployments/d?candidate=c',
    'services/s?env=a&env=b', 'tasks/t?version=0', 'tasks/t?review=bad/path', 'tasks/../services',
    'services?detail=full', 'settings?env=prod', 'tasks/t?candidate=c?candidate=d']) {
    assert.equal(route('#/p/acme/' + suffix), undefined, suffix)
  }
})

test('Only pending review links for the same project, target, decision and version can open', () => {
  for (const [kind, section] of [['task', 'tasks'], ['deployment', 'deployments'], ['compensation', 'incidents']]) {
    const href = link('acme', section, 'record')
    const review = { kind, href, project_id: 'acme', target_id: 'record', id: 'r', version: 3, status: 'pending' }
    const valid = route(reviewLink(review))
    assert.equal(valid.params.get('version'), '3')
    assert.equal(valid.params.get('review'), 'r')
    for (const change of [{ project_id: 'other' }, { target_id: 'other' }, { status: 'approved' },
      { version: -1 }, { href: href + '?version=2' }, { href: href + '?review=other' },
      { href: '#/p/acme/services/record' }, { href: 'https://other.invalid/' }]) {
      assert.equal(reviewLink({ ...review, ...change }), undefined)
    }
  }
})
