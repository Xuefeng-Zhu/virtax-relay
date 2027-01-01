// Independent audit of the recorded public Clean Blog trial, not an agent runner.
// No app, model or GitHub connection. The upstream bytes and plan are pinned here.
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { execFileSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const assert = require('node:assert/strict')
const { chromium } = require('../web/node_modules/playwright')
const sum = (x) => createHash('sha256').update(x).digest('hex')
const archive = fs.readFileSync(
  process.argv[2] ?? path.join(__dirname, '../examples/github-form/record.json'),
)
assert.equal(
  sum(archive),
  'c1f7050ca5e639f43cd8c78d315281380013d2b286b72f1c3e4f62d5e7f2f49d',
  'Archived GitHub form task changed',
)
const r = JSON.parse(archive.toString('utf8'))
const v = r.versions.at(-1),
  s = v.snapshot
assert.equal(s.repo, 'StartBootstrap/startbootstrap-clean-blog')
assert.equal(s.revision, '1ebc4f8f3b6194335df237a2a7837955a5a4a9aa')
assert.equal(s.path, 'dist/contact.html')
assert.equal(sum(s.text), '02784423b73d7d6fcf017b7fe8a043f2920ea9489b1283b71dca410be22517dc')
assert.equal(s.sha256, sum(s.text))
assert.equal(v.field_id, 'phone')
assert.equal(v.blueprint, 'github_form')
assert.equal(v.stage, 'tested')
assert.equal(v.selection, null)
assert.equal(v.digest, '2d96d3f1baef3e94508d51cfaffee5ef39277067e5d1b4143aaa74e99765dced')
const approved = [
  '2065550123',
  '12065550123',
  '',
  '206555012',
  '120655501234',
  '206-555-0123',
  '20655A0123',
  '206 555 0123',
]
assert.deepEqual(
  v.examples,
  approved.map((input, i) => ({ input, expected: Number(i < 2) })),
)
const attempts = v.report.branches.flatMap((b) => b.attempts)
assert.equal(attempts.length, 3)
const expectTags = [
  null,
  'required pattern="[0-9]{10}" inputmode="numeric"',
  'required pattern="[0-9]{10,11}" inputmode="numeric"',
]
const sessions = v.events.filter((e) => e.meta)
assert.deepEqual(
  sessions.map((e) => e.kind + ' ' + e.step),
  [
    'agent_result QA',
    'qa_result A1',
    'agent_result B1',
    'qa_result B1',
    'agent_result B2',
    'qa_result B2',
  ],
)
assert(sessions.every((e) => e.meta.model === 'mistral-5-0-flash' && e.meta.cost_usd === 0))
assert.deepEqual(
  v.events.find((e) => e.kind === 'agent_intent' && e.step === 'B2').feedback,
  attempts[1].checks.filter((c) => !c.passed),
)
const run = async () => {
  const browser = await chromium.launch({
    channel: 'chrome',
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'],
  })
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-replay-'))
  const output = []
  try {
    fs.mkdirSync(path.join(tmp, 'dist'))
    for (const [i, a] of attempts.entries()) {
      const filename = path.join(tmp, s.path)
      fs.writeFileSync(filename, s.text)
      if (i) {
        assert.equal(a.proposal.html, expectTags[i])
        const intended = s.text.replace(
          /(<input [^<>]*id="phone" [^<>]* )\/>/,
          '$1' + expectTags[i] + '/>',
        )
        assert.equal(a.source, intended)
        const chunks = a.diff.trimEnd().split('\n')
        assert.equal(chunks[0], '--- a/dist/contact.html')
        assert.equal(chunks[1], '+++ b/dist/contact.html')
        assert(chunks.slice(2).every((l) => /^(@@ |[ +\-])/.test(l) && !/^--- /.test(l)))
        execFileSync('git', ['apply', '-'], {
          cwd: tmp,
          input: a.diff,
          env: { PATH: process.env.PATH, HOME: tmp, GIT_CONFIG_NOSYSTEM: '1' },
        })
      }
      const bytes = fs.readFileSync(filename)
      assert.equal(sum(bytes), a.sha256)
      assert.equal(bytes.toString(), a.source)
      const ctx = await browser.newContext({
        javaScriptEnabled: false,
        offline: true,
        serviceWorkers: 'block',
      })
      await ctx.route('**/*', (r) => r.abort())
      const page = await ctx.newPage()
      await page.setContent(
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; form-action 'none'; base-uri 'none'\">" +
          bytes.toString(),
        { waitUntil: 'domcontentloaded' },
      )
      const field = page.getByPlaceholder('Enter your phone number...', { exact: true })
      assert.equal(await field.getAttribute('id'), 'phone')
      const actual = []
      for (const value of [...approved, '92065550123']) {
        await field.clear()
        await field.pressSequentially(value)
        await page.keyboard.press('Tab')
        assert.equal(await field.inputValue(), value)
        actual.push((await page.locator('form input#phone:valid').count()) === 1)
      }
      const extra = actual.pop()
      assert.deepEqual(
        actual,
        a.observed.map((x) => x.valid),
      )
      const failed = actual.flatMap((ok, n) => (ok !== n < 2 ? [n] : []))
      assert.equal(a.passed, !failed.length)
      assert.deepEqual(v.report.reviews[i].verdict, {
        decision: failed.length ? 'repair' : 'pass',
        failed,
      })
      assert.deepEqual(v.events.filter((e) => e.kind === 'browser_result')[i].attempt, a)
      output.push({
        step: ['Original', 'Vibe', 'Repair'][i],
        sha256: sum(bytes),
        matched: 8 - failed.length,
        actual,
        additionalUnscoredNonOnePrefix: extra,
      })
      await ctx.close()
    }
    assert.deepEqual(
      output.map((a) => a.matched),
      [2, 7, 8],
    )
    console.log(
      JSON.stringify(
        {
          browser: browser.version(),
          task: r.id,
          run: v.run_id,
          sessionCount: sessions.length,
          tokens: sessions.reduce((n, e) => n + e.meta.usage.total_tokens, 0),
          sessionMs: sessions.reduce((n, e) => n + e.meta.elapsed_ms, 0),
          approval: v.selection,
          output,
        },
        null,
        2,
      ),
    )
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
    await browser.close()
  }
}
run().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
