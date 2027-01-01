// Opt in with RELAY_TEST_FLEET_UI=1 npm --prefix web test. Render the real form
// against changing pool lists with an in-memory sender. No server or live links.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'vite'

const host = {
  id: 'linux',
  name: 'Linux',
  status: 'ready',
  generation: 3,
  active_jobs: 0,
  nodes: [{ id: 'worker-0' }],
  capacity: 1,
  used: 0,
}
const cluster = { ...host, id: 'cluster', name: 'Cluster', generation: 1 }
const skip = process.env.RELAY_TEST_FLEET_UI !== '1' && 'Set RELAY_TEST_FLEET_UI=1 to run Chrome'

test(
  'an open form pins its grant and requires renewed native consent after changes',
  { skip },
  async (t) => {
    const { chromium } = await import('playwright')
    const source = `
    import {createElement} from 'react'
    import {flushSync} from 'react-dom'
    import {createRoot} from 'react-dom/client'
    import {QueueForm} from '/src/Fleet.tsx'
    import {Modal} from '/src/RelayDialog.tsx'
    const root = createRoot(document.querySelector('main'))
    window.sent = []
    window.show = props => flushSync(() => root.render(createElement(Modal,{title:'New job',close:()=>{}},createElement(QueueForm, {
      role: 'owner', busy: false, send: body => window.sent.push(body), ...props
    }))))
  `
    const entry = process.cwd() + '/test/queue-entry.js'
    const [{ output }] = await build({
      configFile: false,
      logLevel: 'error',
      define: { 'process.env.NODE_ENV': '"production"' },
      build: { write: false, lib: { entry, name: 'QueueTest', formats: ['iife'] } },
      plugins: [
        {
          name: 'queue-test',
          resolveId(id) {
            if (id === entry) return entry
          },
          load(id) {
            if (id === entry) return source
          },
        },
      ],
    })
    const browser = await chromium.launch({ channel: 'chrome' })
    t.after(() => browser.close())
    const page = await browser.newPage({ viewport: { width: 320, height: 740 } })
    page.setDefaultTimeout(5000)
    const errors = []
    page.on('pageerror', (error) => errors.push(error.message))
    await page.route('**/*', (route) => {
      errors.push('unexpected request')
      return route.abort()
    })
    await page.setContent('<div class="fleet clApp"><main></main></div>')
    await page.addStyleTag({ content: output.find((o) => o.fileName.endsWith('.css')).source })
    await page.addScriptTag({ content: output.find((o) => o.type === 'chunk').code })
    assert.deepEqual(errors, [])
    const show = (pools, props = {}) =>
      page.evaluate((props) => window.show(props), { pools, ...props })
    const sent = () => page.evaluate(() => window.sent)
    const target = page.getByLabel('Compute pool')
    const submit = page.getByRole('button', { name: 'Queue job' })
    const fits = () =>
      page.getByRole('dialog').evaluate((dialog) => dialog.scrollWidth <= dialog.clientWidth)
    await show([host, cluster])
    assert.equal(await target.inputValue(), '')
    assert(await submit.isDisabled())
    await show([host])
    assert(await submit.isDisabled())
    await show([host], { key: 'fresh' })
    assert.equal(await target.inputValue(), 'linux')
    assert(await submit.isEnabled())
    assert(await fits())
    await show([{ ...host, status: 'disconnected' }, cluster], { key: 'fresh' })
    assert.equal(await target.inputValue(), '')
    assert(await submit.isDisabled())
    assert(await page.getByRole('alert').isVisible())
    await target.selectOption('cluster')
    assert(!(await page.getByLabel('Title').isVisible()))
    await page.getByText('Advanced options').click()
    await page.getByLabel('Title').fill('My test')
    await page.getByLabel('Deadline in seconds').fill('300')
    assert(await fits())
    await submit.click()
    assert.deepEqual(await sent(), [
      {
        pool_id: 'cluster',
        pool_generation: 1,
        task: 'duration',
        title: 'My test',
        budget: 2,
        deadline_seconds: 300,
        model: 'fixture',
      },
    ])
    const native = (pool) => show([pool], { key: 'native', native: true })
    const consent = page.getByLabel('Confirm native job')
    await native(host)
    assert(await submit.isDisabled())
    await consent.check()
    assert(await submit.isEnabled())
    assert(await fits())
    await native({ ...host, generation: 4 })
    assert(!(await consent.isChecked()))
    assert(await submit.isDisabled())
    assert.equal(await target.inputValue(), '')
    await target.selectOption('linux')
    assert(await submit.isDisabled())
    await consent.check()
    await native({ ...host, generation: 4, active_jobs: 1 })
    assert(await submit.isDisabled())
    assert(!(await consent.isChecked()))
    assert.equal((await sent()).length, 1)
    assert.deepEqual(errors, [])
  },
)
