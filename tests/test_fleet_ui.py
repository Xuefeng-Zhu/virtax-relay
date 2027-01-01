"""Optional Chrome acceptance with private socket doubles, never real hosts.

Build web/dist first. Run RELAY_TEST_FLEET_UI=1 python -m pytest -q -s tests/test_fleet_ui.py.
"""

import json
import os
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
import uvicorn

from scripts import byoc_web, fleet_links, pair_web, priority_web
from server.app import application
from server.local import ROOT, postgres
from server.receiver import running

pytestmark = pytest.mark.skipif(os.getenv("RELAY_TEST_FLEET_UI") != "1", reason="optional Chrome checks")


def fixtures():
    """Reuse archived shapes. These state transitions are scripted, never new evidence."""
    report = json.loads((ROOT / "results/byoc-pair/report.json").read_bytes())
    catalog = json.loads((ROOT / "results/byoc-web/web.json").read_bytes())["catalog"]
    pair = dict(
        report,
        stage="inventory",
        run_id=None,
        worker=None,
        generation=1,
        points=[],
        source=None,
        restored=None,
        final=None,
        chosen=None,
        events=report["events"][:1],
    )
    pair.pop("inventory")
    worker = dict(id="fixture", cpu=4, memory_mib=8192, pool_bytes=8 << 30)
    priority = dict(
        stage="ready",
        worker=worker,
        run_id=None,
        version="0.1.25",
        events=[],
        progress_mib=0,
        total_mib=384,
        cut_mib=96,
        metrics=None,
        continuity_verified=False,
        cleanup_verified=False,
        error=None,
    )
    workspace = dict(
        tenant="atlas",
        role="owner",
        profile="atlas-owner",
        simulated=False,
        operator_enabled=False,
        catalog=[catalog],
        pools=[],
    )
    calls = []

    class Peer(BaseHTTPRequestHandler):
        def do_GET(self):
            kind = self.server.kind
            payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data = json.loads(payload) if payload else None
            calls.append((kind, self.path, self.headers.get("Idempotency-Key"), data))
            assert self.headers["X-Relay-Profile"] == "atlas-owner"
            assert "Authorization" not in self.headers and "Cookie" not in self.headers
            status = 200 if self.command == "GET" else 202
            if kind == "pair":
                if self.path == "/api/link":
                    pair.update(stage="linked", events=report["events"][:2])
                elif self.path == "/api/run":
                    pair.update(report, stage="rejoined", events=report["events"][:-2])
                    pair.pop("inventory")
                    self.close_connection = True  # Accepted, then reply lost.
                    return
                elif self.path == "/api/release":
                    pair.update(report)
                result = pair
            elif kind == "priority":
                if self.path == "/api/run":
                    metrics = dict(
                        urgent_result_ms=900,
                        urgent_placement_ms=810,
                        release_confirmed_ms=755,
                        resume_ms=190,
                        total_ms=15000,
                        replayed_mib=0,
                        low_sha256="1" * 64,
                        urgent_sha256="2" * 64,
                    )
                    priority.update(
                        stage="complete",
                        run_id="run_" + "a" * 32,
                        progress_mib=384,
                        metrics=metrics,
                        continuity_verified=True,
                        cleanup_verified=True,
                        events=[dict(kind="complete", detail="Fixture only", ms=16000)],
                    )
                result = priority
            elif self.path == "/api/link/pulse":
                status, result = 204, None
            else:
                result = dict(tenant="atlas", role="owner", workspace=workspace, jobs=[], capacity={})
            body = json.dumps(result).encode() if result else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    return Peer, calls


@contextmanager
def doubles(monkeypatch, home, handler):
    servers = []
    try:
        for kind, module in (("pair", pair_web), ("priority", priority_web), ("single", byoc_web)):
            address = home / (kind + ".sock")
            monkeypatch.setattr(module, "LINK", address)
            server = socketserver.UnixStreamServer(str(address), handler)
            server.kind = kind
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            servers.append((server, thread))
        yield
    finally:
        for server, thread in servers:
            server.shutdown()
            thread.join(3)
            server.server_close()


def test_private_fleet_in_chrome(monkeypatch):
    for key in ("VIRTAX_API", "VIRTAX_API_KEY", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE"):
        monkeypatch.delenv(key, raising=False)
    handler, calls = fixtures()
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="relay-ui-") as temp:
        home = Path(temp).resolve()
        with (
            doubles(monkeypatch, home, handler),
            postgres(home / "db") as url,
            running(home / "receiver", url),
            socket.socket() as listener,
        ):
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            local = application(url, fleet=True, ci_folder=home / "receiver")
            app = fleet_links.application(local, port, ["single", "pair", "priority"])
            server = uvicorn.Server(
                uvicorn.Config(
                    app, access_log=False, log_level="warning", ws="none", proxy_headers=False
                )
            )
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                start = time.monotonic()
                while not server.started and time.monotonic() - start < 8:
                    time.sleep(0.03)
                assert server.started
                subprocess.run(["node", "-e", BROWSER, str(port)], cwd=ROOT, timeout=65, check=True)
            finally:
                server.should_exit = True
                thread.join(6)
                assert not thread.is_alive()
    writes = [(k, p, b) for k, p, key, b in calls if key]
    assert writes == [
        ("pair", "/api/link", {"nodes": ["worker-1", "worker-0"]}),
        ("pair", "/api/run", {"task": "duration"}),
        ("pair", "/api/release", {}),
        ("priority", "/api/run", {"task": "intermission"}),
    ]
    assert len({key for _, _, key, _ in calls if key}) == 4
    assert ("single", "/api/jobs", None, None) in calls
    # This wizard closes before consent. Reading the single worker's catalog
    # must not renew a lease. The owner onboarding test checks actual renewal.
    assert not any(k == "single" and path == "/api/link/pulse" for k, path, _, _ in calls)


BROWSER = r"""
const {chromium}=require('./web/node_modules/playwright')
const assert=require('node:assert/strict')
const origin='http://127.0.0.1:'+process.argv[1]
async function run(){
 const browser=await chromium.launch({channel:'chrome',headless:true})
 const page=await browser.newPage({viewport:{width:1440,height:960}})
 page.setDefaultTimeout(7500)
 const errors=[],failed=[]
 page.on('pageerror',e=>errors.push(e.message))
 page.on('response',r=>{if(r.status()>=400)failed.push([r.status(),new URL(r.url()).pathname])})
 await page.route('**/*',r=>{
    if(new URL(r.request().url()).origin===origin)return r.continue()
    errors.push('off-origin request');return r.abort()
 })
 const role=(role,name)=>page.getByRole(role,{name,exact:true})
 const link=name=>role('link',name).click()
 const btn=name=>role('button',name)
 const agree=()=>page.locator('.lnAgree input').check()
 async function fits(width) {
    await page.setViewportSize({width,height:900})
    await page.evaluate(()=>document.fonts.ready)
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'width '+width)
 }
 try{
   await page.goto(origin+'/#/fleet')
   await link('Compute')
   const recoveryLink=role('link','Open Two-worker recovery')
   await recoveryLink.focus()
   await page.keyboard.press('Enter')
   await btn('Link workers').waitFor()
   assert(await btn('Link workers').isDisabled())
   await page.getByRole('checkbox',{name:/worker-1/}).check()
   await page.getByRole('checkbox',{name:/worker-0/}).check()
   assert(await btn('Link workers').isDisabled())
   await agree()
   await btn('Link workers').click()
   await btn('Run recovery job').waitFor()
   assert(await btn('Run recovery job').isDisabled())
   await agree()
   await btn('Run recovery job').click()
   await role('region','Recovery evidence').waitFor()
   assert.equal(await page.evaluate(()=>sessionStorage.getItem('relay.intent.pair')),null)
   await role('heading','Execution graph').waitFor()
   await btn('Point 2').click()
   await role('dialog','Point 2').waitFor()
   await page.keyboard.press('Escape')
   const memory = role('tab', 'Memory')
   await memory.click()
   assert.equal(await memory.getAttribute('aria-selected'), 'true')
   await page.getByLabel('Memory markers').waitFor()
   await fits(390);await fits(320);await fits(1440)
   await btn('Release resources').click()
   await btn('Confirm release').click()
   await page.getByText(/Final inventory/).waitFor()
   await link('Compute')
   await link('Open Intermission')
   await btn('Run Intermission').waitFor()
   assert(await btn('Run Intermission').isDisabled())
   await agree()
   await btn('Run Intermission').click()
   await page.getByText('Process continuity verified').waitFor()
   await page.getByText('Guest cleanup verified').waitFor()
   assert(page.url().includes('#/fleet/priority/run_'))
   await fits(390); await fits(320); await fits(1440)
   await link('Back to fleet')
   await link('Compute')
   await link('Open Single worker')
   await btn('Add compute').click()
   await btn('Inspect Virtax single server').click()
   await page.getByLabel('Select worker-0').check()
   assert(await btn('Link compute').isDisabled())
   await page.keyboard.press('Escape')
   await link('All compute')
   await role('link','Open Intermission').waitFor()
   assert.deepEqual(failed,[[503,'/connect/pair/api/run']])
   assert.deepEqual(errors,[])
   console.log('Chrome: local UDS doubles only. Pair dropped reply reconciled. Release, priority and single-owner wizard passed.')
 }catch(e){
   console.error(page.url(),errors,failed,(await page.locator('body').innerText()).slice(0,900))
   throw e
 }finally{await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1})
"""
