"""Opt-in Chrome walkthrough of the real owner bridge with an emulated worker.

Build web/dist first, then run RELAY_TEST_FLEET_UI=1 ./demo --test tests/test_owner_onboarding_ui.py.
No AWS, SSH, provider credentials or external workloads.
"""

import hashlib
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from test_web_pool import lab as lab

from scripts import byoc_web, compute_check, fleet_links
from server import web_pool
from server.app import application
from server.local import ROOT, postgres
from server.receiver import running

pytestmark = pytest.mark.skipif(os.getenv("RELAY_TEST_FLEET_UI") != "1", reason="optional Chrome checks")


@contextmanager
def serving(app, listener):
    server = uvicorn.Server(
        uvicorn.Config(app, access_log=False, log_level="warning", proxy_headers=False, ws="none")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 8
        while thread.is_alive() and not server.started and time.monotonic() < until:
            time.sleep(0.03)
        assert server.started
        yield
    finally:
        server.should_exit = True
        thread.join(8)
        assert not thread.is_alive()


@pytest.mark.parametrize("interrupt", [False, True], ids=["healthy", "lost-link"])
def test_single_worker_onboarding_in_chrome(lab, monkeypatch, tmp_path, interrupt):
    _, trial, _ = lab
    for key in ("VIRTAX_API", "VIRTAX_API_KEY", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE"):
        monkeypatch.delenv(key, raising=False)
    # The SDK double normally supplies one placeholder check. Only borrow the
    # eight checks' shape, never a recorded job, grant, or result.
    catalog = json.loads((ROOT / "results/byoc-web/web.json").read_bytes())["catalog"]
    compute_check.cluster_report.return_value[0][:] = catalog["checks"]
    if not interrupt:
        monkeypatch.setattr(web_pool, "OBSERVE_SECONDS", 0)
    else:
        # Force the real worker check to reject the first reauthorization.
        apply = trial.link.adapter.apply.side_effect

        def wrong_worker_once(kind, oid, args, **kwargs):
            result = apply(kind, oid, args, **kwargs)
            if kind == "inspect" and oid.startswith("verify-"):
                trial.link.adapter.apply.side_effect = apply
                return dict(result, worker_id="worker-1")
            return result

        trial.link.adapter.apply.side_effect = wrong_worker_once
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="relay-owner-") as directory:
        home = Path(directory).resolve()
        link = home / "worker.sock"
        monkeypatch.setattr(byoc_web, "LINK", link)
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as worker,
            socket.socket() as listener,
            postgres(home / "db") as url,
            running(home / "receiver", url),
        ):
            worker.bind(str(link))
            link.chmod(0o600)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            local = application(url, fleet=True, ci_folder=home / "receiver")
            gateway = fleet_links.application(local, port, ["single"])
            with serving(web_pool.application(trial), worker), serving(gateway, listener):
                download = home / "duration.py"
                args = ["node", "-e", BROWSER, str(port), str(download)]
                if interrupt:
                    args.extend([str(link), str(tmp_path)])
                subprocess.run(args, cwd=ROOT, timeout=120 if interrupt else 65, check=True)
                downloaded_hash = hashlib.sha256(download.read_bytes()).hexdigest()

    if interrupt:
        events = {e["kind"]: e for e in trial.link.trail}
        for phase in ("silent", "stale", "reconnected"):
            assert events[phase]["dispatches"] == 1
        assert events["silent"]["permitted"] is events["stale"]["permitted"] is False
        assert events["reconnected"]["generation"] == 2
        assert trial.saved["witness"]["state"] == trial.saved["first"]["branches"][0]["state"]
    reviewed = trial.saved["reviewed"]
    assert len(reviewed["checkpoints"]) == 3
    branches = {b["name"]: b for b in reviewed["branches"]}
    assert {name: b["state"]["passed"] for name, b in branches.items()} == {
        "main": 3, "candidate-a": 6, "candidate-b": 8,
    }
    assert trial.saved["selected"]["selected"]["sha256"] == branches["candidate-b"]["state"]["sha256"]
    assert downloaded_hash == trial.saved["selected"]["selected"]["sha256"]
    operations = [call.args[0] for call in trial.link.adapter.apply.call_args_list]
    assert operations.count("start") == 1 and operations.count("fork") == 2
    assert trial.saved["cancelled"] and trial.pool()["status"] == "unlinked"
    assert all(item["destroyed"] for item in trial.read()["resources"])


BROWSER = r"""
const { chromium } = require('./web/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const [socket, shots] = process.argv.slice(3)
const origin = 'http://127.0.0.1:' + process.argv[1]
const prefix = '/connect/single'
async function run() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
  page.setDefaultTimeout(15000)
  const errors = [], calls = []
  page.on('pageerror', e => errors.push(e.name))
  let cut = false, offlineReads = 0
  page.on('response', r => {
    if (cut && r.status() === 503 && r.url().startsWith(origin+prefix+'/api/')) offlineReads++
    else if (r.status() >= 400) errors.push(r.status())
  })
  await page.route('**/*', route => {
    const req = route.request(), u = new URL(req.url())
    if (u.origin !== origin) { errors.push('unexpected origin'); return route.abort() }
    if (u.pathname.startsWith(prefix+'/api/')) calls.push(req.method()+' '+u.pathname)
    return route.continue()
  })
  const button = (name, scope=page) => scope.getByRole('button', { name, exact: true })
  const link = name => page.getByRole('link', { name, exact: true })
  const authorize = async name => {
    const start = calls.length
    const [heartbeat] = await Promise.all([
      page.waitForResponse(origin + prefix + '/api/link/pulse'),
      button(name).click(),
    ])
    assert(heartbeat.ok())
    const request = heartbeat.request()
    assert.equal(request.method(), 'POST')
    assert.deepEqual(request.postDataJSON(), {})
    assert.equal(request.headers()['idempotency-key'], undefined)
    const grant = calls.indexOf('POST '+prefix+'/api/workspace/compute', start)
    assert(grant >= start && grant < calls.indexOf('POST '+prefix+'/api/link/pulse', start))
  }
  const verify = async heading => {
    await link('Setup & diagnostics').click()
    const before = calls.length
    await button('Verify private link').click()
    await page.getByRole('heading', { name: heading, exact: true }).waitFor()
    assert.deepEqual(calls.slice(before), ['GET '+prefix+'/api/jobs'])
  }
  try {
    await page.goto(origin+'/#/compute')
    await verify('Worker found · permission required')
    assert.equal(calls.length, 1)
    await link('Open worker compute').click()
    await button('Add compute').waitFor()
    assert(await button('New job').isDisabled())
    await button('Add compute').click()
    await button('Inspect Virtax single server').click()
    await page.getByLabel('Select worker-0', { exact: true }).check()
    assert(await button('Link compute').isDisabled())
    await page.getByLabel('Allow native dispatch', { exact: true }).check()
    assert(!calls.some(c => c.endsWith('/link/pulse')))
    await authorize('Link compute')
    await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
    await button('Run first job').click()
    const dialog = page.getByRole('dialog')
    assert(await button('Queue job', dialog).isDisabled())
    assert.equal(await dialog.getByLabel('Compute pool').inputValue(), 'linux')
    const approve = dialog.getByLabel('Confirm native job', { exact: true })
    assert(!await approve.isChecked())
    await approve.check()
    assert(await button('Queue job', dialog).isEnabled())
    assert.equal(calls.filter(c => c === 'POST '+prefix+'/api/jobs').length, 0)
    await button('Queue job', dialog).click()
    await page.waitForURL(/#\/fleet\/run_[0-9a-f]{32}$/)
    const run = new URL(page.url()).hash.split('/').at(-1)
    if (socket) {
      // Break only this test's Unix socket. The actual owner bridge supplies the 503.
      const badge = status => page.getByRole('group', {name:'Private Virtax placement'})
        .locator('.clHealth[data-state='+status+']')
      const shot = async name => {
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
        await page.screenshot({ path: shots+'/'+name+'.png', animations:'disabled' })
      }
      await page.getByText('3/8', { exact: true }).first().waitFor()
      await badge('ready').waitFor()
      await shot('01-before')
      cut = true
      fs.renameSync(socket, socket+'.down')
      try {
        await badge('offline').waitFor()
        assert(offlineReads > 0)
        assert.equal(await badge('ready').count(), 0)
        assert(await button('Cancel job').isDisabled())
        await shot('02-offline')
        await page.setViewportSize({ width:390, height:844 })
        await shot('03-offline-mobile')
        await page.setViewportSize({ width:1440, height:960 })
      } finally {
        fs.renameSync(socket+'.down', socket)
      }
      await badge('interrupted').waitFor()
      cut = false
      const pulses = () => calls.filter(c => c.endsWith('/link/pulse')).length
      const before = pulses()
      await page.reload()
      await badge('interrupted').waitFor()
      assert(await button('Cancel job').isDisabled())
      await shot('04-link-restored')
      await link('Back to fleet').click()
      await page.locator('a.clPlacement .clHealth[data-state=interrupted]').waitFor()
      await link('Compute').click()
      await page.locator('.clPool .clHealth[data-state=interrupted]').waitFor()
      assert.equal(await page.locator('.clHealth[data-state=ready]').count(), 0)
      await shot('05-renewal')
      // Let the real lease age without any synthetic clock adjustment or automatic writes.
      await page.locator('.clPool .clHealth[data-state=stale]').waitFor({ timeout:55000 })
      assert.equal(pulses(), before)
      assert.equal(calls.filter(c=>c.endsWith('/workspace/compute')).length,1)
      await shot('06-stale')
      await button('Reconnect').click()
      await page.getByRole('alert').filter({hasText:'Guest no longer matches the ledger'}).waitFor()
      assert.deepEqual(errors.splice(0), [409])
      assert.equal(await page.locator('.clHealth[data-state=ready]').count(), 0)
      await shot('07-rejected')
      await link('Fleet').click()
      await button('Open Duration parser').click()
      await badge('stale').waitFor()
      await shot('08-still-stale')
      assert.equal(pulses(), before)
      await link('Check connection').click()
      await authorize('Reconnect')
      await page.locator('.clPool .clHealth[data-state=ready]').waitFor()
      await page.getByText('Generation 2', {exact:true}).waitFor()
      await link('Fleet').click()
      await button('Open Duration parser').click()
      await page.waitForURL('**/#/fleet/'+run)
      await badge('ready').waitFor()
      await page.getByRole('heading', {name:'Duration parser', exact:true}).waitFor()
      await shot('09-reauthorized')
    }
    await button('Select result').waitFor()
    await button('Inspect candidate-b').click()
    await page.getByText('8/8', { exact: true }).first().waitFor()
    await button('Select result').click()
    const [download] = await Promise.all([
      page.waitForEvent('download'), button('Download duration.py').click()
    ])
    assert.equal(download.suggestedFilename(), 'duration.py')
    await download.saveAs(process.argv[2])
    await button('Cancel job').click()
    await button('Cancel job', dialog).click()
    await page.locator('.flStatus.cancelled').waitFor()
    await link('Compute').click()
    await button('Disconnect').click()
    await button('Unlink').click()
    await page.locator('.clPool .clHealth[data-state=unlinked]').waitFor()
    await link('All compute').click()
    await verify('Worker unlinked')
    await page.getByRole('heading', { name: 'Existing job · cancelled' }).waitFor()
    assert.equal(await link('Open '+run.slice(4,12)).getAttribute('href'), prefix+'/#/fleet/'+run)
    assert.equal(calls.filter(c => c === 'POST '+prefix+'/api/jobs').length, 1)
    assert.deepEqual(errors, [])
  } finally { await browser.close() }
}
run().catch(e => { console.error(e); process.exitCode = 1 })
"""
