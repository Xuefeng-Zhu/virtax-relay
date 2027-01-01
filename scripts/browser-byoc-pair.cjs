// Only the browser owner can link, submit and release. Observation of the
// externally injected fault and automatic recovery needs no further writes.
const { chromium } = require('../web/node_modules/playwright')
const { startRecording } = require('./pair_record.cjs')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const origin = 'http://127.0.0.1:8760'
if (process.argv.length !== 3) throw Error('Provide a private output directory')
const out = path.resolve(process.argv[2])
fs.mkdirSync(out, { recursive: true, mode: 0o700 })
const file = (name) => path.join(out, name)
const journal = file('browser.json')
const record = fs.existsSync(journal)
  ? JSON.parse(fs.readFileSync(journal))
  : { checks: [], errors: [], stages: [], trail: [], requests: [] }
const save = () =>
  fs.writeFileSync(journal, JSON.stringify(record, null, 2) + '\n', { mode: 0o600 })
const check = (label, pass) => {
  assert(pass, label)
  if (!record.checks.includes(label)) record.checks.push(label)
  save()
}
function observe(s) {
  if (record.stages.at(-1) === s.stage) return
  if (s.run_id) {
    if (record.run_id) assert.equal(record.run_id, s.run_id)
    record.run_id = s.run_id
  }
  record.stages.push(s.stage)
  record.trail.push({
    kind: s.stage,
    ns: Number(process.hrtime.bigint()),
    generation: s.generation,
    worker: s.worker,
  })
  if (s.stage === 'armed') record.armed = { source: s.source, points: s.points }
  if (s.stage === 'rejoined') {
    for (const key of [
      'source',
      'restored',
      'final',
      'points',
      'chosen',
      'generation',
      'worker',
      'safe_to_drain',
    ])
      record[key] = s[key]
  }
  save()
  console.log(s.stage)
}
async function trial(page) {
  let state
  page.on('pageerror', (err) => {
    record.errors.push(err.message)
    save()
  })
  await page.route('**/*', (r) => {
    const u = new URL(r.request().url())
    if (
      u.origin === origin &&
      ['/', '/api/state', '/api/link', '/api/run', '/api/release'].includes(u.pathname)
    )
      return r.fallback()
    record.errors.push('Non-trial request blocked')
    return r.abort()
  })
  page.on('request', (r) => {
    if (r.method() !== 'POST') return
    record.requests.push(new URL(r.url()).pathname)
    save()
  })
  page.on('response', async (r) => {
    const url = new URL(r.url())
    if (url.origin !== origin || !url.pathname.startsWith('/api/') || !r.ok()) return
    try {
      const s = await r.json()
      observe(s)
      state = s
    } catch (err) {
      record.errors.push('Observation failed: ' + err.message)
      save()
    }
  })
  const wait = async (kinds, seconds = 30) => {
    const end = performance.now() + seconds * 1000
    while (performance.now() < end) {
      if (record.errors.length) throw Error('Unexpected browser error')
      if (state?.stage === 'blocked') throw Error('Controller requires review')
      if (
        state &&
        kinds.split(' ').includes(state.stage) &&
        (await page.locator('html[data-stage="' + state.stage + '"]').count())
      )
        return state
      await page.waitForTimeout(150)
    }
    throw Error('Expected ' + kinds + ', last stage ' + (state?.stage || 'disconnected'))
  }
  const capture = async (name) => {
    await page.evaluate(() => document.fonts.ready)
    check(
      name + ' fits viewport',
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    )
    await page.screenshot({ path: file(name + '.png'), animations: 'disabled' })
  }
  const press = async (locator) => {
    await locator.scrollIntoViewIfNeeded({ timeout: 12000 })
    const target = await locator.boundingBox()
    if (target) {
      await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 9 })
    }
    await locator.hover({ timeout: 12000 })
    await page.waitForTimeout(500)
    await locator.click({ timeout: 12000 })
    await page.waitForTimeout(950)
  }
  const btn = (name) => page.getByRole('button', { name, exact: true })
  async function act(name, route) {
    assert(
      !record.requests.includes(route),
      'Previous ' + route + ' request exists. Inspect the original state.',
    )
    await press(btn(name))
  }
  await page.goto(origin)
  const first = await wait(
    'inventory linked queued running capturing armed dead fenced restoring verified complete rejoined releasing released',
    45,
  )
  check(
    'Two dedicated Virtax workers',
    first.version === '0.1.25' &&
      first.nodes.length === 2 &&
      ['worker-1', 'worker-0'].every((id) => first.nodes.some((w) => w.id === id)),
  )
  if (first.stage === 'inventory') {
    await page.waitForTimeout(1650)
    check('Dispatch disabled before consent', await btn('Link workers').isDisabled())
    for (const id of ['worker-1', 'worker-0']) await press(page.getByLabel('Select ' + id))
    check('Selecting both workers still requires consent', await btn('Link workers').isDisabled())
    await press(page.getByLabel('Allow recovery trial'))
    await page.waitForTimeout(1100)
    await capture('01-consent')
    await act('Link workers', '/api/link')
    await wait('linked')
  }
  if (state.stage === 'linked') {
    check(
      'Both enrolled workers alive',
      state.nodes.every((w) => w.health === 'alive'),
    )
    await capture('02-linked')
    await page.waitForTimeout(2050)
    await act('Run task', '/api/run')
    await page.mouse.move(104, 460, { steps: 12 })
  }
  if (!record.armed || state.stage === 'armed') {
    const armed = await wait('armed', 175)
    check(
      'Newer ready Point and subsequent edit',
      armed.generation === 1 &&
        armed.worker === 'worker-1' &&
        armed.points.length === 2 &&
        armed.points.every((p) => p.ready) &&
        armed.source.progress === 3 &&
        armed.points[1].progress === 2 &&
        armed.points[0].progress === 1,
    )
    await capture('03-armed')
  }
  if (!record.stages.includes('rejoined')) {
    await wait('complete rejoined', 195)
    if (state.stage === 'complete') await capture('04-complete')
    const done = await wait('rejoined', 220)
    const [older, latest] = done.points
    check(
      'Latest shared Point selected',
      latest.id === done.chosen &&
        latest.id === record.armed.points[1].id &&
        latest.ready &&
        older.id !== done.chosen,
    )
    check(
      'Same run on alternate VM',
      done.run_id === record.run_id &&
        done.generation === 2 &&
        done.worker === 'worker-0' &&
        done.source.machine_id === record.armed.source.machine_id &&
        done.source.machine_id !== done.restored.machine_id &&
        done.final.machine_id === done.restored.machine_id,
    )
    check(
      'Point marker and file recovered',
      ['progress', 'sha256', 'marker', 'passed', 'total'].every(
        (k) => done.restored[k] === latest[k],
      ) && done.restored.marker === done.source.marker,
    )
    check(
      'One edit rewound',
      done.source.progress - done.restored.progress === 1 &&
        done.restored.sha256 !== done.source.sha256 &&
        done.restored.passed === 6,
    )
    check(
      'Replay reached matching 8/8 result',
      done.final.progress === done.source.progress &&
        done.final.sha256 === done.source.sha256 &&
        done.final.marker === done.source.marker &&
        done.final.passed === 8 &&
        done.final.total === 8,
    )
    check('No automatic drain claim', done.safe_to_drain === false)
    await page.getByText('Point state matched', { exact: true }).waitFor()
    check(
      'Dead and fence events precede verification',
      ['dead', 'fenced', 'verified', 'complete', 'rejoined'].reduce((index, kind) => {
        const at = done.events.findIndex((e) => e.kind === kind)
        return index === null || at <= index ? null : at
      }, -1) !== null,
    )
    await capture('05-rejoined')
    await page.waitForTimeout(4000)
  }
  if (state.stage === 'rejoined') await act('Release resources', '/api/release')
  const released = await wait('released', 165)
  check(
    'Released inventory empty',
    ['machines', 'points', 'writable', 'frozen'].every((name) => released.inventory?.[name] === 0),
  )
  await capture('06-released')
  await page.waitForTimeout(4000)
  check(
    'No browser recovery or duplicate write',
    record.requests.join(',') === '/api/link,/api/run,/api/release',
  )
  check('No browser errors', !record.errors.length)
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome' })
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
  let recorder
  try {
    recorder = await startRecording(page, out)
    await trial(page)
  } catch (error) {
    save()
    await page.screenshot({ path: file('failure.png') })
    throw error
  } finally {
    try {
      await recorder?.stop()
    } finally {
      await browser.close()
    }
  }
})().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
