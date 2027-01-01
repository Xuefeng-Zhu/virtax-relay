// Playwright CLI run-code entry point. Run against the local emulator only.
async (page) => {
  if (!/^http:\/\/127\.0\.0\.1:8741\//.test(page.url())) throw Error('Expected Relay on loopback')
  const started_at = new Date().toISOString()
  const checks = []
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('console', (e) => {
    if (e.type() === 'error') errors.push(e.text())
  })
  const check = (label, ok) => {
    if (!ok) throw Error(label)
    checks.push(label)
  }
  const button = (name, parent = page) => parent.getByRole('button', { name, exact: true })
  const click = async (name) => button(name).click({ timeout: 4500 })
  const seen = async (text) =>
    page.getByText(text, { exact: true }).first().waitFor({ timeout: 5500 })
  const dialog = page.getByRole('dialog')
  const confirm = async (name) => button(name, dialog).click({ timeout: 4500 })
  const layout = async (width, height, stage) => {
    await page.setViewportSize({ width, height })
    await page.evaluate(() => document.fonts.ready)
    check(
      stage + ' fits ' + width + 'px',
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    )
  }
  await seen('Local emulator')
  await layout(1440, 1040, 'Run overview')
  await click('New run')
  await confirm('Start run')
  await button('0 checkpoints').waitFor({ timeout: 8000 })
  await click('Checkpoint')
  await confirm('Capture checkpoint')
  await button('1 checkpoint').waitFor()
  await click('Fork')
  await dialog.getByLabel('Branch name').fill('candidate')
  await confirm('Fork from checkpoint')
  await button('candidate 3/8').waitFor()
  await click('Apply patch')
  await dialog.getByLabel('Parser strategy').selectOption('robust')
  await confirm('Apply patch')
  await button('candidate 8/8').waitFor()
  check('Parent stayed separate', await button('main 3/8').isVisible())
  const testTab = page.getByRole('tab', { name: 'Tests 8/8', exact: true })
  const patchTab = page.getByRole('tab', { name: 'Patch', exact: true })
  await testTab.focus()
  await page.keyboard.press('ArrowRight')
  await page.getByRole('tabpanel', { name: 'Patch', exact: true }).waitFor()
  check('Hiding the test filter keeps keyboard focus on Patch',
    await patchTab.evaluate((node) => document.activeElement === node))
  check('Real patch', (await page.locator('pre').innerText()).includes('+    while position'))
  await page.getByRole('tab', { name: 'Machine', exact: true }).click()
  await click('Verify state')
  await seen('State verified')
  await click('Send mock report')
  await dialog.getByLabel('Delivery scenario').selectOption('lost_ack')
  await confirm('Send mock report')
  await seen('1 / 2 spent')
  await click('Send mock report')
  await confirm('Send mock report')
  await seen('Receipt reused')
  check('Single charge after retry', await page.getByText('1 / 2 spent').isVisible())
  const machineEvidence = async () =>
    page
      .locator('.machine dl > div')
      .evaluateAll((rows) =>
        rows
          .filter((r) => /Machine ID|Memory marker|Progress|File SHA/.test(r.innerText))
          .map((r) => r.querySelector('dd').textContent),
      )
  const beforeSleep = await machineEvidence()
  await click('Hibernate')
  await confirm('Hibernate branch')
  await button('Wake branch').waitFor()
  check(
    'Sleeping branch blocks edits and reports',
    (await button('Apply patch').isDisabled()) && (await button('Send mock report').isDisabled()),
  )
  await page.reload()
  await button('Wake branch').waitFor()
  check('Hibernation persisted on reload', await button('candidate asleep').isVisible())
  await page.getByRole('tab', { name: 'Machine', exact: true }).click()
  await seen('No worker assigned')
  await layout(320, 740, 'Sleeping branch')
  await layout(1280, 980, 'Sleeping branch')
  await page.getByRole('switch').click()
  await seen('v2')
  await layout(390, 844, 'Revoked policy')
  await click('Wake branch')
  await confirm('Wake branch')
  await seen('Last wake · Same machine verified')
  const afterWake = await machineEvidence()
  check(
    'Wake preserves ID, marker, progress and hash',
    beforeSleep.length === 4 && beforeSleep.every((v, i) => v && afterWake[i] === v),
  )
  check(
    'Revocation while asleep recorded at wake',
    await page
      .getByText('Policy v2 · Reports revoked · 1/2 spent · 0 held · 1 receipt')
      .isVisible(),
  )
  await click('Wake evidence')
  await dialog.getByText('Request and evidence').click()
  check(
    'Wake includes current authority',
    (await dialog.locator('pre').innerText()).includes('"allowed": false'),
  )
  await confirm('Close')
  await click('Restore')
  await confirm('Restore branch')
  await seen('Gen 2')
  await seen('Simulated restore · CP 01 · State matched')
  check(
    'Restored authority from operation',
    await page
      .getByText('Policy v2 · Reports revoked · 1/2 spent · 0 held · 1 receipt', { exact: true })
      .isVisible(),
  )
  await click('View evidence')
  await dialog.getByText('Request and evidence').click()
  check(
    'Receipt count recorded',
    (await dialog.locator('pre').innerText()).includes('"receipt_count": 1'),
  )
  await confirm('Close')
  check('Original tests restored', await button('candidate 3/8').isVisible())
  check('Policy survived restore', !(await page.getByRole('switch').isChecked()))
  await click('Send mock report')
  await dialog.getByLabel('Report key').fill('second')
  await confirm('Send mock report')
  await seen('Report permission revoked · policy v2')
  check('Denial preserved spend', await page.getByText('1 / 2 spent').isVisible())
  await click('Apply patch')
  await confirm('Apply patch')
  await button('candidate 8/8').waitFor()
  await page.getByRole('tab', { name: 'Tests 8/8', exact: true }).click()
  await click('Select result')
  await confirm('Select result')
  const download = page.getByRole('link', { name: 'Download result' })
  await download.waitFor()
  await page.reload()
  await download.waitFor()
  check('Selection persisted', await page.getByText(/Selected candidate · Gen 2/).isVisible())
  const [file] = await Promise.all([page.waitForEvent('download'), download.click()])
  check('Download', file.suggestedFilename() === 'duration.py')
  await layout(320, 740, 'Selected result')
  await layout(768, 1024, 'Selected result')
  await layout(1280, 920, 'Selected result')
  await page.getByRole('switch').click()
  await seen('v3')
  check(
    'Policy change leaves restore observation intact',
    await page.getByText(/Policy v2 · Reports revoked/).isVisible(),
  )
  await click('Send mock report')
  await dialog.getByLabel('Delivery scenario').selectOption('unknown')
  await confirm('Send mock report')
  await seen('1 held · manual review')
  await click('Effect receipts')
  check('Review visible in ledger', await dialog.getByText(/Review required/).isVisible())
  await confirm('Close')
  // Simulate a stale client replaying the generation 1 restore with a fresh key.
  const runUrl = page.url().replace('/#', '/api/runs/')
  const snapshot = await (await page.request.get(runUrl)).json()
  const original = snapshot.operations.find((op) => op.kind === 'restore')
  const stale = await page.request.post(runUrl + '/operations', {
    headers: { 'Idempotency-Key': 'stale-' + original.id },
    data: { kind: 'restore', ...original.params },
  })
  check('Stale restore intent recorded', stale.status() === 202)
  const rejected = await stale.json()
  await page.reload()
  await seen('Simulated restore · CP 01 · Restore denied')
  check(
    'Denied attempt replaces old success',
    (await page.locator('.rewind[data-matched="false"]').isVisible()) &&
      (await page.getByText(/State matched/).count()) === 0,
  )
  await click('View evidence')
  check(
    'Evidence opens latest attempt',
    await dialog.getByText(rejected.id, { exact: true }).isVisible(),
  )
  await confirm('Close')
  check(errors.length ? errors.join(' / ') : 'No browser errors', !errors.length)
  return {
    run: page.url(),
    provider: 'emulator',
    browser: page.context().browser()?.version(),
    started_at,
    ended_at: new Date().toISOString(),
    checks,
  }
}
