// Inject HTTP faults into one Chrome tab on the emulator. No server hooks.
async (page) => {
  const base = 'http://127.0.0.1:8741'
  const endpoint = base + '/api/runs'
  if (
    !page.url().startsWith(base + '/') ||
    (await (await page.request.get(endpoint)).json()).provider !== 'emulator'
  )
    throw Error('Expected local emulator')
  const started_at = new Date().toISOString()
  const checks = []
  const check = (name, ok) => {
    if (!ok) throw Error(name)
    checks.push(name)
  }
  const button = (name, scope = page) => scope.getByRole('button', { name, exact: true }).first()
  const dialog = page.getByRole('dialog')
  const click = async (name, scope) => button(name, scope).click({ timeout: 5000 })
  const start = async () => {
    await click('New run')
    await click('Start run', dialog)
  }
  const starts = []
  const intercept = async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    const response = await route.fetch()
    const op = await response.json()
    starts.push({ key: route.request().headers()['idempotency-key'], id: op.run_id })
    // Drop one acknowledgement after FastAPI has durably accepted it.
    if (starts.length === 1)
      return route.fulfill({ status: 503, json: { detail: 'Injected acknowledgement loss' } })
    return route.fulfill({ response })
  }
  await page.route(endpoint, intercept)
  try {
    await start()
    await button('Retry').waitFor()
    await page.reload()
    await button('Retry').waitFor()
    check('Ambiguous start survives reload without automatic replay', starts.length === 1)
    await click('Retry')
    await page.waitForURL(base + '/#' + starts[0].id)
    await button('0 checkpoints').waitFor()
    check(
      'Explicit retry gets the original run with the same key',
      starts.length === 2 && starts[0].key === starts[1].key && starts[0].id === starts[1].id,
    )
    await start()
    await page.waitForURL((url) => url.hash && url.hash !== '#' + starts[0].id)
    await button('0 checkpoints').waitFor()
    check(
      'An identical new start has a fresh key and run',
      starts.length === 3 && starts[2].key !== starts[0].key && starts[2].id !== starts[0].id,
    )
  } finally {
    await page.unroute(endpoint, intercept)
  }
  await click('Checkpoint')
  await click('Capture checkpoint', dialog)
  await button('1 checkpoint').waitFor()
  const runUrl = endpoint + '/' + starts[2].id
  let delayFork = true
  const project = async (route) => {
    const response = await route.fetch()
    const run = await response.json()
    const fork = run.operations.find((o) => o.kind === 'fork')
    if (delayFork && fork) {
      run.branches = run.branches.filter((b) => b.name === 'main')
      Object.assign(fork, { status: 'running', elapsed_ms: null, result: null })
      return route.fulfill({ response, json: run })
    }
    return route.fulfill({ response })
  }
  await page.route(runUrl, project)
  try {
    await click('Fork')
    await dialog.getByLabel('Branch name').fill('delayed')
    await click('Fork from checkpoint', dialog)
    const pending = page.locator('.event.running').filter({ hasText: 'Fork' })
    await pending.waitFor()
    await page.getByRole('switch').click()
    await page.getByText('v2', { exact: true }).waitFor()
    check(
      'A policy change can complete during a pending fork',
      !(await page.getByRole('switch').isChecked()),
    )
    await pending.click()
    await dialog.getByText('running', { exact: true }).waitFor()
    delayFork = false
    await dialog.getByText('succeeded', { exact: true }).waitFor({ timeout: 5000 })
    check(
      'Open operation details refresh to the terminal state',
      !(await dialog.getByText('Pending', { exact: true }).count()),
    )
    await click('Close', dialog)
    check(
      'Policy update preserves fork focus',
      (await button('delayed 3/8').getAttribute('aria-pressed')) === 'true',
    )
  } finally {
    await page.unroute(runUrl, project)
  }

  // Hold an older poll across a manual refresh with the same number of operations.
  let release
  const gate = new Promise((resolve) => {
    release = resolve
  })
  let reached
  const captured = new Promise((resolve) => {
    reached = resolve
  })
  let first = true
  const hold = async (route) => {
    if (!first) return route.continue()
    first = false
    const response = await route.fetch()
    const run = await response.json()
    run.policy = { version: 999, allowed: true }
    reached()
    await gate
    await route.fulfill({ response, json: run })
  }
  await page.route(runUrl, hold)
  try {
    await captured
    const refresh = page.waitForResponse(runUrl)
    await page.locator('.runSwitch').click()
    await refresh
    await click('Close', dialog)
    const late = page.waitForResponse(runUrl)
    release()
    await late
    await page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    )
    check(
      'A late snapshot cannot overwrite the refreshed policy',
      !(await page.getByRole('switch').isChecked()) &&
        (await page.getByText('v2', { exact: true }).isVisible()),
    )
  } finally {
    release()
    await page.unroute(runUrl, hold)
  }
  return {
    run: page.url(),
    provider: 'emulator',
    faults: 'Playwright response injection',
    browser: page.context().browser()?.version(),
    started_at,
    ended_at: new Date().toISOString(),
    checks,
  }
}
