import { useEffect, useMemo, useRef, useState } from 'react'
import './repository.css'

type Pool = { id: string; name: string; status: string; generation: number }
type ExampleDraft = { input: string; expected: string }
type RunSummary = {
  id: string
  status: string
  body: { request?: string; kind?: string }
  created_at: string
}
type Check = {
  group: string
  input: string
  expected: number | string | null
  before: number | string | null
  after: number | string | null
  passed: boolean
}
type Agent = {
  model: string
  version: string
  cost_usd: number
  usage: Record<string, number>
  elapsed_ms: number
  steps: number
}
type Result = {
  source: string
  sha256: string
  base_sha256: string
  diff: string
  checks: Check[]
  passed: boolean
  agent: Agent
}
type RunDetail = {
  id: string
  status: string
  body: {
    kind?: string
    repo: string
    revision: string
    request: string
    examples: { input: string; expected: number }[]
    pool_id: string
    pool_generation: number
  }
  created_at: string
  result: Result | null
  note: string
}

const REPO = 'vercel/ms'
const PIN = '1c6264b795492e8fdecbc82cb8802fcfbfc08d26'
const SHORT_PIN = PIN.slice(0, 7)
const MODEL = 'mistral-5-0-flash'
const DEFAULT_REQUEST =
  'Support fortnight and fortnights as 14 days each, including the shorthand fn.'
const DEFAULT_EXAMPLES: ExampleDraft[] = [
  { input: '2 fortnights', expected: '2419200000' },
  { input: '0.5fn', expected: '604800000' },
]
const ACTIVE = new Set(['awaiting_agent', 'running'])
const STATUS_LABEL: Record<string, string> = {
  awaiting_agent: 'Awaiting terminal confirmation',
  running: 'Running',
  held: 'Held',
  verified: 'Verified',
  rejected: 'Rejected',
}

const REQUEST_RE = /^[A-Za-z0-9 ,.-]+$/
const EXAMPLE_RE = /^-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn)$/i
const MAX_EXPECTED = 2_000_000_000_000

function requestError(v: string): string | null {
  if (v.length < 20 || v.length > 200) return 'Requirement must be 20-200 characters.'
  if (!REQUEST_RE.test(v)) return 'Only ASCII letters, digits, spaces, comma, period, hyphen.'
  if (!v.toLowerCase().includes('fortnight')) return 'Requirement must include "fortnight".'
  if (!/(^|[^A-Za-z])fn([^A-Za-z]|$)/i.test(v))
    return 'Requirement must include the shorthand "fn".'
  if (v.split(' ').some((w) => w.length > 18)) return 'No word may exceed 18 characters.'
  return null
}

function exampleError(input: string, expected: string): string | null {
  if (!EXAMPLE_RE.test(input.trim())) return 'Input must look like "2 fortnights" or "0.5fn".'
  if (!/^-?\d+$/.test(expected.trim())) return 'Expected must be an integer (milliseconds).'
  if (Math.abs(Number(expected.trim())) > MAX_EXPECTED) return 'Expected exceeds +/-2000000000000.'
  return null
}

const digest = (s: string | undefined) => (s ? `${s.slice(0, 12)}…` : '—')
const cell = (v: number | string | null) =>
  v === null || v === undefined ? <span className="prx-null">undefined</span> : String(v)

export function Repository(props: {
  profile: string
  pools: readonly Pool[]
  busy: boolean
  link: () => void
  rid?: string
}) {
  const { profile, pools, busy, link, rid } = props
  const owner = profile.endsWith('-owner')
  const tenant = profile.replace(/-[a-z]+$/, '')

  const [list, setList] = useState<{ enabled: boolean; runs: RunSummary[] } | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [request, setRequest] = useState(DEFAULT_REQUEST)
  const [examples, setExamples] = useState<ExampleDraft[]>(DEFAULT_EXAMPLES)
  const [repo, setRepo] = useState('')
  const [revision, setRevision] = useState('')
  const [poolId, setPoolId] = useState('')
  const [poolGen, setPoolGen] = useState(0)
  const [consent, setConsent] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [posting, setPosting] = useState(false)
  const [tab, setTab] = useState<'diff' | 'checks'>('diff')
  const [exportOk, setExportOk] = useState(false)

  const idemRef = useRef<string | null>(null)
  const autoPoolRef = useRef(false)

  const readyPools = useMemo(() => pools.filter((p) => p.status === 'ready'), [pools])
  const pool = pools.find((p) => p.id === poolId && p.generation === poolGen)
  const readyPool = pool && pool.status === 'ready' ? pool : null

  // Changed pool generation clears choice and consent; never silent reselect on refresh.
  useEffect(() => {
    if (poolId && !pools.some((p) => p.id === poolId && p.generation === poolGen)) {
      setPoolId('')
      setPoolGen(0)
      setConsent(false)
    }
  }, [pools, poolId, poolGen])

  // Auto-select only the initial sole ready pool; never switch silently afterwards.
  // Wait until pools first becomes nonempty, then decide once.
  useEffect(() => {
    if (autoPoolRef.current) return
    if (!pools || pools.length === 0) return
    autoPoolRef.current = true
    if (readyPools.length === 1 && !poolId) {
      setPoolId(readyPools[0].id)
      setPoolGen(readyPools[0].generation)
    }
  }, [readyPools, pools, poolId])

  // Runs list: fetched even when the cloud preview is disabled; polls while active.
  useEffect(() => {
    let cancelled = false
    let timer: number | undefined
    const load = async () => {
      try {
        const res = await fetch('/api/repository', {
          headers: { 'X-Relay-Profile': profile },
        })
        if (!res.ok) throw new Error(`List failed (${res.status})`)
        const data = await res.json()
        if (cancelled) return
        setList(data)
        setListError(null)
        if (data.runs.some((r: RunSummary) => ACTIVE.has(r.status))) {
          timer = window.setTimeout(load, 2000)
        }
      } catch (e) {
        if (!cancelled) setListError(e instanceof Error ? e.message : 'List failed')
      }
    }
    load()
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [profile])

  // Run detail: polls only while the run is in an active status.
  useEffect(() => {
    if (!rid) {
      setDetail(null)
      return
    }
    let cancelled = false
    let timer: number | undefined
    const load = async () => {
      try {
        const res = await fetch(`/api/repository/${rid}`, {
          headers: { 'X-Relay-Profile': profile },
        })
        if (!res.ok) throw new Error(`Run fetch failed (${res.status})`)
        const data: RunDetail = await res.json()
        if (cancelled) return
        if (data.body.kind === 'catalog') {
          window.location.replace('#/projects/catalog/' + data.id)
          return
        }
        setDetail(data)
        setDetailError(null)
        if (ACTIVE.has(data.status)) timer = window.setTimeout(load, 2000)
      } catch (e) {
        if (!cancelled) setDetailError(e instanceof Error ? e.message : 'Run fetch failed')
      }
    }
    setDetail(null)
    setDetailError(null)
    load()
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [profile, rid])

  const setExample = (i: number, patch: Partial<ExampleDraft>) => {
    setConsent(false)
    setExamples((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  }

  const updateRequest = (v: string) => {
    setConsent(false)
    setRequest(v)
  }

  const updatePool = (id: string, gen: number) => {
    setConsent(false)
    setPoolId(id)
    setPoolGen(gen)
  }

  const prepareRun = async () => {
    setFormError(null)
    const reqErr = requestError(request)
    if (reqErr) return setFormError(reqErr)
    if (examples.length < 2 || examples.length > 5)
      return setFormError('Provide between 2 and 5 examples.')
    const seen = new Set<string>()
    for (const ex of examples) {
      const err = exampleError(ex.input, ex.expected)
      if (err) return setFormError(`"${ex.input || 'example'}": ${err}`)
      const key = ex.input.trim().toLowerCase()
      if (seen.has(key)) return setFormError(`Duplicate example input "${ex.input.trim()}".`)
      seen.add(key)
    }
    if (!repo) return setFormError('Select a repository first.')
    if (!revision) return setFormError('Select a revision first.')
    if (!consent) return setFormError('Accept the public-only model disclosure first.')
    if (!owner) return setFormError('Owner role required to prepare a run.')
    if (!readyPool) return setFormError('Select a ready pool grant first.')
    if (busy) return setFormError('Another action is in progress.')

    setPosting(true)
    try {
      if (!idemRef.current) {
        idemRef.current = `relay.ui1:${tenant}:owner:${crypto.randomUUID()}`
      }
      const body = {
        repo,
        revision,
        request: request.trim(),
        examples: examples.map((e) => ({
          input: e.input.trim(),
          expected: Number(e.expected.trim()),
        })),
        pool_id: readyPool.id,
        pool_generation: readyPool.generation,
        consent: true,
      }
      const res = await fetch('/api/repository', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Relay-Profile': profile,
          'Idempotency-Key': idemRef.current,
        },
        body: JSON.stringify(body),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        // Keep the same idempotency key so a retry is safe.
        setFormError(
          typeof data.detail === 'string' ? data.detail : `Request rejected (${res.status}).`,
        )
        return
      }
      idemRef.current = null
      setConsent(false)
      window.location.hash = `#/projects/repo/${data.id}`
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Post failed')
    } finally {
      setPosting(false)
    }
  }

  const exportDraft = async () => {
    if (!rid) return
    try {
      const res = await fetch(`/api/repository/${rid}/draft`, {
        headers: { 'X-Relay-Profile': profile },
      })
      if (!res.ok) {
        setDetailError(`Export failed (${res.status})`)
        return
      }
      const blob = await res.blob()
      setExportOk(true)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${rid}-draft.zip`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Export failed')
    }
  }

  const canPrepare =
    consent && owner && !!readyPool && !busy && !posting && !!repo && !!revision && !!list?.enabled

  const runsList = (
    <section className="prx-card">
      <div className="prx-card-head">
        <h2 className="prx-label">Runs</h2>
        {list && (
          <span className={`prx-badge ${list.enabled ? 'prx-badge--on' : 'prx-badge--off'}`}>
            {list.enabled ? 'cloud preview enabled' : 'history only'}
          </span>
        )}
      </div>
      {listError && <p className="prx-error">{listError}</p>}
      {!list && !listError && <p className="prx-hint">Loading…</p>}
      {list && list.runs.length === 0 && <p className="prx-hint">No runs yet.</p>}
      {list && list.runs.length > 0 && (
        <ul className="prx-runs">
          {list.runs.map((r) => (
            <li key={r.id}>
              <a
                className="prx-run-row"
                href={
                  r.body.kind === 'catalog'
                    ? '#/projects/catalog/' + r.id
                    : '#/projects/repo/' + r.id
                }
              >
                <span className="prx-mono prx-run-id">{r.id}</span>
                <span className={`prx-badge prx-badge--${r.status}`}>
                  {STATUS_LABEL[r.status] ?? r.status}
                </span>
                <span className="prx-run-date">{r.created_at}</span>
              </a>
            </li>
          ))}
        </ul>
      )}
    </section>
  )

  if (rid) {
    const r = detail
    const result = r?.result ?? null
    const passed = result ? result.checks.filter((c) => c.passed).length : 0
    return (
      <div className="prx-root">
        <header className="prx-header">
          <a className="prx-back" href="#/projects">
            Projects
          </a>
          <h1 className="prx-title">Repository change</h1>
          <span className="prx-profile prx-mono">{profile}</span>
        </header>

        {detailError && <p className="prx-error">{detailError}</p>}
        {!r && !detailError && <p className="prx-hint">Loading run…</p>}

        {r && (
          <div className="prx-columns">
            <main className="prx-main">
              <section className={`prx-status prx-status--${r.status}`}>
                <span className="prx-label">Status</span>
                <strong className="prx-status-text">{STATUS_LABEL[r.status] ?? r.status}</strong>
                {r.status === 'awaiting_agent' && (
                  <p className="prx-run-confirm">
                    Type in the controller terminal:
                    <code className="prx-mono prx-run-cmd">RUN {r.id}</code>
                  </p>
                )}
                {r.note && <p className="prx-note">{r.note}</p>}
              </section>

              <section className="prx-card">
                <h2 className="prx-label">Run</h2>
                <dl className="prx-meta">
                  <div className="prx-meta-item">
                    <dt>Run id</dt>
                    <dd className="prx-mono">{r.id}</dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Repository</dt>
                    <dd className="prx-mono">
                      {r.body.repo} @ {r.body.revision.slice(0, 7)}
                    </dd>
                  </div>
                  <div className="prx-meta-item prx-meta-wide">
                    <dt>Request</dt>
                    <dd>{r.body.request}</dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Base digest</dt>
                    <dd className="prx-mono">{digest(result?.base_sha256)}</dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Candidate digest</dt>
                    <dd className="prx-mono">{digest(result?.sha256)}</dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Model</dt>
                    <dd className="prx-mono">{result?.agent.model ?? '—'}</dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Elapsed</dt>
                    <dd className="prx-mono">
                      {result ? `${(result.agent.elapsed_ms / 1000).toFixed(1)} s elapsed` : '—'}
                    </dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Checks passed</dt>
                    <dd className="prx-mono">
                      {result ? `${passed}/${result.checks.length}` : '—'}
                    </dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Pool grant</dt>
                    <dd className="prx-mono">
                      {r.body.pool_id} (gen {r.body.pool_generation})
                    </dd>
                  </div>
                  <div className="prx-meta-item">
                    <dt>Created</dt>
                    <dd className="prx-mono">{r.created_at}</dd>
                  </div>
                </dl>
              </section>

              {result && (
                <section className="prx-card">
                  <div className="prx-tabs" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'diff'}
                      className={`prx-tab ${tab === 'diff' ? 'prx-tab--active' : ''}`}
                      onClick={() => setTab('diff')}
                      onKeyDown={(e) => {
                        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') setTab('checks')
                      }}
                    >
                      Diff
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'checks'}
                      className={`prx-tab ${tab === 'checks' ? 'prx-tab--active' : ''}`}
                      onClick={() => setTab('checks')}
                      onKeyDown={(e) => {
                        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') setTab('diff')
                      }}
                    >
                      Checks
                    </button>
                  </div>
                  {tab === 'diff' && (
                    <pre className="prx-diff">
                      {result.diff.split('\n').map((line, i) => {
                        const cls = line.startsWith('+')
                          ? 'prx-diff-add'
                          : line.startsWith('-')
                            ? 'prx-diff-del'
                            : line.startsWith('@')
                              ? 'prx-diff-hunk'
                              : ''
                        return (
                          <div key={i} className={cls}>
                            {line || ' '}
                          </div>
                        )
                      })}
                    </pre>
                  )}
                  {tab === 'checks' && (
                    <div className="prx-table-wrap">
                      <table className="prx-table">
                        <thead>
                          <tr>
                            <th>Group</th>
                            <th>Input</th>
                            <th>Expected</th>
                            <th>Before</th>
                            <th>After</th>
                            <th>Passed</th>
                          </tr>
                        </thead>
                        <tbody>
                          {result.checks.map((c, i) => (
                            <tr key={i}>
                              <td>{c.group}</td>
                              <td className="prx-mono">{c.input}</td>
                              <td className="prx-mono">{cell(c.expected)}</td>
                              <td className="prx-mono">{cell(c.before)}</td>
                              <td className="prx-mono">{cell(c.after)}</td>
                              <td>{c.passed ? 'yes' : 'no'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              )}
            </main>

            <aside className="prx-side">
              <section className="prx-card">
                <h2 className="prx-label">Next action</h2>
                {r.status === 'awaiting_agent' && (
                  <p className="prx-hint">
                    One explicit confirmation per controller start. Type{' '}
                    <code className="prx-mono">RUN {r.id}</code> in the controller terminal that was
                    launched with <code className="prx-mono">RELAY_PUBLIC_AGENT=confirm</code>.
                  </p>
                )}
                {r.status === 'running' && (
                  <p className="prx-hint">Agent is running. This page polls until it settles.</p>
                )}
                {r.status === 'held' && (
                  <p className="prx-hint">
                    Run held by the controller. Investigate the unknown state.
                  </p>
                )}
                {r.status === 'rejected' && (
                  <p className="prx-hint">
                    Run rejected. Adjust the requirement and prepare a new run.
                  </p>
                )}
                {r.status === 'verified' && result && (
                  <button type="button" className="prx-btn prx-btn-primary" onClick={exportDraft}>
                    Export PR draft
                  </button>
                )}
                {exportOk && (
                  <p role="status" className="prx-hint">
                    PR draft ZIP prepared. No GitHub write.
                  </p>
                )}
                <a className="prx-back" href="#/projects/repo">
                  New run
                </a>
              </section>
              {runsList}
            </aside>
          </div>
        )}

        <footer className="prx-foot">
          Local checks &middot; actual cloud agent &middot; simulated pool &middot; never pushes
        </footer>
      </div>
    )
  }

  return (
    <div className="prx-root">
      <header className="prx-header">
        <a className="prx-back" href="#/projects">
          Projects
        </a>
        <h1 className="prx-title">Repository change</h1>
        <span className="prx-profile prx-mono">{profile}</span>
      </header>

      <div className="prx-columns">
        <main className="prx-main">
          <section className="prx-card">
            <h2 className="prx-label">Configure</h2>
            <div className="prx-grid">
              <label className="prx-field">
                <span className="prx-label">Repository</span>
                <select
                  className="prx-select"
                  value={repo}
                  onChange={(e) => {
                    setRepo(e.target.value)
                    setRevision('')
                  }}
                >
                  <option value="">Select a repository…</option>
                  <option value={REPO}>{REPO}</option>
                </select>
              </label>
              <label className="prx-field">
                <span className="prx-label">Revision</span>
                <select
                  className="prx-select"
                  value={revision}
                  disabled={!repo}
                  onChange={(e) => setRevision(e.target.value)}
                >
                  <option value="">Select a revision…</option>
                  {repo && <option value={PIN}>{SHORT_PIN} (MIT license)</option>}
                </select>
              </label>
            </div>

            <label className="prx-field">
              <span className="prx-label">Requirement</span>
              <textarea
                className="prx-textarea"
                aria-label="Requirement"
                rows={3}
                value={request}
                onChange={(e) => updateRequest(e.target.value)}
                spellCheck={false}
              />
              <span className="prx-hint">
                20-200 chars, ASCII letters/digits/space/comma/period/hyphen, must mention fortnight
                and fn, max word length 18.
              </span>
            </label>

            <div className="prx-field">
              <span className="prx-label">Examples</span>
              {examples.map((ex, i) => (
                <div className="prx-example-row" key={i}>
                  <input
                    className="prx-input prx-mono"
                    value={ex.input}
                    placeholder="2 fortnights"
                    aria-label={`Input ${i + 1}`}
                    onChange={(e) => setExample(i, { input: e.target.value })}
                  />
                  <span className="prx-arrow">=&gt;</span>
                  <input
                    className="prx-input prx-mono"
                    value={ex.expected}
                    placeholder="2419200000"
                    inputMode="numeric"
                    aria-label={`Expected ${i + 1}`}
                    onChange={(e) => setExample(i, { expected: e.target.value })}
                  />
                  <button
                    type="button"
                    className="prx-btn prx-btn-ghost"
                    disabled={examples.length <= 2}
                    onClick={() => {
                      setConsent(false)
                      setExamples((xs) => xs.filter((_, j) => j !== i))
                    }}
                  >
                    Remove
                  </button>
                </div>
              ))}
              <button
                type="button"
                className="prx-btn prx-btn-ghost"
                disabled={examples.length >= 5}
                onClick={() => {
                  setConsent(false)
                  setExamples((xs) => [...xs, { input: '', expected: '' }])
                }}
              >
                Add example
              </button>
            </div>

            <div className="prx-field">
              <span className="prx-label">Pool grant</span>
              {pools.length === 0 ? (
                owner ? (
                  <button type="button" className="prx-btn" onClick={link}>
                    Connect compute
                  </button>
                ) : (
                  <span className="prx-hint">No compute linked.</span>
                )
              ) : (
                <select
                  className="prx-select"
                  aria-label="Pool grant"
                  value={poolId ? `${poolId}:${poolGen}` : ''}
                  onChange={(e) => {
                    const [id, gen] = e.target.value.split(':')
                    updatePool(id, Number(gen))
                  }}
                >
                  <option value="">Select a pool…</option>
                  {pools.map((p) => (
                    <option key={`${p.id}:${p.generation}`} value={`${p.id}:${p.generation}`}>
                      {p.name} — {p.status} (gen {p.generation})
                    </option>
                  ))}
                </select>
              )}
              {owner && pools.length > 0 && readyPools.length === 0 && (
                <button type="button" className="prx-btn" onClick={link}>
                  Connect compute
                </button>
              )}
              {readyPool && (
                <span className="prx-hint">
                  Ready grant {readyPool.name}, generation {readyPool.generation}. Simulated pool;
                  authorization only.
                </span>
              )}
            </div>

            <label
              className={`prx-checkbox ${!owner || !readyPool || !list?.enabled ? 'prx-checkbox--disabled' : ''}`}
            >
              <input
                type="checkbox"
                checked={consent}
                disabled={!owner || !readyPool || !list?.enabled}
                onChange={(e) => setConsent(e.target.checked)}
              />
              <span>
                Mistral Vibe Pro receives your public request, examples, and pinned source. Do not
                enter private data. No GitHub writes; nothing is pushed.
              </span>
            </label>
            <p className="prx-hint">Enabled means one run per launch.</p>
            {!owner && (
              <p className="prx-hint">Disclosure requires an owner profile (e.g. atlas-owner).</p>
            )}
            {owner && !readyPool && (
              <p className="prx-hint">Disclosure unlocks once a ready pool grant is selected.</p>
            )}

            {formError && <p className="prx-error">{formError}</p>}

            <div className="prx-actions">
              <button
                type="button"
                className="prx-btn prx-btn-primary"
                disabled={!canPrepare}
                onClick={prepareRun}
              >
                {posting ? 'Preparing…' : 'Prepare run'}
              </button>
            </div>
            {!canPrepare && (
              <div className="prx-disabled-note">
                <p className="prx-label">To launch a real public run</p>
                <p className="prx-hint">
                  Start controller:{' '}
                  <code className="prx-mono">RELAY_PUBLIC_AGENT=confirm ./demo --cloud</code>, then{' '}
                  <code className="prx-mono">RUN &lt;id&gt;</code> (one run per controller start).
                </p>
              </div>
            )}
          </section>
        </main>

        <aside className="prx-side">
          <section className="prx-card">
            <h2 className="prx-label">Next action</h2>
            <ol className="prx-steps">
              <li className={readyPool ? 'prx-step prx-step--done' : 'prx-step'}>
                {readyPool ? 'Grant ready' : 'Connect compute and pick a ready grant'}
              </li>
              <li className={consent ? 'prx-step prx-step--done' : 'prx-step'}>
                {consent ? 'Disclosure accepted' : 'Accept the public-only model disclosure'}
              </li>
              <li className="prx-step">
                Prepare run, then confirm with RUN &lt;id&gt; in the terminal
              </li>
            </ol>
          </section>
          {runsList}
        </aside>
      </div>

      <footer className="prx-foot">
        Local checks &middot; actual cloud agent &middot; simulated pool &middot; never pushes
      </footer>
    </div>
  )
}
