import { Trail } from './components/ui/breadcrumb'
import { Loading } from './components/ui/skeleton'
import { EmptyState, ErrorState } from './ui'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import { Textarea } from './components/ui/textarea'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { ConfirmScope } from './RelayDialog'
import { preferredPool } from './defaultCompute'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import './catalog.css'
import { BriefCreate, type BriefOffer } from './BriefTask'
import { NextCreate, type NextOffer } from './NextFlow'
import { ShopCreate, type ShopOffer } from './ShopRun'
import { FormImport } from './FormTask'
import { GitHubPicker, type BookmarkRow, type Pin } from './GitHubPicker'
import { Bookmark, ExternalLink, ShieldCheck } from 'lucide-react'

type Pool = { id: string; name: string; status: string; generation: number }
type CatalogProps = {
  briefGate?: BriefOffer
  nextFlow?: NextOffer
  shop?: ShopOffer
  currentPair?: import('./AgentBinding').AgentPair
  forms?: boolean | 'app' | 'journey' | 'pages'
  profile: string
  pools: readonly Pool[]
  busy: boolean
  link: () => void
  rid?: string
}
type ImportedSource = {
  repo: string
  revision: string
  path: string
  sha256: string
  fields: Record<string, string>
  license_path: string
}
type CatalogSource = {
  repo: string
  revision: string
  path: string
  text: string
  license: string
  license_path: string
  sha256: string
}
type Rules = { required: string; forbidden: string; limit: number }
type CatalogBody = {
  kind: string
  repo: string
  revision: string
  path: string
  sha256: string
  field: string
  request: string
  rules: Rules
  max_attempts: number
  pool_id: string
  pool_generation: number
  consent: boolean
  source?: CatalogSource
}
type Check = { name: string; passed: boolean; detail: string }
type Agent = {
  model: string
  version: string
  elapsed_ms: number
  cost_usd: number
  steps: number
  usage: Record<string, number>
}
type Attempt = {
  source: string
  sha256: string
  base_sha256: string
  diff: string
  proposal: string
  checks: Check[]
  passed: boolean
  agent: Agent
  number: number
}
type Status = 'awaiting_agent' | 'running' | 'held' | 'verified' | 'rejected'
type RunRow = {
  id: string
  status: Status
  body: CatalogBody
  result: { attempts: Attempt[]; passed: boolean } | null
  note: string
  created_at: string
}
type Grant = { id: string; generation: number }

const TEXT = /^[A-Za-z0-9 .,!?:;()\/'-]+$/
const REQUEST = /^[A-Za-z0-9 ,.-]{20,200}$/
const RULE = /^[A-Za-z0-9 .-]{1,36}$/
const ACTIVE = new Set<Status>(['awaiting_agent', 'running'])
const has = (object: object, key: string) => Object.prototype.hasOwnProperty.call(object, key)
const message = (error: unknown) =>
  error instanceof Error ? error.message : 'The request could not be completed.'

function sourceKey(source: { repo: string; revision: string; path: string }): string {
  return `${source.repo}@${source.revision}:${source.path}`
}

function originalValue(body: CatalogBody): string {
  if (!body.source) return ''
  try {
    const parsed: unknown = JSON.parse(body.source.text)
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) {
      const value = (parsed as Record<string, unknown>)[body.field]
      return typeof value === 'string' ? value : ''
    }
  } catch {
    return ''
  }
  return ''
}

export function Catalog({
  profile,
  pools,
  busy,
  link,
  rid,
  currentPair,
  briefGate,
  nextFlow,
  shop,
  forms = false,
}: CatalogProps) {
  const owner = profile.endsWith('-owner')
  const tenant = profile.replace(/-[a-z]+$/, '') || 'local'
  const [sources, setSources] = useState<ImportedSource[]>([])
  const [runs, setRuns] = useState<RunRow[]>([])
  const [runsError, setRunsError] = useState('')
  const [enabled, setEnabled] = useState(false)
  const [textOnly, setTextOnly] = useState(false)
  const [account, setAccount] = useState(false)
  const [pins, setPins] = useState<BookmarkRow[]>([])
  const [manual, setManual] = useState(false)
  const [canRun, setCanRun] = useState(false)
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [repo, setRepo] = useState('')
  const [revision, setRevision] = useState('')
  const [path, setPath] = useState('')
  const [importConsent, setImportConsent] = useState(false)
  const [importOpen, setImportOpen] = useState<boolean | null>(null)
  const [selectedSha, setSelectedSha] = useState('')
  const [field, setField] = useState('description')
  const [request, setRequest] = useState(
    'Explain how the extension helps users edit configuration files. Use plain English.',
  )
  const [required, setRequired] = useState('settings.json')
  const [forbidden, setForbidden] = useState('capabilities')
  const [limit, setLimit] = useState(88)
  const [repair, setRepair] = useState(false)
  const [publicConsent, setPublicConsent] = useState(false)
  const [reviewScope, review] = useState<string | null>(null)
  const [grant, setGrant] = useState<Grant | null>(null)
  const [row, setRow] = useState<RunRow | null>(null)
  const [detailNonce, setDetailNonce] = useState(0)
  const [selectedAttempt, setSelectedAttempt] = useState<number | null>(null)
  const [exporting, setExporting] = useState(false)
  const [exportMessage, setExportMessage] = useState('')
  const titleRef = useRef<HTMLHeadingElement>(null)
  const focusTitle = useRef(false)
  const importKey = useRef('')
  const runKey = useRef('')
  const autoPool = useRef(false)
  const locked = busy || pending

  const api = useCallback(
    async <T,>(url: string, method = 'GET', body?: unknown, key?: string, permit?:string): Promise<T> => {
      const response = await fetch(url, {
        method,
        headers: {
          'X-Relay-Profile': profile,
          ...(permit && url==='/api/workstreams'?{'X-Relay-Next-Permit':permit,'X-Relay-Reviewed':(body as {source_ref:string}).source_ref}:{}),
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
          ...(key ? { 'Idempotency-Key': key } : {}),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      })
      if (!response.ok) {
        let detail = ''
        try {
          const data: unknown = await response.json()
          if (
            typeof data === 'object' &&
            data !== null &&
            'detail' in data &&
            typeof (data as { detail: unknown }).detail === 'string'
          ) {
            detail = (data as { detail: string }).detail
          }
        } catch {}
        throw new Error(detail || `Request failed with HTTP ${response.status}.`)
      }
      return (await response.json()) as T
    },
    [profile],
  )

  const reload = useCallback(async () => {
    setError('')
    setRunsError('')
    const [imported, listed] = await Promise.allSettled([
      api<{
        enabled: boolean
        sources: ImportedSource[]
        github_account: boolean
        pins: BookmarkRow[]
      }>('/api/repository/imports'),
      api<{ enabled: boolean; runs: RunRow[] }>('/api/repository'),
    ])
    if (imported.status === 'fulfilled') {
      setEnabled(imported.value.enabled)
      setAccount(imported.value.github_account)
      setPins(imported.value.pins ?? [])
      setSources(imported.value.sources)
    } else {
      setError(message(imported.reason))
      setEnabled(false)
      setCanRun(false)
    }
    if (listed.status === 'fulfilled') {
      setRuns(listed.value.runs.filter((run) => run.body.kind === 'catalog').slice(0, 20))
      setCanRun(listed.value.enabled)
    } else {
      setRunsError(message(listed.reason))
      setEnabled(false)
      setCanRun(false)
    }
  }, [api, profile])

  useEffect(() => {
    if (rid) return
    setLoading(true)
    void reload().finally(() => setLoading(false))
  }, [rid, reload])

  useEffect(() => {
    if (!rid) return
    let active = true
    let timer: number | undefined
    const load = async () => {
      try {
        const next = await api<RunRow>(`/api/repository/${encodeURIComponent(rid)}`)
        if (!active) return
        if (next.body.kind !== 'catalog') {
          window.location.replace('#/projects/repo/' + next.id)
          return
        }
        setRow(next)
        setError('')
        if (ACTIVE.has(next.status)) timer = window.setTimeout(load, 1500)
      } catch (cause) {
        if (!active) return
        setError(message(cause))
        timer = window.setTimeout(load, 3000)
      } finally {
        if (active) setLoading(false)
      }
    }
    setRow(null)
    setError('')
    setLoading(true)
    void load()
    return () => {
      active = false
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [rid, api, detailNonce])

  useEffect(() => {
    const initial = !autoPool.current && pools.length
      ? preferredPool(profile, pools.filter((pool) => pool.status === 'ready'))
      : undefined
    if (pools.length) autoPool.current = true
    setGrant((current) => {
      if (current) {
        const match = pools.find((pool) => pool.id === current.id)
        return match && match.generation === current.generation ? current : null
      }
      return initial ? { id: initial.id, generation: initial.generation } : null
    })
  }, [pools, profile])

  const selected = sources.find((source) => sourceKey(source) === selectedSha) ?? sources[0]
  const selectedKey = selected ? sourceKey(selected) : ''
  useEffect(() => {
    if (selected)
      setField(
        has(selected.fields, 'description')
          ? 'description'
          : (Object.keys(selected.fields)[0] ?? ''),
      )
  }, [selectedKey])
  useEffect(() => {
    setPublicConsent(false)
    review(null)
    runKey.current = ''
  }, [
    field,
    request,
    required,
    forbidden,
    limit,
    repair,
    selectedKey,
    selected?.sha256,
    profile,
    grant?.id,
    grant?.generation,
  ])
  useEffect(() => {
    setImportConsent(false)
    importKey.current = ''
  }, [repo, revision, path])

  const currentValue = selected && has(selected.fields, field) ? (selected.fields[field] ?? '') : ''
  const requiredNorm = required.trim().replace(/\s+/g, ' ')
  const forbiddenNorm = forbidden.trim().replace(/\s+/g, ' ')
  const rulesValid =
    RULE.test(requiredNorm) &&
    RULE.test(forbiddenNorm) &&
    /[A-Za-z]/.test(requiredNorm) &&
    /[A-Za-z]/.test(forbiddenNorm) &&
    !requiredNorm.toLowerCase().includes(forbiddenNorm.toLowerCase()) &&
    Number.isInteger(limit) &&
    limit >= 10 &&
    limit <= 180 &&
    limit >= requiredNorm.length
  const originalValid =
    currentValue.length >= 1 && currentValue.length <= 320 && TEXT.test(currentValue)
  const grantedPool = grant
    ? pools.find(
        (pool) =>
          pool.id === grant.id && pool.generation === grant.generation && pool.status === 'ready',
      )
    : undefined

  let prepareReason = ''
  if (!canRun)
    prepareReason =
      'Start a fresh controller with RELAY_PUBLIC_AGENT=confirm in a terminal. Each session allows one run.'
  else if (!owner) prepareReason = 'Only the owner role can prepare a run.'
  else if (!selected) prepareReason = 'Import and select a UI text file first.'
  else if (!currentValue || !originalValid)
    prepareReason = 'The selected field must contain 1–320 characters of safe plain ASCII text.'
  else if (!REQUEST.test(request))
    prepareReason = 'Request must be 20–200 allowed ASCII characters.'
  else if (!rulesValid) prepareReason = 'Check the requirement rules and character limit.'
  else if (!grantedPool || !grant)
    prepareReason = 'Select a ready compute pool at its exact generation.'
  else if (!publicConsent) prepareReason = 'Confirm the public-only Mistral Vibe Pro scope.'
  else if (locked) prepareReason = 'Wait for the current operator action to finish.'
  let importReason = ''
  if (!enabled) importReason = 'Public import is not enabled.'
  else if (!owner) importReason = 'Only the workspace owner can import a file.'
  else if (!repo || !revision || !path) importReason = 'Repository, commit, and file are required.'
  else if (!importConsent) importReason = 'Confirm reading this public file and its MIT notice.'
  else if (locked) importReason = 'Wait for the current operator action to finish.'

  function pick(pin: Pin | null) {
    setError('')
    setRepo(pin?.repo ?? '')
    setRevision(pin?.revision ?? '')
    setPath(pin?.path ?? '')
    setImportConsent(false)
    importKey.current = ''
  }

  async function unpin(pin: BookmarkRow) {
    if (locked) return
    setPending(true)
    setError('')
    try {
      const next = await api<{ pins: BookmarkRow[] }>(
        '/api/repository/github/unpin',
        'POST',
        { ...pin, consent: true },
        'relay.ui1:' + tenant + ':owner:' + crypto.randomUUID(),
      )
      setPins(next.pins)
    } catch (err) {
      setError(message(err))
    } finally {
      setPending(false)
    }
  }

  async function importRepository(event: FormEvent) {
    event.preventDefault()
    if (importReason) return
    if (!importKey.current) importKey.current = `relay.ui1:${tenant}:owner:${crypto.randomUUID()}`
    setPending(true)
    setError('')
    try {
      const imported = await api<ImportedSource>(
        '/api/repository/import',
        'POST',
        { repo, revision, path, consent: true },
        importKey.current,
      )
      setSources((current) => [
        ...current.filter(
          (item) => !(item.repo === repo && item.revision === revision && item.path === path),
        ),
        imported,
      ])
      setSelectedSha(sourceKey(imported))
      focusTitle.current = true
      setImportOpen(false)
      setField(
        has(imported.fields, 'description')
          ? 'description'
          : (Object.keys(imported.fields)[0] ?? ''),
      )
    } catch (cause) {
      setError(message(cause))
    } finally {
      setPending(false)
    }
  }

  // The confirmation can remain open across a controller refresh. Never submit
  // the updated scope on the strength of the original confirmation.
  const proposal: CatalogBody | null =
    selected && grant && !prepareReason
      ? {
          kind: 'catalog',
          repo: selected.repo,
          revision: selected.revision,
          path: selected.path,
          sha256: selected.sha256,
          field,
          request,
          rules: { required: requiredNorm, forbidden: forbiddenNorm, limit },
          max_attempts: repair ? 2 : 1,
          pool_id: grant.id,
          pool_generation: grant.generation,
          consent: true,
        }
      : null
  const scope = proposal ? JSON.stringify([profile, proposal]) : null
  useEffect(() => {
    if (reviewScope && scope !== reviewScope) review(null)
  }, [scope, reviewScope])

  async function prepareRun() {
    if (!proposal || !scope || scope !== reviewScope || prepareReason) return
    review(null)
    if (!runKey.current) runKey.current = `relay.ui1:${tenant}:owner:${crypto.randomUUID()}`
    setPending(true)
    setError('')
    try {
      const created = await api<{ id: string }>('/api/repository', 'POST', proposal, runKey.current)
      window.location.hash = `/projects/catalog/${created.id}`
    } catch (cause) {
      setError(message(cause))
    } finally {
      setPending(false)
    }
  }

  async function downloadDraft() {
    if (!row || row.status !== 'verified') return
    setExporting(true)
    setExportMessage('')
    try {
      const response = await fetch(`/api/repository/${encodeURIComponent(row.id)}/draft`, {
        headers: { 'X-Relay-Profile': profile },
      })
      if (!response.ok) throw new Error(`Draft download failed with HTTP ${response.status}.`)
      const url = URL.createObjectURL(await response.blob())
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${row.id}-draft.zip`
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
      setExportMessage('PR draft ZIP downloaded.')
    } catch (cause) {
      setExportMessage(message(cause))
    } finally {
      setExporting(false)
    }
  }

  const attempts = row?.result?.attempts ?? []
  const attempt =
    attempts.find((item) => item.number === selectedAttempt) ?? attempts[attempts.length - 1]
  const importVisible = importOpen ?? sources.length === 0
  const browse = enabled && owner && !manual
  useEffect(() => {
    if (!focusTitle.current || !titleRef.current) return
    focusTitle.current = false
    titleRef.current.focus({ preventScroll: true })
    window.scrollTo({ top: 0 })
  }, [importVisible])

  if (rid)
    return (
      <section className="catx">
        <Trail
          className="catx-breadcrumb"
          items={[
            { label: 'Projects', href: '#/projects', ariaLabel: 'Back to projects' },
            { label: 'UI text', href: '#/projects/catalog' },
            { label: 'Run' },
          ]}
        />
        <div className="catx-heading">
          <div>
            <p className="catx-eyebrow">Software Factory · public text</p>
            <h1>Repository changes</h1>
          </div>
          <div className="catx-actions">
            <Button asChild>
              <a className="catx-button catx-secondary" href="#/projects/catalog">
                Back to runs
              </a>
            </Button>
            <Button
              className="catx-button catx-secondary"
              type="button"
              onClick={() => setDetailNonce((n) => n + 1)}
            >
              Reload
            </Button>
          </div>
        </div>
        {error ? (
          <ErrorState compact={!!row} title={error} />
        ) : loading && !row ? (
          <Loading>Loading run…</Loading>
        ) : null}
        {row && (
          <>
            <section className="catx-panel catx-status" aria-live="polite">
              <div>
                <span className="catx-label">Status</span>
                <Badge variant={statusTone(row.status)}>{row.status.replace(/_/g, ' ')}</Badge>
              </div>
              <div>
                <span className="catx-label">Run ID</span>
                <code>{row.id}</code>
              </div>
              <div>
                <span className="catx-label">Created</span>
                <span>{new Date(row.created_at).toLocaleString()}</span>
              </div>
            </section>
            {row.status === 'awaiting_agent' && (
              <section className="catx-panel catx-terminal">
                <h2>Terminal confirmation required</h2>
                <p>
                  Type this confirmation at the waiting Relay prompt. Manual approval grants at most{' '}
                  {row.body.max_attempts} total{' '}
                  {row.body.max_attempts === 1 ? 'attempt' : 'attempts'} for this controller
                  restart; one run is allowed per restart.
                </p>
                <pre tabIndex={0}>
                  <code>RUN {row.id}</code>
                </pre>
              </section>
            )}
            <div className="catx-layout">
              <div className="catx-main">
                <section className="catx-panel">
                  <h2>Request and proposal</h2>
                  <p className="catx-note">
                    {attempt
                      ? `Viewing attempt ${attempt.number} · ${attempt.passed ? 'passed' : 'failed'} checks`
                      : row.note}
                    {attempt && (row.status === 'held' || row.status === 'rejected') && row.note
                      ? ` · ${row.note}`
                      : null}
                  </p>
                  <dl className="catx-details">
                    <div>
                      <dt>Compute grant</dt>
                      <dd>
                        {row.body.pool_id} · generation {row.body.pool_generation}
                      </dd>
                    </div>
                    <div>
                      <dt>Request</dt>
                      <dd>{row.body.request}</dd>
                    </div>
                    <div>
                      <dt>Original {row.body.field}</dt>
                      <dd className="catx-prewrap">
                        {originalValue(row.body) || 'Original source is not exposed in this row.'}
                      </dd>
                    </div>
                    <div>
                      <dt>Proposed text</dt>
                      <dd className="catx-prewrap">
                        {attempt?.proposal ?? 'No proposal returned yet.'}
                      </dd>
                    </div>
                  </dl>
                </section>
                <section className="catx-panel">
                  <h2>Attempts</h2>
                  {attempts.length === 0 ? (
                    <EmptyState compact title="No model attempt has returned." />
                  ) : (
                    <div className="catx-attempts" role="group" aria-label="Model attempts">
                      {attempts.map((item) => {
                        const passed = item.checks.filter((check) => check.passed).length
                        const tokens =
                          (item.agent.usage.input_tokens ?? 0) +
                          (item.agent.usage.output_tokens ?? 0)
                        return (
                          <Button
                            variant="plain"
                            type="button"
                            key={item.number}
                            aria-pressed={attempt?.number === item.number}
                            className="catx-attempt"
                            onClick={() => setSelectedAttempt(item.number)}
                          >
                            Attempt {item.number} · {passed}/{item.checks.length} checks ·{' '}
                            {item.agent.elapsed_ms} ms · {tokens} tokens
                          </Button>
                        )
                      })}
                    </div>
                  )}
                  {attempt && (
                    <div className="catx-attempt-detail">
                      <p className="catx-note">
                        {attempt.number === 1
                          ? 'The first draft used your request without seeing the acceptance rules.'
                          : 'The agent received the original rules, first draft and failed checks for this revision.'}
                      </p>
                      <p>
                        {attempt.agent.model} {attempt.agent.version} · {attempt.agent.steps} steps
                        · CLI reported ${attempt.agent.cost_usd.toFixed(2)}
                      </p>
                      <ul className="catx-checks">
                        {attempt.checks.map((check) => (
                          <li key={check.name} className={check.passed ? '' : 'catx-failed'}>
                            <strong>
                              {check.name}: {check.passed ? 'pass' : 'fail'}
                            </strong>
                            <span>{check.detail}</span>
                          </li>
                        ))}
                      </ul>
                      <h3>Unified diff</h3>
                      <pre className="catx-diff" tabIndex={0} aria-label="Unified diff">
                        <code>{attempt.diff}</code>
                      </pre>
                      <p className="catx-hash">
                        Base {attempt.base_sha256}
                        <br />
                        Patched {attempt.sha256}
                      </p>
                    </div>
                  )}
                </section>
              </div>
              <aside className="catx-side">
                <section className="catx-panel">
                  <h2>Pinned provenance</h2>
                  <dl className="catx-details">
                    <div>
                      <dt>Repository</dt>
                      <dd>{row.body.repo}</dd>
                    </div>
                    <div>
                      <dt>Commit</dt>
                      <dd className="catx-break">{row.body.revision}</dd>
                    </div>
                    <div>
                      <dt>File</dt>
                      <dd className="catx-break">{row.body.path}</dd>
                    </div>
                    <div>
                      <dt>SHA-256</dt>
                      <dd className="catx-break">{row.body.sha256}</dd>
                    </div>
                    <div>
                      <dt>License</dt>
                      <dd>{row.body.source?.license_path ?? 'Server-held source record'}</dd>
                    </div>
                  </dl>
                  <p className="catx-note">
                    Fetched server-side from the pinned public revision. Imported files and model
                    output are never executed; proposal text is handled as data only.
                  </p>
                </section>
                <section className="catx-panel">
                  <h2>Acceptance rules</h2>
                  <dl className="catx-details">
                    <div>
                      <dt>Must include</dt>
                      <dd>{row.body.rules.required}</dd>
                    </div>
                    <div>
                      <dt>Must avoid</dt>
                      <dd>{row.body.rules.forbidden}</dd>
                    </div>
                    <div>
                      <dt>Character limit</dt>
                      <dd>{row.body.rules.limit}</dd>
                    </div>
                  </dl>
                </section>
                {row.status === 'verified' && (
                  <section className="catx-panel">
                    <h2>Verified export</h2>
                    <p className="catx-note">
                      Export the verified patch from attempt {attempts.at(-1)?.number}. The ZIP
                      includes the full review history. Nothing is published.
                    </p>
                    <Button
                      variant="default"
                      className="catx-button"
                      type="button"
                      disabled={exporting}
                      onClick={() => void downloadDraft()}
                    >
                      {exporting ? 'Preparing ZIP…' : 'Export PR draft'}
                    </Button>
                    <p className="catx-note" aria-live="polite">
                      {exportMessage}
                    </p>
                  </section>
                )}
              </aside>
            </div>
          </>
        )}
      </section>
    )

  if (briefGate && owner && !textOnly) return <BriefCreate profile={profile} offer={briefGate} {...{currentPair, pools, busy, link, api}} onText={()=>setTextOnly(true)}/>
  if (!textOnly && /[?](factory=|issue=)/.test(location.hash))
    return (
      <section className="fpPage">
        <Trail items={[{ label: 'Projects', href: '#/projects' }, { label: 'Browser QA' }]} />
        <h1>Private session required</h1>
        <p>This workflow needs the owner's Next.js launcher, a reviewed public revision and a coding and QA pair. A sample workspace cannot authorize it.</p>
        <p>See docs/brief.md for the one-task setup. No repository has been connected.</p>
        <a href="#/blueprints">Choose a local replay instead →</a>
      </section>
    )
  if (nextFlow && owner && !textOnly) return <NextCreate offer={nextFlow} {...{currentPair, pools, busy, link, api}} onText={()=>setTextOnly(true)}/>
  if (shop && owner && !textOnly) return <ShopCreate offer={shop} {...{currentPair, pools, busy, link, api}} onText={()=>setTextOnly(true)}/>
  if (forms && enabled && owner && !textOnly)
    return (
      <FormImport
        app={forms === 'app' || forms === 'pages'}
        pages={forms === 'pages'}
        journey={forms === 'journey'}
        currentPair={currentPair}
        {...{ api, account, pins, tenant, pools, link, busy }}
        onPins={setPins}
        onText={() => setTextOnly(true)}
      />
    )
  return (
    <section className="catx">
      {forms && enabled && owner && (
        <Button variant="link" onClick={() => setTextOnly(false)}>
          Back to browser QA
        </Button>
      )}
      <Trail
        className="catx-breadcrumb"
        items={[
          { label: 'Projects', href: '#/projects', ariaLabel: 'Back to projects' },
          { label: 'GitHub' },
        ]}
      />
      <div className="catx-heading">
        <div>
          <h1 tabIndex={-1} ref={titleRef}>
            {importVisible ? 'GitHub UI text files' : 'Review UI text changes'}
          </h1>
          <p className="catx-subtitle">
            {importVisible
              ? enabled
                ? 'Import a single JSON file from a public repository to review a wording change.'
                : 'Public import is off. Try the VS Code example to preview the form offline.'
              : 'Review the pinned file before requesting a change.'}
          </p>
        </div>
        <Button asChild>
          <a className="catx-button catx-secondary" href="#/projects">
            Back
          </a>
        </Button>
      </div>
      {error && (
        <p className="catx-notice" role="alert">
          {error}
        </p>
      )}
      <div className="catx-layout">
        <div className="catx-main">
          {loading && !sources.length ? (
            <Loading>Checking workspace access…</Loading>
          ) : importVisible && enabled && !owner ? (
            <section className="catx-panel">
              <h2>Owner access required</h2>
              <p>Ask the workspace owner to import a public UI text file.</p>
              <Button asChild>
                <a className="catx-button catx-secondary" href="#/projects">
                  Return to projects
                </a>
              </Button>
            </section>
          ) : importVisible ? (
            <form className="catx-panel" onSubmit={(event) => void importRepository(event)}>
              {browse ? (
                <GitHubPicker
                  key={profile + account}
                  api={api}
                  locked={locked}
                  tenant={tenant}
                  account={account}
                  onPick={pick}
                  pins={pins}
                  onPins={setPins}
                />
              ) : (
                <>
                  <h2>{enabled ? 'Choose a file by commit' : 'Preview a file import'}</h2>
                  <p>
                    Use a public GitHub repository with an MIT license at its root. Choose a flat
                    JSON file up to 32 KiB ending in a newline. Supported names include en.json,
                    en-US.json, messages.json and package.nls.json.
                  </p>
                  <Button
                    className="catx-button catx-secondary"
                    type="button"
                    onClick={() => {
                      setRepo('microsoft/vscode')
                      setRevision('138f619c86f1199955d53b4166bef66ef252935c')
                      setPath('extensions/configuration-editing/package.nls.json')
                    }}
                  >
                    Use VS Code example
                  </Button>
                  <div className="catx-form-grid">
                    <label htmlFor="catx-repo">
                      Repository (owner/repo)
                      <Input
                        id="catx-repo"
                        value={repo}
                        onChange={(event) => setRepo(event.target.value)}
                        placeholder="owner/repo"
                        autoComplete="off"
                        required
                      />
                    </label>
                    <label htmlFor="catx-revision">
                      Commit SHA
                      <Input
                        id="catx-revision"
                        value={revision}
                        onChange={(event) => setRevision(event.target.value)}
                        placeholder="40 lowercase hexadecimal characters"
                        autoComplete="off"
                        required
                      />
                    </label>
                    <label htmlFor="catx-path">
                      File path
                      <Input
                        id="catx-path"
                        value={path}
                        onChange={(event) => setPath(event.target.value)}
                        placeholder="extensions/foo/package.nls.json"
                        autoComplete="off"
                        required
                      />
                    </label>
                  </div>
                </>
              )}
              {(!browse || path) && (
                <>
                  <label className="catx-check" htmlFor="catx-import-consent">
                    <Input
                      id="catx-import-consent"
                      type="checkbox"
                      checked={importConsent}
                      onChange={(event) => setImportConsent(event.target.checked)}
                    />
                    <span>
                      <strong>Read this public file</strong>
                      <small>
                        The anonymous HTTPS fetch retrieves this file’s data and its MIT notice.
                        Import only with explicit consent.
                      </small>
                    </span>
                  </label>
                  <Button
                    variant="default"
                    className="catx-button"
                    type="submit"
                    disabled={Boolean(importReason)}
                  >
                    {pending ? 'Importing…' : 'Import file'}
                  </Button>
                  {importReason && <p className="catx-reason">{importReason}</p>}
                </>
              )}
              {enabled && owner && (
                <Button
                  variant="link"
                  className="catx-link ghp-switch"
                  type="button"
                  disabled={locked}
                  onClick={() => {
                    pick(null)
                    setManual(!manual)
                  }}
                >
                  {manual ? 'Browse GitHub instead' : 'Enter a commit and file manually'}
                </Button>
              )}
              {importOpen && sources.length > 0 && (
                <Button
                  variant="link"
                  className="catx-link"
                  type="button"
                  disabled={locked}
                  onClick={() => {
                    pick(null)
                    focusTitle.current = true
                    setImportOpen(false)
                  }}
                >
                  Cancel
                </Button>
              )}
            </form>
          ) : selected ? (
            <form
              className="catx-panel"
              onSubmit={(event) => {
                event.preventDefault()
                if (scope) review(scope)
              }}
            >
              <div className="catx-section-heading">
                <h2>Define the change</h2>
                <Button
                  variant="link"
                  className="catx-link"
                  type="button"
                  onClick={() => {
                    setManual(false)
                    pick(null)
                    focusTitle.current = true
                    setImportOpen(true)
                  }}
                >
                  Add or change source
                </Button>
              </div>
              <div className="catx-form-grid">
                <label htmlFor="catx-source">
                  Imported file
                  <NativeSelect
                    id="catx-source"
                    value={sourceKey(selected)}
                    onChange={(event) => setSelectedSha(event.target.value)}
                  >
                    {sources.map((source) => (
                      <NativeSelectOption key={sourceKey(source)} value={sourceKey(source)}>
                        {source.repo} · {source.revision.slice(0, 8)} · {source.path}
                      </NativeSelectOption>
                    ))}
                  </NativeSelect>
                </label>
                <label htmlFor="catx-field">
                  Field
                  <NativeSelect
                    id="catx-field"
                    value={field}
                    onChange={(event) => setField(event.target.value)}
                  >
                    {Object.entries(selected.fields).map(([key, value]) => (
                      <NativeSelectOption key={key} value={key}>
                        {key} — {value}
                      </NativeSelectOption>
                    ))}
                  </NativeSelect>
                </label>
              </div>
              <div className="catx-current">
                <span className="catx-label">Current value</span>
                <p>{currentValue}</p>
              </div>
              <label htmlFor="catx-request">
                Requirement
                <Textarea
                  id="catx-request"
                  value={request}
                  onChange={(event) => setRequest(event.target.value)}
                  rows={3}
                  maxLength={200}
                />
              </label>
              <div className="catx-rule-grid">
                <label htmlFor="catx-required">
                  Must include
                  <Input
                    id="catx-required"
                    value={required}
                    onChange={(event) => setRequired(event.target.value)}
                    maxLength={36}
                  />
                </label>
                <label htmlFor="catx-forbidden">
                  Must avoid
                  <Input
                    id="catx-forbidden"
                    value={forbidden}
                    onChange={(event) => setForbidden(event.target.value)}
                    maxLength={36}
                  />
                </label>
                <label htmlFor="catx-limit">
                  Character limit
                  <Input
                    id="catx-limit"
                    type="number"
                    min={10}
                    max={180}
                    value={limit}
                    onChange={(event) => setLimit(Number(event.target.value))}
                  />
                </label>
              </div>
              <label className="catx-check" htmlFor="catx-repair">
                <Input
                  id="catx-repair"
                  type="checkbox"
                  checked={repair}
                  onChange={(event) => setRepair(event.target.checked)}
                />
                <span>
                  <strong>Repair once if checks fail</strong>
                  <small>
                    The first draft uses the field and request without the rules. On repair, the
                    criteria and failed checks are disclosed for one fresh attempt.
                  </small>
                </span>
              </label>
              <label htmlFor="catx-pool">
                Compute pool
                <NativeSelect
                  id="catx-pool"
                  value={grant?.id ?? ''}
                  onChange={(event) => {
                    const pool = pools.find((item) => item.id === event.target.value)
                    setGrant(pool ? { id: pool.id, generation: pool.generation } : null)
                  }}
                >
                  <NativeSelectOption value="">Select a ready pool</NativeSelectOption>
                  {pools.map((pool) => (
                    <NativeSelectOption
                      key={pool.id}
                      value={pool.id}
                      disabled={pool.status !== 'ready'}
                    >
                      {pool.name} · {pool.id} · {pool.status} · generation {pool.generation}
                    </NativeSelectOption>
                  ))}
                </NativeSelect>
              </label>
              {!grant && owner && (
                <Button
                  className="catx-button catx-secondary"
                  type="button"
                  disabled={busy}
                  onClick={link}
                >
                  Connect compute
                </Button>
              )}
              {grantedPool && grant && (
                <p className="catx-note">
                  Local simulation · {grantedPool.id} at generation {grant.generation}. A generation
                  change clears this grant. Choose a new grant to continue.
                </p>
              )}
              <label className="catx-check" htmlFor="catx-public">
                <Input
                  id="catx-public"
                  type="checkbox"
                  checked={publicConsent}
                  onChange={(event) => setPublicConsent(event.target.checked)}
                />
                <span>
                  <strong>Public-only Mistral Vibe Pro</strong>
                  <small>
                    The field name, value and request go to Vibe, plus rules, earlier proposal and
                    failed checks only during repair. Editing the run clears this consent.
                  </small>
                </span>
              </label>
              <Button
                variant="default"
                className="catx-button"
                type="submit"
                disabled={Boolean(prepareReason)}
              >
                {pending ? 'Preparing…' : 'Prepare run'}
              </Button>
              {prepareReason && <p className="catx-reason">{prepareReason}</p>}
              {proposal && scope && scope === reviewScope && (
                <ConfirmScope
                  title="Prepare this run?"
                  description="Only the public field, its value and your request go to Vibe Pro. A repair can also include the rules, prior proposal and failed checks."
                  action="Prepare run"
                  onCancel={() => review(null)}
                  onConfirm={() => void prepareRun()}
                >
                  <dl className="reviewScope">
                    <dt>Repository</dt>
                    <dd>{proposal.repo}</dd>
                    <dt>Revision</dt>
                    <dd>
                      <code>{proposal.revision}</code>
                    </dd>
                    <dt>Source</dt>
                    <dd>
                      {proposal.path} · {proposal.field}
                    </dd>
                    <dt>Request</dt>
                    <dd>{proposal.request}</dd>
                    <dt>Checks</dt>
                    <dd>
                      Include “{requiredNorm}”, exclude “{forbiddenNorm}”, up to {limit} characters
                    </dd>
                    <dt>Compute</dt>
                    <dd>
                      {grantedPool?.name} · generation {proposal.pool_generation} · simulated
                    </dd>
                    <dt>Attempts</dt>
                    <dd>{proposal.max_attempts} maximum</dd>
                  </dl>
                </ConfirmScope>
              )}
            </form>
          ) : null}
        </div>
        <aside className="catx-side">
          {selected && !importVisible && (
            <section className="catx-panel">
              <h2>Pinned identity</h2>
              <dl className="catx-details">
                <div>
                  <dt>Repository</dt>
                  <dd>{selected.repo}</dd>
                </div>
                <div>
                  <dt>Commit</dt>
                  <dd className="catx-break">{selected.revision}</dd>
                </div>
                <div>
                  <dt>File</dt>
                  <dd className="catx-break">
                    <a
                      href={
                        'https://github.com/' +
                        selected.repo +
                        '/blob/' +
                        selected.revision +
                        '/' +
                        selected.path
                      }
                      target="_blank"
                      rel="noreferrer"
                    >
                      {selected.path} ↗
                    </a>
                  </dd>
                </div>
                <div>
                  <dt>SHA-256</dt>
                  <dd className="catx-break">{selected.sha256}</dd>
                </div>
                <div>
                  <dt>License</dt>
                  <dd>{selected.license_path}</dd>
                </div>
              </dl>
            </section>
          )}
          <section className="catx-panel ghp-info">
            <h2>
              <ShieldCheck size={17} />
              Read-only access
            </h2>
            <p>
              {enabled
                ? owner
                  ? 'Relay reads the file and license at the selected commit. No code runs and GitHub stays unchanged.'
                  : 'Ask a workspace owner to import a file.'
                : 'Public import is disabled. An owner must opt in on the trusted machine.'}
            </p>
            <details>
              <summary>Which files can I import?</summary>
              <p>
                Flat English JSON up to 32 KiB with a trailing newline and a root MIT notice.
                Supported names are en.json, en-US.json, messages.json and package.nls.json.
              </p>
            </details>
            {!canRun && (
              <p className="catx-note">Agent generation is off or already used for this session.</p>
            )}
            <details>
              <summary>Local controller setup</summary>
              <p>For public reads only, start Relay on a trusted computer with this command.</p>
              <pre tabIndex={0}>
                <code>RELAY_PUBLIC_IMPORT=1 ./demo --cloud</code>
              </pre>
              <p>
                Account browsing needs a separate local opt-in. Model access requires its own
                terminal confirmation.
              </p>
            </details>
          </section>
          {pins.length > 0 && (
            <section className="catx-panel ghp-info">
              <h2>
                <Bookmark size={16} />
                Saved revisions
              </h2>
              {pins.map((pin) => (
                <div className="ghp-stored" key={JSON.stringify(pin)}>
                  <strong>{pin.repo}</strong>
                  <div>
                    {pin.branch} ·{' '}
                    <a
                      href={'https://github.com/' + pin.repo + '/tree/' + pin.revision}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <code>{pin.revision.slice(0, 9)}</code> <ExternalLink size={12} />
                    </a>
                  </div>
                  {enabled && owner && (
                    <Button
                      variant="link"
                      type="button"
                      className="catx-link"
                      disabled={locked}
                      onClick={() => void unpin(pin)}
                    >
                      Remove bookmark
                    </Button>
                  )}
                </div>
              ))}
            </section>
          )}
        </aside>
      </div>
      <section className="catx-panel catx-runs">
        <div className="catx-section-heading">
          <h2>Recent runs</h2>
          <Button
            className="catx-button catx-secondary"
            type="button"
            disabled={loading}
            onClick={() => {
              setLoading(true)
              void reload().finally(() => setLoading(false))
            }}
          >
            Reload
          </Button>
        </div>
        {runsError ? (
          <ErrorState compact title="Could not load recent runs." description={runsError} />
        ) : loading && runs.length === 0 ? (
          <Loading>Loading runs…</Loading>
        ) : runs.length === 0 ? (
          <EmptyState compact title="No runs yet." description="Your first review will appear here." />
        ) : null}
        {runs.length > 0 && (
          <ul className="catx-run-list">
            {runs.map((run) => (
              <li key={run.id}>
                <a href={`#/projects/catalog/${run.id}`}>
                  <strong>{run.id}</strong>
                  <Badge variant={statusTone(run.status)}>{run.status.replace(/_/g, ' ')}</Badge>
                  <time dateTime={run.created_at}>{new Date(run.created_at).toLocaleString()}</time>
                </a>
              </li>
            ))}
          </ul>
        )}
      </section>
    </section>
  )
}
