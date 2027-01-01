// Independent, offline consistency check for the public browser run. No project code is executed.
// Uses the pinned original, every browser observation and the pre-approval event trail.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const path = require('node:path')
const sha = (x) => createHash('sha256').update(x).digest('hex')
const pins = require('../server/app_pins.json')
function verify(task) {
  const v = task.versions.at(-1)
  const report = v.report
  const snap = v.snapshot,
    pin = pins[snap.adapter]
  assert.equal(v.stage, 'tested')
  assert(!v.selection && v.approved_by && v.run_id)
  assert.equal(v.blueprint, 'github_app')
  assert.equal(snap.repo, pin.repo)
  assert.equal(snap.revision, pin.revision)
  assert.equal(snap.path, pin.path)
  assert.equal(sha(snap.text), pin.files[pin.path])
  assert.equal(sha(snap.license), pin.files[pin.license])
  assert.equal(report.install.lock_sha256, pin.files[pin.root + 'package-lock.json'])
  assert.equal(report.install.installer, 'npm ci --ignore-scripts')
  assert(['ship', 'stock', 'return'].includes(report.probe))
  const [fold, space, reuse] = v.examples.map((e) => e.expected)
  assert.deepEqual(
    v.examples.map((e) => e.input),
    ['foldCase', 'foldSpaces', 'allowAfterDone'],
  )
  const taskName = report.probe[0].toUpperCase() + report.probe.slice(1) + ' blue parcel',
    changed = 'Check packing slip'
  const reopened = reuse ? [taskName, changed].sort() : [changed]
  const expected = {
    exact: [taskName],
    case: fold ? [taskName] : [taskName, taskName.toUpperCase()].sort(),
    spaces: space ? [taskName] : [taskName, taskName.split(' ').join('   ')].sort(),
    create: [taskName, taskName + 's'].sort(),
    edit: [taskName, changed].sort(),
    active: [changed],
    done: [taskName],
    reopen: reopened,
    clear: reopened,
    ...(snap.adapter === 'next' ? { reload: reopened } : {}),
    delete: reuse ? [taskName] : [],
  }
  const [a, b] = report.branches
  assert.equal(a.name, 'A')
  assert.equal(b.name, 'B')
  assert.equal(a.attempts.length, 1)
  assert([1, 2].includes(b.attempts.length))
  const attempts = [...a.attempts, ...b.attempts]
  const results = []
  const calls = v.events.filter((e) => ['agent_result', 'qa_result'].includes(e.kind))
  assert.equal(calls.length, attempts.length * 2)
  assert.equal(report.reviews.length, attempts.length)
  for (const e of calls) {
    const role = e.kind === 'agent_result' && ['B1', 'B2'].includes(e.step) ? 'coding' : 'qa'
    if ('agents' in v) {
      const agent = v.agents[role]
      assert.match(agent.fingerprint, /^[a-f0-9]{64}$/)
      assert.equal(e.meta.model, agent.model)
      if (agent.protocol === 'relay-cli/1') {
        assert.equal(e.meta.role, role)
        assert.equal(e.meta.agent_id, agent.id)
        assert.equal(e.meta.fingerprint, agent.fingerprint)
      } else {
        assert.equal(agent.protocol, 'vibe/1')
        assert.equal(agent.id, 'vibe')
        assert.equal(agent.model, 'mistral-5-0-flash')
      }
    } else assert.equal(e.meta.model, 'mistral-5-0-flash')
    assert.equal(e.meta.steps, 1)
    assert.equal(e.meta.cost_usd, 0)
    assert(e.meta.usage.total_tokens > 0)
    const intents = v.events.filter(
      (o) => o.kind === e.kind.replace('result', 'intent') && o.step === e.step,
    )
    assert.equal(intents.length, 1)
    assert(v.events.indexOf(intents[0]) < v.events.indexOf(e))
  }
  assert.equal(calls[0].probe, report.probe)
  assert.deepEqual(calls[0].meta, report.qa_meta)
  for (const [i, r] of attempts.entries()) {
    const step = i ? 'B' + i : 'A1'
    const obs = r.browser.observed
    assert.deepEqual(
      obs.map((o) => o.key),
      Object.keys(expected),
    )
    const failed = []
    assert.equal(r.checks.length, obs.length)
    for (const [j, o] of obs.entries()) {
      const c = r.checks[j]
      assert.equal(c.input, o.key)
      assert.deepEqual(c.after, o.titles)
      assert.deepEqual(c.expected, expected[o.key])
      const pass = JSON.stringify(o.titles) === JSON.stringify(expected[o.key])
      assert.equal(c.passed, pass)
      if (!pass) failed.push(o.key)
    }
    const events = v.events.filter((o) => o.step === step)
    const verdict = { decision: failed.length ? 'repair' : 'pass', failed }
    assert.deepEqual(report.reviews[i].verdict, verdict)
    assert.deepEqual(events.find((e) => e.kind === 'qa_result').verdict, verdict)
    assert.deepEqual(events.find((e) => e.kind === 'browser_result').attempt, r)
    assert.equal(r.passed, !failed.length)
    assert.equal(r.passed, i === attempts.length - 1)
    assert.equal(sha(r.source), r.sha256)
    assert.equal(r.build.source_sha256, r.sha256)
    if (i) {
      const model = events.find((e) => e.kind === 'agent_result')
      assert.deepEqual(model.proposal, r.proposal)
      assert.deepEqual(model.meta, r.meta)
      const plus = r.diff.split('\n').filter((x) => x.startsWith('+') && !x.startsWith('+++ '))
      assert.equal(plus.length, 1)
      assert.equal(plus[0].slice(1).trim(), r.proposal.guard)
      assert.equal(r.source.replace(plus[0].slice(1) + '\n', ''), snap.text)
      assert.equal(r.diff.split('\n')[1], '+++ b/' + pin.path)
      if (i === 2)
        assert.deepEqual(
          events.find((e) => e.kind === 'agent_intent').feedback,
          attempts[i - 1].checks.filter((c) => !c.passed),
        )
    } else assert.equal(r.source, snap.text)
    assert.deepEqual(
      r.browser.frames.map((f) => f.key),
      ['spaces', 'clear'],
    )
    const png = r.browser.frames.map((f) => {
      const p = Buffer.from(f.png, 'base64')
      assert.equal(p.subarray(0, 8).toString('hex'), '89504e470d0a1a0a')
      assert(p.length > 2000)
      return sha(p)
    })
    results.push({
      step,
      passed: obs.length - failed.length,
      total: obs.length,
      failed,
      sha256: r.sha256,
      build_ms: r.build.build_ms,
      chrome: r.browser.chrome,
      png,
    })
  }
  return {
    task: task.id,
    run: v.run_id,
    repo: snap.repo,
    commit: snap.revision,
    install: report.install,
    results,
    sessions: calls.length,
    tokens: calls.reduce((n, e) => n + e.meta.usage.total_tokens, 0),
    reported_cost_usd: calls.reduce((n, e) => n + e.meta.cost_usd, 0),
    approval: 'pending',
  }
}
const record = JSON.parse(fs.readFileSync(path.resolve(process.argv[2])))
const summary = verify(record)
const changed = structuredClone(record)
changed.versions
  .at(-1)
  .report.branches[1].attempts.at(-1)
  .browser.observed[0].titles.push('Other task')
assert.throws(() => verify(changed))
console.log(
  JSON.stringify({ ...summary, negative_control: 'rejected changed observation' }, null, 2),
)
