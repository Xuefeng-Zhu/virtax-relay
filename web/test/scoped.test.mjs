import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
})
after(() => vite.close())
const model = await vite.ssrLoadModule('/src/model.ts')
const { Inspector, Result, Sidebar } = await vite.ssrLoadModule('/src/Panels.tsx')
const { Dialogs } = await vite.ssrLoadModule('/src/Dialogs.tsx')
const token = 'fixture-token-only'
const id = 'run_' + 'a'.repeat(32)
const intent = {
  key: 'fixture-key',
  provider: 'emulator',
  path: '/' + id + '/operations',
  data: { kind: 'mutate', expression: 'minutes * 125' },
}

test('requests attach tokens only to an explicit same-origin authorization header', async (t) => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push({ url, ...init })
    return Response.json({})
  })
  await model.api('', '')
  assert.equal(requests[0].headers.Authorization, undefined)
  await model.api('/' + id, token)
  await model.api(intent.path, token, intent)
  for (const req of requests.slice(1)) {
    assert.equal(req.headers.Authorization, 'Bearer ' + token)
    assert.ok(!req.url.includes(token))
    assert.ok(!req.body?.includes(token))
    assert.equal(req.redirect, 'error')
    assert.equal(req.mode, 'same-origin')
    assert.equal(req.cache, 'no-store')
    assert.equal(req.credentials, 'omit')
  }
  assert.equal(requests[2].headers['Idempotency-Key'], intent.key)
  assert.deepEqual(JSON.parse(requests[2].body), intent.data)
})

test('only a 401 requests sign-in and reflected tokens are suppressed', async (t) => {
  let status = 401
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: 'bad ' + token }, { status }),
  )
  await assert.rejects(model.api('', token), model.Unauthorized)
  status = 403
  await assert.rejects(
    model.api('', token),
    (error) => error instanceof model.Rejected && !error.message.includes(token),
  )
  status = 503
  await assert.rejects(
    model.api('', token),
    (error) => !(error instanceof model.Unauthorized) && !error.message.includes(token),
  )
})

test('scoped retries never touch browser storage and cannot pick up legacy requests', (t) => {
  const store = new Map()
  const reads = []
  const old = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      setItem: (k, v) => store.set(k, v),
      getItem: (k) => {
        reads.push(k)
        return store.get(k)
      },
      removeItem: (k) => store.delete(k),
    },
  })
  t.after(() => {
    if (old) Object.defineProperty(globalThis, 'sessionStorage', old)
    else delete globalThis.sessionStorage
  })
  const legacy = { ...intent, data: { kind: 'inspect' } }
  model.saveIntents([legacy], false)
  model.saveIntents([intent], true)
  model.saveIntents([], true)
  assert.deepEqual(model.unresolved(true), [])
  assert.equal(reads.length, 0)
  assert.deepEqual(model.unresolved(false), [legacy])
  model.saveIntents([], false)
  assert.equal(store.size, 0)
})

test('scoped exports and result files download with separate correct names', async (t) => {
  const urls = [],
    clicks = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(options.headers.Authorization, 'Bearer ' + token)
    urls.push(path)
    return new Response('synthetic output')
  })
  globalThis.document = {
    createElement: () => ({
      click() {
        clicks.push({ href: this.href, name: this.download })
      },
    }),
  }
  t.after(() => delete globalThis.document)
  for (const [task, artifact] of [
    ['fee', true],
    ['duration', true],
    ['fee', false],
  ]) {
    await model.downloadFile({ id, task }, artifact, token)
  }
  assert.deepEqual(urls, [
    '/api/runs/' + id + '/artifact',
    '/api/runs/' + id + '/artifact',
    '/api/runs/' + id,
  ])
  assert.deepEqual(
    clicks.map((x) => x.name),
    ['fee.py', 'duration.py', 'relay-aaaaaaaa.json'],
  )
  assert.ok(clicks.every((x) => x.href.startsWith('blob:') && !x.href.includes(token)))
})

const branch = {
  name: 'candidate',
  id: 'test-branch',
  phase: 'running',
  generation: 1,
  machine_id: 'machine',
  state: {
    strategy: 'fee:minutes * 3',
    sha256: 'a'.repeat(64),
    progress: 2,
    passed: 9,
    total: 9,
    tests: [
      { name: 'All integer inputs', input: '0..1440', expected: 1441, actual: 1441, passed: true },
    ],
  },
}
const run = {
  id,
  task: 'fee',
  branches: [branch],
  policy: { version: 1, allowed: true },
  budget: { limit: 2, held: 0, spent: 0 },
  checkpoints: [],
  resources: [],
  operations: [],
  receipts: [],
}
function render(Component, role, extra = {}) {
  return renderToStaticMarkup(
    createElement(Component, {
      run,
      role,
      listing: { provider: 'emulator', role },
      active: branch,
      ...extra,
    }),
  )
}

test('fee runs show real range evidence and role-appropriate controls', (t) => {
  globalThis.matchMedia = () => ({ matches: false })
  t.after(() => delete globalThis.matchMedia)
  const read = render(Inspector, 'read')
  assert.match(read, /Minutes/)
  assert.match(read, /1,441 passed/)
  assert.match(read, /Fees in cents/)
  assert.doesNotMatch(read, /Apply patch|milliseconds/)
  assert.match(render(Inspector, 'agent'), /Apply patch/)
  assert.doesNotMatch(render(Sidebar, 'agent'), /Send mock report/)
  assert.match(render(Sidebar, 'operator'), /Send mock report/)
  assert.equal(render(Result, 'agent'), '')
  assert.match(render(Result, 'operator'), /Select result/)
  const selected = { ...run, selected: { branch_id: branch.id } }
  assert.match(render(Result, 'read', { run: selected }), /<button.*Download result/)
  assert.doesNotMatch(render(Result, 'read', { run: selected }), /href=/)
  assert.match(
    render(Result, undefined, { run: { ...selected, task: 'duration' } }),
    /href="\/api\/runs\//,
  )
})

test('patch editor uses one bounded expression and selection uses the task filename', () => {
  const editor = render(Dialogs, 'agent', { kind: 'mutate' })
  assert.match(editor, /minutes \* 3/)
  assert.match(editor, /maxLength="160"/i)
  assert.doesNotMatch(editor, /Parser strategy/)
  assert.match(render(Dialogs, 'operator', { kind: 'select' }), /fee\.py/)
  assert.match(
    render(Dialogs, undefined, { kind: 'mutate', run: { ...run, task: 'duration' } }),
    /Parser strategy/,
  )
  assert.ok(model.feeExpression('0 if minutes <= 15 else min(1000, 125 * ((minutes + 14) // 30))'))
  for (const expression of ['', '0\n1', 'minutes ', 'é', 'x'.repeat(161)])
    assert.equal(model.feeExpression(expression), false)
})
