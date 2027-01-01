import { Trail } from './components/ui/breadcrumb'
import { Loading } from './components/ui/skeleton'
import { EmptyState, ErrorState } from './ui'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  TableBody,
} from './components/ui/table'
import { Textarea } from './components/ui/textarea'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { SectionTabs } from './SectionTabs'
import { preferredPool } from './defaultCompute'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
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
type CodeAttempt = Result & { number: number }
type RepairResult = { attempts: CodeAttempt[]; passed: boolean }
type RunDetail = {
  id: string
  status: string
  body: {
    kind?: string
    max_attempts?: number
    repo: string
    revision: string
    request: string
    examples: { input: string; expected: number }[]
    pool_id: string
    pool_generation: number
  }
  created_at: string
  result: Result | RepairResult | null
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
const CODE_EXAMPLE_RE = /^-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn|ftn|fnt|fnite)$/i
const EXAMPLE_RE = /^-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn)$/i
const MAX_EXPECTED = 2_000_000_000_000

function requestError(v: string): string | null {
  if (v.length < 20 || v.length > 200) return 'Requirement must be 20-200 characters.'
  if (!REQUEST_RE.test(v)) return 'Only ASCII letters, digits, spaces, comma, period, hyphen.'
  if (!v.toLowerCase().includes('fortnight')) return 'Requirement must include "fortnight".'
  if (!/\bfn\b/i.test(v)) return 'Requirement must include "fn" as a separate word.'
  if (v.split(' ').some((w) => w.length > 18)) return 'No word may exceed 18 characters.'
  return null
}

function exampleError(input: string, expected: string, attemptCap: number): string | null {
  if (!(attemptCap > 0 ? CODE_EXAMPLE_RE : EXAMPLE_RE).test(input.trim()))
    return 'Input must look like "2 fortnights" or "0.5fn".'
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

  const [attemptCap, setAttemptCap] = useState<number>(0)
  const [viewed, setViewed] = useState<number | null>(null)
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

  // Default a new form once. Later polls must never replace a changed grant.
  useEffect(() => {
    if (rid || autoPoolRef.current || !pools.length) return
    autoPoolRef.current = true
    const initialPool = preferredPool(profile, readyPools)
    if (initialPool && !poolId) {
      setPoolId(initialPool.id)
      setPoolGen(initialPool.generation)
    }
  }, [profile, rid, readyPools, pools, poolId])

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
    const reqErr = requestError(request.trim())
    if (reqErr) return setFormError(reqErr)
    if (examples.length < 2 || examples.length > 5)
      return setFormError('Provide between 2 and 5 examples.')
    if (attemptCap > 0) {
      const extras = new Set(
        examples
          .map((ex) => ex.input.trim().toLowerCase())
          .map((s) => s.match(/(ftn|fnt|fnite)$/)?.[1])
          .filter((a): a is string => Boolean(a)),
      )
      if (extras.size > 1) {
        setFormError(
          'Examples may introduce at most one extra shorthand alias from ftn, fnt, fnite.',
        )
        return
      }
    }
    const seen = new Set<string>()
    for (const ex of examples) {
      const err = exampleError(ex.input, ex.expected, attemptCap)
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
        ...(attemptCap > 0 ? { kind: 'code', max_attempts: attemptCap } : {}),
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
          <Badge
            variant={list.enabled ? 'info' : 'neutral'}
            className={`prx-badge ${list.enabled ? 'prx-badge--on' : 'prx-badge--off'}`}
          >
            {list.enabled ? 'cloud preview enabled' : 'history only'}
          </Badge>
        )}
      </div>
      {listError ? (
        <ErrorState compact title={listError} />
      ) : !list ? (
        <Loading>Loading runs…</Loading>
      ) : list.runs.length === 0 ? (
        <EmptyState compact title="No runs yet." />
      ) : null}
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
                <Badge
                  variant={statusTone(r.status)}
                  className={`prx-badge prx-badge--${r.status}`}
                >
                  {STATUS_LABEL[r.status] ?? r.status}
                </Badge>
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
    const attempts: CodeAttempt[] =
      r == null || r.result == null
        ? []
        : 'attempts' in r.result
          ? r.result.attempts
          : [{ ...(r.result as Result), number: 1 }]
    const latest: CodeAttempt | null =
      attempts.length > 0 ? (attempts[attempts.length - 1] ?? null) : null
    const result: CodeAttempt | null =
      viewed == null ? latest : (attempts.find((a) => a.number === viewed) ?? latest)
    const cap = r?.body.max_attempts ?? 1
    const selected = result
    const selectedFailed = selected ? selected.checks.filter((c) => !c.passed) : []
    const viewingOlder = selected != null && latest != null && selected.number !== latest.number
    const selectedNote =
      selected == null
        ? 'No draft selected yet.'
        : viewingOlder && latest != null && r?.status === 'verified'
          ? `Viewing draft #${selected.number} (${selected.passed ? 'passed' : 'failed'}). Export uses verified draft #${latest.number}.`
          : `Inspecting draft #${selected.number} — ${selected.passed ? 'passed' : 'failed'}.`
    const passed = result ? result.checks.filter((c) => c.passed).length : 0
    return (
      <div className="prx-root">
        <header className="prx-header">
          <Trail
            items={[
              { label: 'Projects', href: '#/projects', ariaLabel: 'Back to projects' },
              { label: 'Run' },
            ]}
          />
          <h1 className="prx-title">Repository change</h1>
          <span className="prx-profile prx-mono">{profile}</span>
        </header>

        {detailError && <ErrorState compact={!!r} title={detailError} />}
        {!r && !detailError && <Loading>Loading run…</Loading>}

        {r && (
          <div className="prx-columns">
            <section className="prx-main">
              <section className={`prx-status prx-status--${r.status}`}>
                <span className="prx-label">Status</span>
                <Badge variant={statusTone(r.status)} className="prx-status-text">
                  {STATUS_LABEL[r.status] ?? r.status}
                </Badge>
                {r.status === 'awaiting_agent' && (
                  <p className="prx-run-confirm">
                    Type in the controller terminal:
                    <code className="prx-mono prx-run-cmd">RUN {r.id}</code>
                  </p>
                )}
                {r.note && <p className="prx-note">{r.note}</p>}
              </section>

              {r.body.kind === 'code' && (
                <section className="prx-repair" aria-label="Repair attempts">
                  <p className="prx-repair-status">
                    {attempts.length} of {cap} drafts recorded
                  </p>
                  {r.status === 'awaiting_agent' && (
                    <p className="prx-hint">
                      Confirm up to {cap} Vibe sessions in the terminal. No requests have been sent.
                    </p>
                  )}
                  {attempts.length === 0 ? (
                    <EmptyState
                      compact
                      title={
                        r.status === 'awaiting_agent' || r.status === 'running'
                          ? 'Drafts will appear here as the run produces them.'
                          : 'No drafts were recorded for this run.'
                      }
                    />
                  ) : (
                    <>
                      <div className="prx-repair-list" role="group" aria-label="Draft selector">
                        {attempts.map((a) => {
                          const failed = a.checks.filter((c) => !c.passed).length
                          const active = (viewed ?? latest?.number) === a.number
                          return (
                            <Button
                              variant="plain"
                              key={a.number}
                              type="button"
                              className={
                                'prx-review-button ' + (a.passed ? 'prx-pass' : 'prx-fail')
                              }
                              aria-pressed={active}
                              onClick={() => {
                                setViewed(a.number)
                                setTab('checks')
                              }}
                            >
                              #{a.number} {a.passed ? 'passed' : 'failed'} ·{' '}
                              {a.checks.length - failed}/{a.checks.length} checks ·{' '}
                              {a.agent.elapsed_ms} ms
                            </Button>
                          )
                        })}
                      </div>
                      {viewingOlder && latest != null && (
                        <Button
                          variant="plain"
                          type="button"
                          className="prx-review-button"
                          onClick={() => setViewed(null)}
                        >
                          Follow latest (#{latest.number ?? '?'})
                        </Button>
                      )}
                      <p className="prx-repair-selected">{selectedNote}</p>
                      {selected != null && !selected.passed && (
                        <>
                          <ul className="prx-repair-failures">
                            {selectedFailed.slice(0, 4).map((c, i) => (
                              <li key={i}>
                                input {c.input} · expected{' '}
                                {c.expected == null ? 'undefined' : String(c.expected)} · actual{' '}
                                {c.after == null ? 'undefined' : String(c.after)}
                              </li>
                            ))}
                            {selectedFailed.length > 4 && (
                              <li>…and {selectedFailed.length - 4} more</li>
                            )}
                          </ul>
                          {r.status !== 'verified' && (
                            <p className="prx-hint">Only a verified draft can be exported.</p>
                          )}
                        </>
                      )}
                    </>
                  )}
                </section>
              )}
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
                    <dt>Draft time</dt>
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
                  <SectionTabs<'diff' | 'checks'>
                    label="Candidate review"
                    value={tab}
                    onChange={setTab}
                    listClass="prx-tabs"
                    triggerClass="prx-tab"
                    items={[
                      { id: 'diff', label: 'Diff' },
                      { id: 'checks', label: 'Checks' },
                    ]}
                  >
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
                      <div
                        className="prx-table-wrap"
                        role="region"
                        aria-label="Check results"
                        tabIndex={0}
                      >
                        <Table className="prx-table">
                          <TableHeader>
                            <TableRow>
                              <TableHead>Group</TableHead>
                              <TableHead>Input</TableHead>
                              <TableHead>Expected</TableHead>
                              <TableHead>Before</TableHead>
                              <TableHead>After</TableHead>
                              <TableHead>Passed</TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {result.checks.map((c, i) => (
                              <TableRow key={i}>
                                <TableCell>{c.group}</TableCell>
                                <TableCell className="prx-mono">{c.input}</TableCell>
                                <TableCell className="prx-mono">{cell(c.expected)}</TableCell>
                                <TableCell className="prx-mono">{cell(c.before)}</TableCell>
                                <TableCell className="prx-mono">{cell(c.after)}</TableCell>
                                <TableCell>{c.passed ? 'yes' : 'no'}</TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    )}
                  </SectionTabs>
                </section>
              )}
            </section>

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
                  <Button
                    variant="default"
                    type="button"
                    className="prx-btn prx-btn-primary"
                    onClick={exportDraft}
                  >
                    Export PR draft
                  </Button>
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
          Local checks &middot; cloud generation requires approval &middot; simulated pool &middot;
          never pushes
        </footer>
      </div>
    )
  }

  return (
    <div className="prx-root">
      <header className="prx-header">
        <Trail
          items={[
            { label: 'Projects', href: '#/projects', ariaLabel: 'Back to projects' },
            { label: 'Configure' },
          ]}
        />
        <h1 className="prx-title">Repository change</h1>
        <span className="prx-profile prx-mono">{profile}</span>
      </header>

      <div className="prx-columns">
        <section className="prx-main">
          <section className="prx-card">
            <h2 className="prx-label">Configure</h2>
            <div className="prx-grid">
              <label className="prx-field">
                <span className="prx-label">Repository</span>
                <NativeSelect
                  className="prx-select"
                  value={repo}
                  onChange={(e) => {
                    setRepo(e.target.value)
                    setConsent(false)
                    setRevision('')
                  }}
                >
                  <NativeSelectOption value="">Select a repository…</NativeSelectOption>
                  <NativeSelectOption value={REPO}>{REPO}</NativeSelectOption>
                </NativeSelect>
              </label>
              <label className="prx-field">
                <span className="prx-label">Revision</span>
                <NativeSelect
                  className="prx-select"
                  value={revision}
                  disabled={!repo}
                  onChange={(e) => {
                    setRevision(e.target.value)
                    setConsent(false)
                  }}
                >
                  <NativeSelectOption value="">Select a revision…</NativeSelectOption>
                  {repo && (
                    <NativeSelectOption value={PIN}>{SHORT_PIN} (MIT license)</NativeSelectOption>
                  )}
                </NativeSelect>
              </label>
            </div>

            <label className="prx-field">
              <span className="prx-label">Requirement</span>
              <Textarea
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
              <label className="prx-label" htmlFor="prx-attempt-cap">
                Test feedback
              </label>
              <NativeSelect
                id="prx-attempt-cap"
                className="prx-select"
                value={attemptCap}
                disabled={posting}
                onChange={(e) => {
                  setAttemptCap(Number(e.target.value))
                  setConsent(false)
                  setFormError(null)
                }}
              >
                <NativeSelectOption value={0}>One draft with examples</NativeSelectOption>
                <NativeSelectOption value={1}>Withhold examples, no repairs</NativeSelectOption>
                <NativeSelectOption value={2}>Allow one repair</NativeSelectOption>
                <NativeSelectOption value={3}>Allow up to two repairs</NativeSelectOption>
              </NativeSelect>
              {attemptCap > 0 && (
                <p className="prx-hint">
                  Keep examples out of the first prompt. Add one optional alias (ftn, fnt or fnite).
                  For example, 2ftn should give 2419200000 ms. Stop at {attemptCap} Vibe sessions or
                  sooner on a pass, repeat or error.
                </p>
              )}
            </div>
            <div className="prx-field">
              <span className="prx-label">Examples</span>
              {examples.map((ex, i) => (
                <div className="prx-example-row" key={i}>
                  <Input
                    className="prx-input prx-mono"
                    value={ex.input}
                    placeholder="2 fortnights"
                    aria-label={`Input ${i + 1}`}
                    onChange={(e) => setExample(i, { input: e.target.value })}
                  />
                  <span className="prx-arrow">=&gt;</span>
                  <Input
                    className="prx-input prx-mono"
                    value={ex.expected}
                    placeholder="2419200000"
                    inputMode="numeric"
                    aria-label={`Expected ${i + 1}`}
                    onChange={(e) => setExample(i, { expected: e.target.value })}
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="prx-btn prx-btn-ghost"
                    disabled={examples.length <= 2}
                    onClick={() => {
                      setConsent(false)
                      setExamples((xs) => xs.filter((_, j) => j !== i))
                    }}
                  >
                    Remove
                  </Button>
                </div>
              ))}
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="prx-btn prx-btn-ghost"
                disabled={examples.length >= 5}
                onClick={() => {
                  setConsent(false)
                  setExamples((xs) => [...xs, { input: '', expected: '' }])
                }}
              >
                Add example
              </Button>
            </div>

            <div className="prx-field">
              <span className="prx-label">Pool grant</span>
              {pools.length === 0 ? (
                owner ? (
                  <Button type="button" className="prx-btn" onClick={link}>
                    Connect compute
                  </Button>
                ) : (
                  <span className="prx-hint">No compute linked.</span>
                )
              ) : (
                <NativeSelect
                  className="prx-select"
                  aria-label="Pool grant"
                  value={poolId ? `${poolId}:${poolGen}` : ''}
                  onChange={(e) => {
                    const [id, gen] = e.target.value.split(':')
                    updatePool(id, Number(gen))
                  }}
                >
                  <NativeSelectOption value="">Select a pool…</NativeSelectOption>
                  {pools.map((p) => (
                    <NativeSelectOption
                      key={`${p.id}:${p.generation}`}
                      value={`${p.id}:${p.generation}`}
                    >
                      {p.name} — {p.status} (gen {p.generation})
                    </NativeSelectOption>
                  ))}
                </NativeSelect>
              )}
              {owner && pools.length > 0 && readyPools.length === 0 && (
                <Button type="button" className="prx-btn" onClick={link}>
                  Connect compute
                </Button>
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
              <Input
                type="checkbox"
                checked={consent}
                disabled={!owner || !readyPool || !list?.enabled}
                onChange={(e) => setConsent(e.target.checked)}
              />
              <span>
                {attemptCap === 0
                  ? 'One Vibe Pro session receives the source, request and examples.'
                  : `Up to ${attemptCap} Vibe Pro sessions. First draft uses the request and source. Repairs use the last draft and failing inputs with expected and actual results.`}{' '}
                Cloud model · Public data only · Simulated pool · No GitHub writes.
              </span>
            </label>
            <p className="prx-hint">
              One run per controller launch. Each draft uses one Vibe session with up to 8 turns.
            </p>
            {!owner && (
              <p className="prx-hint">Disclosure requires an owner profile (e.g. atlas-owner).</p>
            )}
            {owner && !readyPool && (
              <p className="prx-hint">Disclosure unlocks once a ready pool grant is selected.</p>
            )}

            {formError && <p className="prx-error" role="alert">{formError}</p>}

            <div className="prx-actions">
              <Button
                variant="default"
                type="button"
                className="prx-btn prx-btn-primary"
                disabled={!canPrepare}
                onClick={prepareRun}
              >
                {posting ? 'Preparing…' : 'Prepare run'}
              </Button>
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
        </section>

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
        Local checks &middot; cloud generation requires approval &middot; simulated pool &middot;
        never pushes
      </footer>
    </div>
  )
}
