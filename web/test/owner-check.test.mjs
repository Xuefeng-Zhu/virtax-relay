import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { checkOwnerLink } = await vite.ssrLoadModule('/src/ownerCheck.ts')
const catalog = JSON.parse(
  readFileSync(new URL('../../results/byoc-web/web.json', import.meta.url)),
).catalog
const worker = { cpu: catalog.nodes[0].cpu, memory_mib: catalog.nodes[0].memory_mib }
const id = 'run_' + 'a'.repeat(32)

function sample(status, runStatus) {
  const pools = status ? [{ id: 'linux', generation: 3, status, nodes: catalog.nodes }] : []
  const jobs = runStatus
    ? [
        {
          id,
          status: runStatus,
          manifest: { task: 'duration', model: 'fixture' },
          placement: { pool_id: 'linux', status, generation: 1 },
        },
      ]
    : []
  const workspace = {
    tenant: 'atlas',
    role: 'owner',
    profile: 'atlas-owner',
    simulated: false,
    operator_enabled: false,
    catalog: [catalog],
    pools,
  }
  return structuredClone({ tenant: 'atlas', role: 'owner', jobs, workspace })
}

function bridge(t, respond, links = 'single') {
  globalThis.document = { documentElement: { dataset: { links } } }
  t.after(() => {
    delete globalThis.document
  })
  return t.mock.method(globalThis, 'fetch', respond)
}
const read = () => checkOwnerLink(new AbortController().signal)

test('neither the normal Fleet nor an unrelated owner link performs a request', async (t) => {
  const request = bridge(t, () => assert.fail('unexpected request'), 'pair,priority')
  assert.deepEqual(await read(), { state: 'disabled' })
  delete globalThis.document
  assert.deepEqual(await read(), { state: 'disabled' })
  assert.equal(request.mock.callCount(), 0)
})

test('a private check is a single fixed read and grants no dispatch or heartbeat', async (t) => {
  const request = bridge(t, async () => Response.json(sample()), 'pair,single')
  const before = Date.now()
  const check = await read()
  assert(check.checkedAt >= before && check.checkedAt <= Date.now())
  assert.deepEqual(check, { state: 'available', worker, checkedAt: check.checkedAt })
  assert.equal(request.mock.callCount(), 1)
  const [path, opts] = request.mock.calls[0].arguments
  assert.equal(path, '/connect/single/api/jobs')
  assert.equal(opts.method, 'GET')
  assert.deepEqual(opts.headers, { 'X-Relay-Profile': 'atlas-owner' })
  assert.equal(opts.credentials, 'omit')
  assert.equal(opts.mode, 'same-origin')
  assert.equal(opts.redirect, 'error')
  assert.equal(opts.cache, 'no-store')
  assert.equal(opts.body, undefined)
  assert(opts.signal instanceof AbortSignal)
})

test('reports pool generation and the original job without exposing the queue', async (t) => {
  let queue
  bridge(t, async () => Response.json(queue))
  for (const state of ['ready', 'disconnected', 'stale', 'unlinked']) {
    const status = state === 'unlinked' ? 'cancelled' : 'paused'
    queue = sample(state, status)
    queue.jobs[0].reason = 'private'
    const { checkedAt, ...result } = await read()
    assert.ok(checkedAt)
    assert.deepEqual(result, { state, generation: 3, worker, run: { id, status } })
  }
  queue = sample('ready')
  assert.equal((await read()).run, undefined)
})

test('refuses wrong identities, simulated hosts, unsupported workers and ambiguous runs', async (t) => {
  let queue
  bridge(t, async () => Response.json(queue))
  for (const mutate of [
    (q) => {
      q.tenant = 'cedar'
    },
    (q) => {
      q.role = 'operator'
    },
    (q) => {
      q.workspace.role = 'viewer'
    },
    (q) => {
      q.workspace.role = ['owner']
    },
    (q) => {
      q.workspace.profile = 'atlas-admin'
    },
    (q) => {
      q.workspace.simulated = true
    },
    (q) => {
      q.workspace.catalog[0].checks[2].ok = null
    },
    (q) => {
      q.workspace.catalog[0].checks[2].label = 'Control'
    },
    (q) => {
      q.workspace.catalog[0].build = 'unknown'
    },
    (q) => {
      q.workspace.catalog[0].rules = 14
    },
    (q) => {
      q.workspace.catalog[0].nodes[0].id = 'worker-1'
    },
    (q) => {
      q.workspace.catalog[0].nodes[0].cpu = -1
    },
    (q) => {
      q.workspace.catalog[0].version = 'unknown'
    },
    (q) => {
      q.workspace.pools = []
    },
    (q) => {
      q.workspace.pools[0].generation = 0
    },
    (q) => {
      q.workspace.pools[0].status = 'unknown'
    },
    (q) => {
      q.jobs.push(q.jobs[0])
    },
    (q) => {
      q.jobs[0].id = '../run'
    },
    (q) => {
      q.jobs[0].status = 'unknown'
    },
    (q) => {
      q.jobs[0].manifest.task = 'invoice'
    },
    (q) => {
      q.jobs[0].placement.pool_id = 'cluster'
    },
  ]) {
    queue = sample('ready', 'running')
    mutate(queue)
    assert.deepEqual(await read(), { state: 'invalid' }, String(mutate))
  }
})

test('denial, bad data and unavailable service never disclose response content or retry', async (t) => {
  let reply
  const request = bridge(t, async () => reply())
  const cases = [
    ['denied', () => new Response('private', { status: 401 })],
    ['denied', () => new Response('private', { status: 403 })],
    ['offline', () => new Response('private', { status: 503 })],
    [
      'offline',
      () => {
        throw Error('private')
      },
    ],
    ['invalid', () => new Response('private')],
    ['invalid', () => new Response('private', { headers: { 'Content-Type': 'application/json' } })],
    ['invalid', () => Response.json(null)],
  ]
  for (const [state, send] of cases) {
    reply = send
    assert.deepEqual(await read(), { state })
  }
  assert.equal(request.mock.callCount(), cases.length)
})

test('cancelled and timed-out checks discard even a late successful reply', async (t) => {
  const controller = new AbortController()
  const deadline = new AbortController()
  t.mock.method(AbortSignal, 'timeout', () => deadline.signal)
  const call = bridge(t, async () => {
    deadline.abort()
    return Response.json(sample('ready'))
  })
  controller.abort()
  assert.deepEqual(await checkOwnerLink(controller.signal), { state: 'offline' })
  assert.equal(call.mock.callCount(), 0)
  assert.deepEqual(await read(), { state: 'offline' })
  assert.equal(call.mock.callCount(), 1)
})

test('the diagnostic page also withholds a ready grant after a lost worker link', async (t) => {
  const queue = sample('ready', 'running')
  bridge(t, async () => Response.json(queue))
  const storage = new Map()
  globalThis.sessionStorage = {
    setItem: (key, value) => storage.set(key, value),
    getItem: (key) => storage.get(key),
    removeItem: (key) => storage.delete(key),
  }
  t.after(() => {
    delete globalThis.sessionStorage
  })
  const { rememberInterruption } = await vite.ssrLoadModule('/src/nativeGrant.ts')
  rememberInterruption(3)
  assert.equal((await read()).state, 'interrupted')
  queue.workspace.pools[0].generation++
  assert.equal((await read()).state, 'ready')
  rememberInterruption(0)
  assert.equal(storage.size, 0)
})
