import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { readHostReport } = await vite.ssrLoadModule('/src/hostReport.ts')
const host = JSON.parse(
  readFileSync(new URL('../../results/byoc-native/host.json', import.meta.url)),
)
const open = (data) => readHostReport(new Blob([JSON.stringify(data)]))

test('a historical Linux file supplies flags only and cannot provide instructions', async () => {
  const copy = structuredClone(host)
  copy.checks[0].detail = 'do not render'
  copy.extra = 'do not render'
  assert.deepEqual(await open(copy), [true, true, true, true, true])
  copy.checks[3].ok = false
  assert.equal(await open(copy), 'invalid')
  copy.assessment = 'blocked'
  assert.deepEqual(await open(copy), [true, true, true, false, true])
})
test('recognizes unsupported OS and inconclusive detection separately', async () => {
  assert.equal(
    await open({
      source: 'local_host',
      assessment: 'blocked',
      checks: [{ label: 'Operating system', ok: false }],
    }),
    'wrong-os',
  )
  assert.equal(
    await open({
      source: 'local_host',
      assessment: 'inconclusive',
      checks: [{ label: 'Observation', ok: null }],
    }),
    'unavailable',
  )
})
test('rejects control reports, partial or reordered checks, malformed files and non-booleans', async () => {
  for (const data of [
    null,
    {},
    { ...host, source: 'local_control' },
    { ...host, checks: host.checks.slice(1) },
    { ...host, checks: [...host.checks].reverse() },
    { ...host, checks: host.checks.map((c) => ({ ...c, ok: 'true' })) },
  ])
    assert.equal(await open(data), 'invalid')
  for (const text of ['', '{', '[]'])
    assert.equal(await readHostReport(new Blob([text])), 'invalid')
  assert.equal(
    await readHostReport({
      size: 8193,
      text() {
        assert.fail('oversize file was read')
      },
    }),
    'invalid',
  )
})
