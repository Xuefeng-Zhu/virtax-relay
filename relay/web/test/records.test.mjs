import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { build, createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { default: Records } = await vite.ssrLoadModule('/src/Records.tsx')
const html = renderToStaticMarkup(createElement(Records))
const files = Array.from(html.matchAll(/href="\/archive\/([^"]+)"/g), (match) => match[1])
const raw = (file) => readFileSync(new URL('../../' + file, import.meta.url))
const trial = (file) => JSON.parse(raw('results/' + file + '.json'))

test('Evidence separates real Virtax and local records with keyboard-accessible details and files', () => {
  assert.match(html, /<h1>Evidence<\/h1>/)
  assert.match(html, /aria-label="Filter records"/)
  assert.match(html, /aria-pressed="true">All</)
  for (const origin of ['Native', 'Local']) {
    assert.ok(html.includes('aria-pressed="false">' + origin + '<'))
    assert.equal(html.split('data-origin="' + origin + '"').length - 1, 4)
  }
  const rows = Array.from(html.matchAll(/<article [\s\S]*?<\/article>/g), ([row]) => row)
  assert.equal(rows.length, 8)
  for (const row of rows) {
    const [, name] = row.match(/<article [^>]*aria-label="([^"]+)"/)
    const [, id] = row.match(/aria-expanded="false" aria-controls="rec-(\w+)"/)
    assert.ok(row.includes('id="rec-' + id + '"'))
    assert.ok(row.includes('aria-label="' + name + ' details"'))
    assert.ok(row.includes('aria-label="Download raw log for ' + name + '"'))
    assert.ok(row.includes('aria-label="Download verifier for ' + name + '"'))
    const script = 'scripts/verify_' + id + '.py'
    assert.ok(row.includes('python3 -I -S ' + script))
    assert.ok(row.includes('href="/archive/' + script + '" download'))
  }
  assert.match(html, /unsigned logs/)
  assert.doesNotMatch(html, /href="(?!\/archive\/)|<script|<iframe/)
})

test('the file and PID control and elapsed times agree with the original memory challenges', () => {
  const { events, artifact } = trial('agent-point/trial')
  const sample = (label) => events.find((e) => e.kind === 'sample' && e.label === label)
  const initial = sample('boundary').status
  const completed = sample('complete').status
  assert.ok(html.includes('paused at step ' + initial.seq))
  assert.ok(html.includes('At step ' + completed.seq))
  assert.ok(html.includes(artifact.passed + '/' + artifact.total + ' checks'))
  for (const role of ['wake', 'restore', 'restart']) {
    const start = events.find((e) =>
      role === 'wake' ? e.kind === 'wake_intent' : e.kind === 'copy_intent' && e.role === role,
    )
    const { status, ms } = sample(role + '_proof')
    const same = status.pipe_digest === initial.pipe_digest
    assert.equal(same, role !== 'restart')
    for (const property of ['pid', 'session_sha256', 'sha256'])
      assert.equal(status[property], initial[property])
    assert.ok(html.includes(status.pipe_digest.slice(0, 8)))
    const time = (ms - start.ms).toLocaleString('en-US', {
      minimumFractionDigits: 3,
      maximumFractionDigits: 3,
    })
    assert.ok(html.includes(time))
  }
})

test('network, recovery and accounting summaries match separate trials', () => {
  const network = trial('egress/network')
  assert.equal(network.safe_to_drain, false)
  assert.ok(html.includes('safe_to_drain=false'))
  assert.ok(html.includes(network.witness_acknowledged.witness_existing.after + ' more replies'))
  assert.ok(html.includes(trial('pair/hard').dead_to_verified_ms + ' ms after detection'))
  const aws = trial('aws/trial')
  assert.ok(html.includes(aws.checks.length + ' checks across ' + aws.steps.length + ' operations'))
  const invoice = trial('invoice/trial').cases
  assert.equal(invoice.unknown.steps.at(-1).budget.held, 1)
  assert.equal(invoice.lost_ack.steps.at(-1).receipts.length, 1)
  const ci = trial('ci/trial')
  assert.equal(ci.external_after_rewind.length, 1)
  for (const b of trial('fleet/trial').batches) assert.ok(html.includes(b.review_ms + ' ms'))
})

test('production emits only the linked allowlist, byte-for-byte, without writing a build', async () => {
  const { output } = await build({
    logLevel: 'error',
    build: { write: false, rolldownOptions: { input: 'src/Records.tsx' } },
  })
  const assets = output.filter((item) => item.fileName.startsWith('archive/'))
  assert.equal(files.length, 34)
  assert.equal(new Set(files).size, files.length)
  assert.deepEqual(assets.map((a) => a.fileName).sort(), files.map((p) => 'archive/' + p).sort())
  for (const file of files) {
    assert.match(file, /^(scripts\/verify_\w+\.py|results\/[a-z-]+\/[a-z0-9-]+\.(jsonl?|diff|py))$/)
    const asset = assets.find((a) => a.fileName === 'archive/' + file)
    assert.deepEqual(Buffer.from(asset.source), raw(file))
  }
})

test('development serves matching reads only and cannot fetch project files by path', () => {
  let serve
  const plugin = vite.config.plugins.find((p) => p.name === 'relay-offline-evidence')
  plugin.configureServer({
    middlewares: {
      use: (fn) => {
        serve = fn
      },
    },
  })
  const request = (url, method = 'GET') => {
    const headers = {}
    let body
    serve(
      { url, method },
      {
        setHeader(name, value) {
          headers[name] = value
        },
        end(data) {
          body = data
        },
      },
      () => {
        body = 'unhandled'
      },
    )
    return { body, headers }
  }
  for (const file of files) {
    const { body, headers } = request('/archive/' + file + '?v=1')
    assert.deepEqual(body, raw(file))
    assert.equal(headers['X-Content-Type-Options'], 'nosniff')
  }
  for (const path of [
    '../.env',
    'scripts/ci_trial.py',
    '%2e%2e/server/app.py',
    'results/local.json',
  ]) {
    assert.equal(request('/archive/' + path).body, 'unhandled')
  }
  assert.equal(request('/archive/' + files[0], 'POST').body, 'unhandled')
})
