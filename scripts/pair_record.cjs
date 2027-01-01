// Capture a single fixed-viewport Relay walkthrough. After releasing the hosts,
// run `node scripts/pair_record.cjs <trial-output-directory>` to encode the MP4.
const fs = require('node:fs')
const path = require('node:path')
const { randomUUID } = require('node:crypto')
const { spawnSync } = require('node:child_process')
const assert = require('node:assert/strict')

const url = 'http://127.0.0.1:8760/'
const frameName = (n) => 'frames/' + String(n).padStart(7, '0') + '.png'

// Chromium screencasts omit the OS pointer. A non-interactive pointer in the
// captured document follows trusted events only. It never dispatches input.
function observe(origin) {
  if (window !== top || location.href !== origin) return
  const pointer = document.createElement('div')
  pointer.setAttribute('aria-hidden', 'true')
  pointer.style.cssText =
    'pointer-events:none;position:fixed;top:0;left:0;z-index:2147483647;display:none'
  pointer.innerHTML =
    '<svg width="22" height="29" viewBox="0 0 22 29" style="filter:drop-shadow(0 1px 2px #0006)"><path stroke="white" stroke-linejoin="round" stroke-width="2" fill="#161b22" d="M1 1L1 23L7 17L12 28L17 25L12 15L21 15Z"/></svg><div style="position:absolute;left:-19px;top:-19px;width:40px;height:40px;border:3px solid #ff5729;border-radius:50%;opacity:0"></div>'
  let x, y, down
  function send(action, stamp, fields) {
    void window
      .relayRecordInput({
        action,
        timestamp_ms: stamp,
        time_origin_ms: performance.timeOrigin,
        ...fields,
      })
      .catch(() => {})
  }
  function input(e) {
    if (!e.isTrusted) return
    const action = e.type
    const at = e.timeStamp
    if (action === 'input' || action === 'keydown') {
      const sensitive = e.target.matches?.('input:not([type=checkbox]),textarea,[contenteditable]')
      if (sensitive) return send(action, at, { sensitive: true })
      if (action === 'input') {
        if (e.data) send('typing', at, { count: Array.from(e.data).length })
        return
      }
      const modifiers = ['ctrl', 'alt', 'shift', 'meta'].filter((k) => e[k + 'Key'])
      const safe = ['Tab', 'Enter', 'Escape', 'Space', 'PageUp', 'PageDown', 'ArrowUp', 'ArrowDown']
      if (modifiers.length || safe.includes(e.code))
        send('keydown', at, { modifiers, code: safe.includes(e.code) ? e.code : null })
      return
    }
    if (action === 'scroll') return send(action, at, { x, y, scroll_x: scrollX, scroll_y: scrollY })
    x = e.clientX
    y = e.clientY
    if (action === 'wheel')
      return send(action, at, { x, y, dx: e.deltaX, dy: e.deltaY, units: e.deltaMode })
    if (!pointer.isConnected) document.documentElement.append(pointer)
    pointer.style.display = 'block'
    pointer.style.transform = 'translate(' + (x - 1) + 'px,' + (y - 1) + 'px)'
    if (action === 'click')
      pointer.lastChild.animate(
        [
          { opacity: 1, transform: 'scale(.45)' },
          { opacity: 0, transform: 'scale(1.5)' },
        ],
        440,
      )
    const button = ['left', 'middle', 'right'][e.button]
    send(action, at, { x, y, button, buttons: e.buttons })
    if (action === 'pointerdown') down = { x, y, button, timestamp_ms: at }
    if (action === 'pointerup') {
      if (down && (down.x !== x || down.y !== y)) send('drag', at, { from: down, x, y, button })
      down = undefined
    }
  }
  for (const kind of [
    'pointermove',
    'pointerdown',
    'pointerup',
    'click',
    'dblclick',
    'scroll',
    'wheel',
    'keydown',
    'input',
  ]) {
    window.addEventListener(kind, input, { capture: true, passive: true })
  }
}

async function startRecording(page, outputDir) {
  const dir = path.resolve(outputDir, 'recording')
  fs.mkdirSync(dir, { mode: 0o700 })
  fs.mkdirSync(path.join(dir, 'frames'), { mode: 0o700 })
  const journal = (name, item) =>
    fs.appendFileSync(path.join(dir, name + '.jsonl'), JSON.stringify(item) + '\n')
  const session_id = randomUUID()
  const viewport = page.viewportSize()
  const cdp = await page.context().newCDPSession(page)
  let sequence = 0,
    count = 0,
    first,
    previous,
    started,
    failed
  const clock = () =>
    page.evaluate(() => ({
      epoch_ms: Date.now(),
      time_origin_ms: performance.timeOrigin,
      performance_ms: performance.now(),
      width: innerWidth,
      height: innerHeight,
      dpr: devicePixelRatio,
    }))
  await page.exposeBinding('relayRecordInput', ({ frame }, event) => {
    if (frame === page.mainFrame() && frame.url() === url)
      journal('events', { ...event, sequence: ++sequence, session_id })
  })
  await page.addInitScript(observe, url)
  cdp.on('Page.screencastFrame', ({ data, metadata, sessionId }) => {
    void cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {})
    if (failed) return
    try {
      const stamp = metadata.timestamp
      assert(Number.isFinite(stamp), 'Frame clock unavailable')
      const image = Buffer.from(data, 'base64')
      const width = image.readUInt32BE(16),
        height = image.readUInt32BE(20)
      const name = frameName(count)
      fs.writeFileSync(path.join(dir, name), image, { flag: 'wx' })
      journal('frames', { session_id, sequence: count + 1, name, width, height, metadata })
      // PNG delivery can be reordered. Preserve arrival order and raw clocks
      // in the journal, and order by compositor timestamp when muxing.
      first = Math.min(stamp, first ?? stamp)
      previous = Math.max(stamp, previous ?? stamp)
      count++
    } catch (e) {
      failed = e
    }
  })
  // Arm before goto. Start on the app's own document, never on about:blank.
  let recording
  page.on('domcontentloaded', () => {
    if (page.url() !== url || recording) return
    recording = (async () => {
      started = await clock()
      await cdp.send('Page.startScreencast', { format: 'png', everyNthFrame: 1 })
    })().catch((e) => {
      failed = e
    })
  })
  return {
    async stop() {
      await recording
      await cdp.send('Page.stopScreencast')
      const ended = await clock()
      await cdp.detach()
      const manifest = {
        session_id,
        viewport,
        started,
        ended,
        frames: count,
        events: sequence,
        first_epoch_s: first,
        last_epoch_s: previous,
        error: failed?.name,
        end_epoch_s: (ended.time_origin_ms + ended.performance_ms) / 1000,
        source: 'Chrome Page.screencastFrame PNG. Epoch seconds in metadata.timestamp.',
        events_clock:
          'Trusted DOM events, ms from document timeOrigin. Video s = (time_origin_ms + timestamp_ms)/1000 - first_epoch_s.',
        mapping:
          'Client CSS px from viewport origin. Scale x and y by recorded frame width and height divided by viewport width and height.',
        limitations:
          'Compositor updates only. Input event time differs from visible response time. Idle intervals hold their last observed image. No desktop, audio or OS input capture.',
      }
      fs.writeFileSync(path.join(dir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n')
      if (failed) throw failed
      assert(count > 0, 'No frames recorded')
      return manifest
    },
  }
}

function encode(outputDir) {
  const cwd = path.resolve(outputDir, 'recording')
  const read = (name) => fs.readFileSync(path.join(cwd, name), 'utf8')
  const manifest = JSON.parse(read('manifest.json'))
  const frames = read('frames.jsonl')
    .trim()
    .split('\n')
    .map((row) => JSON.parse(row))
  assert(!manifest.error && frames.length === manifest.frames)
  frames.forEach((frame, i) => assert.equal(frame.name, frameName(i)))
  frames.sort((a, b) => a.metadata.timestamp - b.metadata.timestamp)
  let concat = 'ffconcat version 1.0\n'
  const file = (i) => 'file ' + frameName(i) + '\noption framerate 1000000\n'
  frames.forEach((frame, i) => {
    assert.equal(frame.name, frameName(frame.sequence - 1))
    assert.equal(frame.session_id, manifest.session_id)
    assert(frame.width === frames[0].width && frame.height === frames[0].height, 'Viewport changed')
    const until = frames[i + 1]?.metadata.timestamp ?? manifest.end_epoch_s
    const seconds = until - frame.metadata.timestamp
    assert(seconds >= 0, 'Clock reset')
    concat += file(frame.sequence - 1) + 'duration ' + seconds.toFixed(6) + '\n'
  })
  concat += file(frames.at(-1).sequence - 1)
  fs.writeFileSync(path.join(cwd, 'timeline.ffconcat'), concat)
  const result = spawnSync(
    '/opt/homebrew/bin/ffmpeg',
    [
      '-nostdin',
      '-hide_banner',
      '-loglevel',
      'error',
      '-n',
      '-f',
      'concat',
      '-safe',
      '0',
      '-i',
      'timeline.ffconcat',
      '-an',
      '-vf',
      'fps=30:round=up',
      // The terminal sample defines the end of the last still frame. Do
      // not let the demuxer infer another hold interval beyond stop().
      '-frames:v',
      String(Math.ceil((manifest.end_epoch_s - manifest.first_epoch_s) * 30)),
      '-c:v',
      'libx264',
      '-preset',
      'veryfast',
      '-crf',
      '15',
      '-pix_fmt',
      'yuv420p',
      '-movflags',
      '+faststart',
      'recording.mp4',
    ],
    { cwd, stdio: 'inherit' },
  )
  if (result.error) throw result.error
  assert.equal(result.status, 0, 'Encoding failed')
  console.log(
    'Original duration (s)',
    manifest.end_epoch_s - manifest.first_epoch_s,
    'frames',
    manifest.frames,
  )
}

module.exports = { startRecording }
if (require.main === module) encode(process.argv[2])
