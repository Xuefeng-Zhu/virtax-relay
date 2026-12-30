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
const { extension, Enrollment } = await vite.ssrLoadModule('/src/FleetLinks.tsx')
const { Comparison } = await vite.ssrLoadModule('/src/NativeRecords.tsx')
const { connectors, singleBase } = await vite.ssrLoadModule('/src/links.ts')

test('only named links and complete native run IDs route to a job', () => {
  const id = 'run_' + '4'.repeat(32)
  assert.deepEqual(extension('#/fleet/pair/' + id), { page: 'fleet', target: 'pair', run: id })
  assert.equal(extension('#/evidence/priority').page, 'evidence')
  for (const bad of [
    'fleet/pair',
    'compute/unknown',
    'fleet/pair/' + id + '/more',
    'fleet/priority/' + id.slice(1),
    'fleet/single/' + id,
    'evidence/pair/' + id,
    'compute/pair?launch=1',
  ])
    assert.equal(extension('#/' + bad), undefined)
})

test('no owner opt-in means no native dispatch or direct owner links', () => {
  assert.deepEqual(connectors(), [])
  assert.equal(singleBase(), '')
  const off = { enabled: false }
  const page = renderToStaticMarkup(
    createElement(Enrollment, { links: { enabled: [], pair: off, priority: off } }),
  )
  assert.equal(page.split('Not enabled').length - 1, 3)
  assert.doesNotMatch(page, /href="\/connect|Allow native|Run recovery job|Run Intermission/)
  for (const name of ['single', 'priority', 'pair']) assert.ok(page.includes('#/evidence/' + name))
})

test('Intermission comparisons reflect the measured trials and include standby time', () => {
  const trials = [1, 2, 3].flatMap(
    (n) =>
      JSON.parse(
        readFileSync(
          new URL('../../results/intermission-window/batch' + n + '/summary.json', import.meta.url),
        ),
      ).arms,
  )
  const html = renderToStaticMarkup(createElement(Comparison, { trials }))
  assert.match(html, /404.4 ms to first result/)
  assert.match(html, /436.0 ms slowest result/)
  assert.match(html, /16.15 s median/)
  assert.match(html, /12\/12 within 500 ms/)
  assert.match(html, /starts its urgent guest cold/)
  assert.match(html, /760.1 ms/)
  assert.match(html, /402.9 ms/)
  assert.match(html, /771.7 ms/)
})
