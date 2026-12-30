import {
  Check,
  ChevronRight,
  GitBranch,
  LockKeyhole,
  Plus,
  RotateCw,
  ShieldCheck,
  X,
  Download,
} from 'lucide-react'
import { Badge } from './components/ui/badge'
import { Hint } from './components/ui/tooltip'
import { ExecutionDetails, type Execution } from './ExecutionDetails'
import { Trail } from './components/ui/breadcrumb'
import { notify, toast } from './components/ui/sonner'
import { Loading } from './components/ui/skeleton'
import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  TableCaption,
  TableBody,
} from './components/ui/table'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { ReviewDesk } from './ReviewDesk'
import {
  reviewLinks,
  latestVersion,
  stageInfo,
  taskHref,
  type TaskProjection,
  type useWorkIndex,
} from './WorkIndex'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import './workstream.css'
import { PathView } from './PathView'

type Example = { input: string; expected: number }
type Pool = { id: string; name: string; status: string; generation: number }
type Check = {
  group: string
  input: string
  expected: unknown
  before: unknown
  after: unknown
  passed: boolean
}
type Attempt = { sha256: string; diff: string; passed: boolean; checks: Check[] }
type Report = {
  mode: 'local-fork'
  branches: { name: 'A' | 'B'; attempts: Attempt[] }[]
  proof: {
    marker: string
    base_sha256: string
    cold_marker: string
    branches: { name: string; pid: number; seq: number }[]
    elapsed_ms: number
    isolated: boolean
  }
  reason: string
}
type Version = {
  tasks: Record<string, string[]>
  spent: number
  budget: number
  number: number
  digest: string
  examples: Example[]
  repair: boolean
  pool_id: 'linux' | 'cluster'
  pool_generation: number
  stage:
    | 'review'
    | 'approved'
    | 'queued'
    | 'running'
    | 'tested'
    | 'blocked'
    | 'selected'
    | 'held'
    | 'superseded'
  approved_by: string | null
  execution?: Execution
  run_id: string | null
  report: Report | null
  selection: { branch: 'A' | 'B'; sha256: string } | null
  events: { kind: string; at: string; branch?: string; attempt?: number }[]
}
type Stream = {
  task?: TaskProjection
  id: `ws_${string}`
  versions: Version[]
  title: 'Parse fortnight durations'
  version: number
}
type Environment = { ready: boolean; reason: string }
type ListResponse = { items: Stream[]; environment: Environment }
const reason = async (response: Response) => {
  const data = await response.json().catch(() => ({}))
  return typeof data.detail === 'string'
    ? data.detail
    : 'Check the example inputs and exact grant, then reload.'
}
const defaults: Example[] = [
  { input: '2 fortnights', expected: 2419200000 },
  { input: '-0.5fn', expected: -604800000 },
  { input: '2ftn', expected: 2419200000 },
]
const ready = (pool: Pool | undefined): pool is Pool => pool?.status.toLowerCase() === 'ready'
const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error))
const show = (value: unknown) => (value == null ? 'undefined' : String(value))

// These inputs describe the fixed replay contract, including one mandatory case.
function exampleError(rows: Example[], index: number) {
  const { input, expected } = rows[index]
  if (!/^-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn|ftn)$/i.test(input)) {
    return 'Use a number and fortnight, fortnights, fn or ftn. For example, 3fn.'
  }
  if (rows.some((other, at) => at !== index && other.input.toLowerCase() === input.toLowerCase()))
    return 'Each input must be unique.'
  if (!Number.isInteger(expected) || Math.abs(expected) > 2_000_000_000_000)
    return 'Use whole milliseconds from −2 trillion to 2 trillion.'
  return ''
}

function SpecProgress({ step, compact = false }: { step: number; compact?: boolean }) {
  const steps = ['Spec', 'Approval', 'Run', 'Compare', 'Export']
  if (compact)
    return (
      <span aria-current="step">
        {steps[step]} · Step {step + 1} of {steps.length}
      </span>
    )
  return (
    <ol className="wsProgress" aria-label="Task progress">
      {steps.map((label, i) => (
        <li
          key={label}
          aria-current={i === step ? 'step' : undefined}
          className={i < step ? 'wsDone' : ''}
        >
          <span>{i < step ? <Check aria-label="Complete" size={13} /> : i + 1}</span>
          {label}
        </li>
      ))}
    </ol>
  )
}

function ReportView({ report }: { report: Report }) {
  return (
    <section className="wsReport" aria-label="Local candidate report">
      <h3>Candidate comparison</h3>
      <p className="wsReportReason">
        {report.mode} · {report.reason}
      </p>
      <details className="wsProof">
        <summary>Local process fork and cold restart · {report.proof.elapsed_ms} ms</summary>
        <h4>Process continuity</h4>
        <p>
          Witness <code>{report.proof.marker}</code>; cold <code>{report.proof.cold_marker}</code>
        </p>
        <p>
          Base <code>{report.proof.base_sha256}</code> · isolated:{' '}
          {report.proof.isolated ? 'yes' : 'no'} · elapsed: {report.proof.elapsed_ms} ms
        </p>
        <Table className="wsTable">
          <TableCaption>Fork processes</TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead scope="col">Branch</TableHead>
              <TableHead scope="col">PID</TableHead>
              <TableHead scope="col">Sequence</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {report.proof.branches.map((branch, index) => (
              <TableRow key={`${branch.name}-${index}`}>
                <TableCell>{branch.name}</TableCell>
                <TableCell>{branch.pid}</TableCell>
                <TableCell>{branch.seq}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </details>
      {report.branches.map((branch) => {
        const passed = branch.attempts.filter((attempt) => attempt.passed).length
        return (
          <section
            className="wsBranch"
            key={branch.name}
            data-outcome={passed ? 'passed' : 'failed'}
          >
            <h4>
              Branch {branch.name} · {passed ? 'Verified' : 'Failed'}
            </h4>
            {branch.attempts.map((attempt, index) => (
              <details className="wsAttempt" key={attempt.sha256}>
                <summary>
                  Attempt {index + 1} · {attempt.checks.filter((c) => c.passed).length}/
                  {attempt.checks.length} checks ·{' '}
                  <Hint label={attempt.sha256}>
                    <code tabIndex={0}>{attempt.sha256.slice(0, 12)}</code>
                  </Hint>
                </summary>
                <details className="wsDiff">
                  <summary>View patch</summary>
                  <pre>
                    <code>{attempt.diff}</code>
                  </pre>
                </details>
                <Table className="wsTable">
                  <TableCaption>Independent Node controller checks</TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Group</TableHead>
                      <TableHead scope="col">Input</TableHead>
                      <TableHead scope="col">Expected</TableHead>
                      <TableHead scope="col">Before</TableHead>
                      <TableHead scope="col">After</TableHead>
                      <TableHead scope="col">Result</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {attempt.checks.map((check, checkIndex) => (
                      <TableRow key={`${check.group}-${checkIndex}`}>
                        <TableCell>{check.group}</TableCell>
                        <TableCell>{check.input}</TableCell>
                        <TableCell>{show(check.expected)}</TableCell>
                        <TableCell>{show(check.before)}</TableCell>
                        <TableCell>{show(check.after)}</TableCell>
                        <TableCell data-result={check.passed ? 'pass' : 'fail'}>
                          {check.passed ? 'PASS' : 'FAIL'}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </details>
            ))}
          </section>
        )
      })}
    </section>
  )
}

export function Workstream({
  profile,
  pools,
  link,
  busy,
  rid,
  index,
  jobReviews,
}: {
  index: ReturnType<typeof useWorkIndex>
  jobReviews: ReturnType<typeof reviewLinks>
  profile: string
  pools: readonly Pool[]
  link: () => void
  busy: boolean
  rid?: string
}) {
  const split = profile.lastIndexOf('-')
  const tenant = split < 0 ? profile : profile.slice(0, split)
  const role = split < 0 ? 'viewer' : profile.slice(split + 1)
  const isOwner = role === 'owner'
  const canEdit = isOwner || role === 'operator'
  const readyPools = pools.filter((pool) => ready(pool))

  const [items, setItems] = useState<Stream[]>([])
  const [environment, setEnvironment] = useState<Environment | null>(null)
  const [stream, setStream] = useState<Stream | null>(null)
  const [examples, setExamples] = useState<Example[]>(() =>
    defaults.map((example) => ({ ...example })),
  )
  const [repair, setRepair] = useState(true)
  const [poolChoice, setPoolId] = useState(() => {
    const available = pools.filter((pool) => ready(pool))
    return available.length === 1 ? available[0].id + ':' + available[0].generation : ''
  })
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState(false)
  const keys = useRef(new Map<string, string>())
  const poolTouched = useRef(false)
  const id = rid
  const latest = stream?.versions.find((v) => v.number === stream.version)
  const selectedPool = pools.find((pool) => pool.id + ':' + pool.generation === poolChoice)
  const fixedRow = examples.findIndex(
    (item) => item.input === '2ftn' && item.expected === 2419200000,
  )
  const errors = examples.map((_, i) => exampleError(examples, i))
  const validSpec =
    examples.length >= 2 && examples.length <= 5 && fixedRow >= 0 && !errors.some(Boolean)

  const request = useCallback(
    async <T,>(path: string, method = 'GET', body?: unknown): Promise<T> => {
      const headers: Record<string, string> = {
        'X-Relay-Profile': profile,
        Accept: 'application/json',
      }
      const init: RequestInit = { method, headers }
      if (body !== undefined) {
        const payload = JSON.stringify(body)
        const mapKey = `${profile} ${method} ${path} ${payload}`
        let key = keys.current.get(mapKey)
        if (!key) {
          key = `relay.ui1:${tenant}:${role}:${crypto.randomUUID()}`
          keys.current.set(mapKey, key)
        }
        headers['Content-Type'] = 'application/json'
        headers['Idempotency-Key'] = key
        init.body = payload
      }
      const response = await fetch(path, init)
      if (!response.ok) throw new Error(await reason(response))
      return (await response.json()) as T
    },
    [profile, tenant, role],
  )

  // A slow queued response must never replace a later result or selection.
  const readVersion = useRef(0)
  const reload = useCallback(async () => {
    const version = ++readVersion.current
    try {
      if (id) {
        const result = await request<Stream>(`/api/workstreams/${id}`)
        if (version !== readVersion.current) return
        setStream(result)
      } else {
        const result = await request<ListResponse>('/api/workstreams')
        if (version !== readVersion.current) return
        setItems(result.items)
        setEnvironment(result.environment)
        setStream(null)
      }
      setError('')
    } catch (cause) {
      if (version === readVersion.current) setError(errorText(cause))
    }
  }, [id, request])

  useEffect(() => {
    setLoading(true)
    void reload().finally(() => setLoading(false))
    return () => {
      readVersion.current++
    }
  }, [reload])
  useEffect(() => {
    const available = pools.filter((pool) => ready(pool))
    if (!poolTouched.current && !poolChoice && available.length === 1)
      setPoolId(available[0].id + ':' + available[0].generation)
  }, [pools, poolChoice])
  useEffect(() => {
    if (latest?.stage !== 'running' && latest?.stage !== 'queued') return
    let stopped = false
    async function poll() {
      await reload()
      if (!stopped) timer = window.setTimeout(poll, 1500)
    }
    let timer = window.setTimeout(poll, 1500)
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [latest?.stage, latest?.number, reload])

  const showingReview = !!latest?.report && !editing
  const runId = latest?.run_id
  useEffect(() => {
    if (showingReview && runId) toast.dismiss('queue-' + runId)
  }, [showingReview, runId])
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    if (showingReview) window.scrollTo(0, 0)
    if (editing) heading.current?.focus({ preventScroll: true })
  }, [showingReview, editing])
  const post = async (path: string, body: unknown) => {
    readVersion.current++
    setPending(true)
    setError('')
    try {
      const next = await request<Stream>(path, 'POST', body)
      readVersion.current++
      setStream(next)
      if (path.endsWith('/run') && next.versions.at(-1)?.stage === 'queued')
        notify('Run queued', false, 'queue-' + next.versions.at(-1)?.run_id)
      if (path.endsWith('/select') && next.versions.at(-1)?.selection)
        notify('Result selected · PR draft ready', false, 'workstream')
      index.reload()
      if (path.endsWith('/approve') || path.endsWith('/run') || next.versions.at(-1)?.report)
        window.scrollTo(0, 0)
      return next
    } catch (cause) {
      setError(errorText(cause))
      return null
    } finally {
      setPending(false)
    }
  }
  const grantMatches = (version: Version) => {
    const pool = pools.find((candidate) => candidate.id === version.pool_id)
    return ready(pool) && pool.generation === version.pool_generation
  }
  const startRevision = () => {
    window.scrollTo(0, 0)
    if (!latest) return
    setExamples(latest.examples.map((example) => ({ ...example })))
    setRepair(latest.repair)
    const grant = grantMatches(latest)
      ? pools.find((p) => p.id === latest.pool_id)
      : readyPools.length === 1
        ? readyPools[0]
        : undefined
    setPoolId(grant ? grant.id + ':' + grant.generation : '')
    poolTouched.current = true
    setEditing(true)
    setError('')
  }
  const submitSpec = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canEdit) {
      setError('Owner or operator role required.')
      return
    }
    if (!validSpec || !selectedPool || !ready(selectedPool) || (!editing && !environment?.ready)) {
      setError('Enter 2–5 valid rows and select an exact current Ready grant.')
      return
    }
    const body = {
      examples: examples.map((example) => ({ input: example.input, expected: example.expected })),
      repair,
      pool_id: selectedPool.id,
      pool_generation: selectedPool.generation,
    }
    const next =
      editing && stream && latest
        ? await post(`/api/workstreams/${stream.id}/revise`, {
            ...body,
            version: latest.number,
            digest: latest.digest,
          })
        : await post('/api/workstreams', body)
    if (next && editing) {
      setEditing(false)
      window.scrollTo(0, 0)
    } else if (next) window.location.hash = taskHref(next)
  }
  const [requested, setRequested] = useState('')
  const download = async (version = latest) => {
    if (!stream || !version || version.stage !== 'selected') return
    setPending(true)
    setError('')
    try {
      const response = await fetch(
        `/api/workstreams/${stream.id}/draft?version=${version.number}`,
        { headers: { 'X-Relay-Profile': profile } },
      )
      if (!response.ok) throw new Error(await reason(response))
      const url = URL.createObjectURL(await response.blob())
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${stream.id}-v${version.number}-pr-draft.zip`
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
      setRequested(stream.id + ':' + version.digest)
      notify('PR draft download started', false, 'workstream')
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setPending(false)
    }
  }

  const grantOkay = latest ? grantMatches(latest) : false
  const finalCandidates = (latest?.report?.branches ?? []).flatMap((branch) => {
    const attempt = branch.attempts[branch.attempts.length - 1]
    return attempt?.passed ? [{ branch: branch.name, attempt }] : []
  })
  const selection = latest?.selection
  const downloadReady =
    latest?.stage === 'selected' &&
    (!stream?.task || stream.task.delivery === 'draft_ready') &&
    !!selection &&
    finalCandidates.some(
      (candidate) =>
        candidate.branch === selection.branch && candidate.attempt.sha256 === selection.sha256,
    )
  const updateExample = (index: number, patch: Partial<Example>) =>
    setExamples((current) =>
      current.map((example, at) => (at === index ? { ...example, ...patch } : example)),
    )
  const connect =
    isOwner &&
    !readyPools.length &&
    (pools.some((p) => p.status !== 'unlinked') ? (
      <Button asChild variant="outline">
        <a href="#/compute">Check compute</a>
      </Button>
    ) : (
      <Button variant="default" onClick={link} disabled={busy || pending}>
        Connect compute
      </Button>
    ))
  const specForm = (
    <form
      className="wsComposer"
      onSubmit={submitSpec}
      aria-label={editing ? 'Revise specification' : 'Create task'}
    >
      <fieldset className="wsFields" disabled={!canEdit || busy || pending}>
        <div className="wsDraft">
          <h2>Acceptance examples</h2>
          <p>Enter 2–5 cases for the duration parser. One fortnight equals 14 days.</p>
          <div className="wsLabels" aria-hidden>
            <span>Input</span>
            <span>Expected (ms)</span>
          </div>
          {examples.map((example, index) => {
            const fixed = index === fixedRow
            const message = errors[index]
            const hint = message ? 'example-error-' + index : undefined
            return (
              <div className="wsExampleRow" key={index}>
                <Input
                  id={'ws-input-' + index}
                  aria-label={'Input ' + (index + 1)}
                  value={example.input}
                  readOnly={fixed}
                  aria-invalid={!!message}
                  aria-describedby={hint}
                  placeholder="3fn"
                  spellCheck={false}
                  autoCapitalize="none"
                  onChange={(event) => updateExample(index, { input: event.target.value })}
                  required
                />
                <Input
                  id={'ws-expected-' + index}
                  type="number"
                  aria-label={'Expected ms ' + (index + 1)}
                  readOnly={fixed}
                  aria-invalid={!!message}
                  aria-describedby={hint}
                  value={Number.isFinite(example.expected) ? example.expected : ''}
                  onChange={(event) =>
                    updateExample(index, { expected: event.target.valueAsNumber })
                  }
                  required
                />
                {fixed ? (
                  <Hint label="Required for this replay">
                    <span className="wsLocked" tabIndex={0}>
                      <LockKeyhole size={15} aria-label="Required example" />
                    </span>
                  </Hint>
                ) : (
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={examples.length <= 2}
                    onClick={() =>
                      setExamples((current) => current.filter((_, at) => at !== index))
                    }
                    aria-label={'Remove example ' + (index + 1)}
                  >
                    <X size={16} aria-hidden />
                  </Button>
                )}
                {message && (
                  <small id={hint} role="alert">
                    {message}
                  </small>
                )}
              </div>
            )
          })}
          <Button
            size="sm"
            variant="ghost"
            disabled={examples.length >= 5}
            onClick={() => setExamples((current) => [...current, { input: '', expected: 0 }])}
          >
            <Plus size={15} aria-hidden /> Add example
          </Button>
          <div className="wsRepair">
            <h2>Repair policy</h2>
            <label className="wsCheck">
              <Input
                type="checkbox"
                checked={repair}
                onChange={(event) => setRepair(event.target.checked)}
              />
              <span>Allow one repair on branch B</span>
            </label>
            <p>
              The locked case <code>2ftn</code> tests a missing alias. The recorded repair runs only
              if the failures match its original feedback.
            </p>
          </div>
        </div>
        <aside className="wsContext" aria-label="Run settings">
          <h2>Run settings</h2>
          <div className="wsFacts">
            <span>Base</span>
            <code>vercel/ms@1c6264b</code>
            <span>Evaluation limit</span>
            <strong>{repair ? 3 : 2} attempts</strong>
          </div>
          {!editing && (
            <div className="wsLocal">
              <div>
                <strong>Local tools</strong>
                <Badge variant={environment?.ready ? 'positive' : 'neutral'}>
                  {environment
                    ? environment.ready
                      ? 'Verified'
                      : 'Unavailable'
                    : loading
                      ? 'Checking'
                      : 'Unknown'}
                </Badge>
              </div>
              {environment && <p>{environment.reason}</p>}
            </div>
          )}
          <label htmlFor="ws-pool">Compute grant</label>
          <NativeSelect
            id="ws-pool"
            value={selectedPool ? poolChoice : ''}
            disabled={!readyPools.length}
            onChange={(event) => {
              poolTouched.current = true
              setPoolId(event.target.value)
            }}
            required
          >
            <NativeSelectOption value="">
              {readyPools.length ? 'Select a ready pool' : 'No ready pool'}
            </NativeSelectOption>
            {pools.map((pool) => (
              <NativeSelectOption
                key={pool.id}
                value={pool.id + ':' + pool.generation}
                disabled={!ready(pool)}
              >
                {pool.name} · {pool.status} · generation {pool.generation}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          <p role="status">
            {!canEdit
              ? 'Read-only access. Ask an owner or operator to save a spec.'
              : !readyPools.length
                ? isOwner
                  ? 'Link a sample pool to save this spec. The grant is simulated.'
                  : 'Ask an owner to link a sample pool.'
                : poolChoice && !ready(selectedPool)
                  ? 'This grant changed. Confirm a current pool before saving.'
                  : 'Simulated grant. Saving a spec does not start a run.'}
          </p>
          <div className="wsSave">
            {connect}
            <Button
              variant={connect ? 'outline' : 'default'}
              type="submit"
              disabled={!validSpec || !ready(selectedPool) || (!editing && !environment?.ready)}
            >
              {pending ? 'Saving…' : editing ? 'Save new version' : 'Save spec'}
            </Button>
            {editing && (
              <Button
                onClick={() => {
                  setEditing(false)
                  setError('')
                }}
              >
                Cancel revision
              </Button>
            )}
          </div>
        </aside>
      </fieldset>
    </form>
  )

  const timeline = latest && (
    <section className="wsTimeline">
      <h3>Recorded timeline</h3>
      {latest.events.length ? (
        <ol>
          {latest.events.map((event, index) => (
            <li key={`${event.at}-${index}`}>
              <time dateTime={event.at}>{new Date(event.at).toLocaleTimeString()}</time> ·{' '}
              {event.kind.replaceAll('_', ' ')} {event.branch}
              {event.attempt}
            </li>
          ))}
        </ol>
      ) : (
        <p>No events recorded.</p>
      )}
    </section>
  )
  const history = stream && (
    <>
      {stream.versions.length > 1 && (
        <details className="wsHistory">
          <summary>Previous versions (read-only)</summary>
          {stream.versions
            .filter((v) => v.number !== stream.version)
            .reverse()
            .map((version) => (
              <details className="wsVersion" key={version.number}>
                <summary>
                  Version {version.number} · {version.stage} · <code>{version.digest}</code>
                </summary>
                <p>
                  Grant {version.pool_id} generation {version.pool_generation} · repair{' '}
                  {version.repair ? 'allowed' : 'disabled'} · approved by{' '}
                  {version.approved_by ?? 'nobody'} · run {version.run_id ?? 'none'}
                </p>
                <Table className="wsTable">
                  <TableCaption>Locked examples</TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Input</TableHead>
                      <TableHead scope="col">Expected ms</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {version.examples.map((example, index) => (
                      <TableRow key={index}>
                        <TableCell>{example.input}</TableCell>
                        <TableCell>{example.expected}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                {version.stage === 'selected' && (
                  <Button
                    className="wsSecondary"
                    onClick={() => void download(version)}
                    disabled={pending}
                  >
                    Download v{version.number} draft
                  </Button>
                )}
                {version.report && <ReportView report={version.report} />}
                <ol>
                  {version.events.map((event, index) => (
                    <li key={`${event.at}-${index}`}>
                      {event.at} · {event.kind}
                    </li>
                  ))}
                </ol>
              </details>
            ))}
        </details>
      )}
    </>
  )
  const activeRun = latest && ['queued', 'running', 'held'].includes(latest.stage)
  const readback = latest && (
    <div className="wsReadback">
      <section>
        <h2>Acceptance criteria</h2>
        <Table className="wsTable">
          <TableCaption className="ruiSrOnly">Acceptance examples</TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead scope="col">Input</TableHead>
              <TableHead scope="col">Expected (ms)</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {latest.examples.map((example, i) => (
              <TableRow key={i}>
                <TableCell>{example.input}</TableCell>
                <TableCell>{example.expected}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <details className="wsDesign">
          <summary>Review design and dependencies</summary>
          <p>
            Proposals A and B run from separate copies of the same pinned revision.{' '}
            {latest.repair
              ? 'B gets one recorded repair if its failures match the original feedback.'
              : 'No repair is allowed.'}
          </p>
          <p>
            Local POSIX fork and independent Node checks. No native VM, model calls or GitHub
            writes.
          </p>
          <p>
            Base <code>vercel/ms@1c6264b795492e8fdecbc82cb8802fcfbfc08d26</code>
          </p>
          <p>
            Spec SHA-256 <code>{latest.digest}</code>
          </p>
          {!activeRun && <PathView v={latest} />}
        </details>
      </section>
      <aside className="wsContext" aria-label="Approval scope">
        <h2>Spec v{latest.number}</h2>
        <div className="wsFacts">
          <span>Blueprint</span>
          <strong>Fortnight v1</strong>
          <span>Base</span>
          <code>vercel/ms@1c6264b</code>
          <span>Spec SHA-256</span>
          <Hint label={latest.digest}>
            <code tabIndex={0}>{latest.digest.slice(0, 12)}</code>
          </Hint>
          <span>Repair</span>
          <strong>{latest.repair ? 'Once on B' : 'Disabled'}</strong>
          <span>Evaluation limit</span>
          <strong>{latest.budget} attempts</strong>
          <span>Sample pool</span>
          <strong>
            {latest.pool_id} · gen {latest.pool_generation}
          </strong>
          <span>Grant</span>
          <Badge variant={grantOkay ? 'positive' : 'warning'}>
            {grantOkay ? 'Ready' : 'Out of date'}
          </Badge>
          <span>Approved by</span>
          <strong>{latest.approved_by ?? 'Pending'}</strong>
        </div>
      </aside>
    </div>
  )
  if (stream && latest?.report && !editing) {
    const links = reviewLinks([stream, ...index.items.filter((item) => item.id !== stream.id)])
    const title = links.find((item) => item.id === stream.id)?.title ?? stream.title
    const downloadButton = (
      <Button
        variant="default"
        size="lg"
        type="button"
        disabled={!downloadReady || busy || pending}
        onClick={() => void download()}
      >
        <Download aria-hidden size={16} /> Download PR draft
      </Button>
    )
    const revise = (
      <Button
        type="button"
        className="wsSecondary"
        onClick={startRevision}
        disabled={
          !canEdit ||
          busy ||
          pending ||
          latest.stage === 'queued' ||
          latest.stage === 'running' ||
          latest.stage === 'held'
        }
      >
        Revise spec
      </Button>
    )
    return (
      <ReviewDesk
        key={stream.id + latest.number}
        items={[...links, ...jobReviews]}
        current={stream.id}
        title={title}
        repo="vercel/ms"
        file="index.js"
        description="Parse fortnight, fortnights, fn and ftn as 14 days. Keep existing units and formatting."
        mode="Local replay"
        version={latest.number}
        taskPanels={[
          { id: 'plan', label: 'Plan', content: <div className="wsPage taskPlan">{readback}</div> },
          {
            id: 'runs',
            label: 'Runs',
            content: (
              <div className="wsPage taskRuns">
                {stream.versions
                  .slice()
                  .reverse()
                  .map((v) => {
                    if (!v.run_id) return null
                    const passed = v.report?.branches.filter(
                      (b) => b.attempts.at(-1)?.passed,
                    ).length
                    return (
                      <section key={v.number} data-version={v.number} data-run-id={v.run_id}>
                        <header>
                          <h2>Spec v{v.number}</h2>
                          <Badge variant={passed ? 'positive' : v.report ? 'warning' : 'neutral'}>
                            {v.report ? (passed ? 'Passing result' : 'No passing result') : v.stage}
                          </Badge>
                          <span>
                            {v.spent} of {v.budget} attempts
                          </span>
                        </header>
                        <code>{v.run_id}</code>
                        <p>
                          {v.pool_id} · grant {v.pool_generation} · {v.approved_by ?? 'No approver'}{' '}
                          · {v.repair ? 'One repair allowed' : 'Repair disabled'}
                        </p>
                        {v.report && (
                          <div className="taskChecks">
                            {v.report.branches.flatMap((b) =>
                              b.attempts.map((a, i) => (
                                <span key={b.name + i} data-pass={a.passed}>
                                  {b.name}
                                  {i + 1} · {a.checks.filter((c) => c.passed).length}/
                                  {a.checks.length}
                                </span>
                              )),
                            )}
                          </div>
                        )}
                        <ExecutionDetails execution={v.execution} />
                      </section>
                    )
                  })}
              </div>
            ),
          },
          {
            id: 'verification',
            label: 'Verification',
            content: (
              <div className="wsPage taskVerification">
                <ReportView report={latest.report} />
              </div>
            ),
          },
        ]}
        progress={<SpecProgress step={downloadReady ? 4 : 3} compact />}
        branches={latest.report.branches}
        examples={latest.examples}
        selected={downloadReady ? selection?.branch : undefined}
        notice={
          error ||
          latest.stage === 'blocked' ||
          (!selection && (!isOwner || !grantOkay)) ||
          (selection && !downloadReady) ? (
            <>
              {error && (
                <p className="wsError" role="alert">
                  {error}
                </p>
              )}
              {latest.stage === 'blocked' && (
                <p className="wsError">
                  {latest.repair
                    ? 'Review the failed checks before revising this spec.'
                    : 'Repair was off. Revise the spec to allow one repair on B.'}
                </p>
              )}
              {!isOwner && !selection && <p>Only the owner can select a passing result.</p>}
              {!grantOkay && !selection && (
                <div className="wsRecovery">
                  <p>
                    The approved grant is out of date.{' '}
                    {readyPools.length
                      ? 'Revise the spec to confirm the current pool.'
                      : isOwner
                        ? 'Connect compute, then revise the spec.'
                        : 'Ask an owner to reconnect compute.'}
                  </p>
                  {connect}
                </div>
              )}
              {selection && !downloadReady && (
                <p role="alert">
                  The selected digest does not match a passing candidate. Export is locked.
                </p>
              )}
            </>
          ) : null
        }
        actions={
          latest.stage === 'tested' && !grantOkay && canEdit && readyPools.length ? (
            revise
          ) : latest.stage === 'tested' ? (
            finalCandidates.map((candidate) => (
              <Button
                variant="default"
                key={candidate.branch}
                size="lg"
                type="button"
                disabled={
                  stream.task?.state === 'unknown' ||
                  editing ||
                  !isOwner ||
                  !grantOkay ||
                  busy ||
                  pending
                }
                onClick={() =>
                  void post(`/api/workstreams/${stream.id}/select`, {
                    version: latest.number,
                    digest: latest.digest,
                    branch: candidate.branch,
                    sha256: candidate.attempt.sha256,
                  })
                }
                aria-label={`Select branch ${candidate.branch} candidate ${candidate.attempt.sha256}`}
              >
                Select {candidate.branch} for export
              </Button>
            ))
          ) : selection ? (
            <div className="rxDownload">
              <span className="ruiSrOnly">Selected {selection.branch}</span>
              {downloadButton}
              {requested === stream.id + ':' + latest.digest && (
                <small role="status">Download requested · local ZIP</small>
              )}
            </div>
          ) : (
            revise
          )
        }
        inboxFooter={
          <div className="rxReviewLinks">
            <a href="#/projects">Back to projects</a>
            <a href="#/tasks">All tasks</a>
            <a href="#/approvals">All reviews</a>
            {index.error && (
              <Button variant="ghost" onClick={index.reload}>
                Retry inbox
              </Button>
            )}
          </div>
        }
        activity={
          <div className="wsPage rxActivity">
            <ExecutionDetails execution={latest.execution} />
            <PathView v={latest} />
            {timeline}
            {history}
          </div>
        }
        history={
          <div className="rxHistory">
            <ExecutionDetails execution={latest.execution} />
            <div className="wsPage">
              <div className="wsNav">
                <a href="#/tasks">Task list</a>
                <Button variant="outline" disabled={pending} onClick={() => void reload()}>
                  Reload
                </Button>
                {latest.stage !== 'blocked' &&
                  (grantOkay || !readyPools.length || selection) &&
                  revise}
              </div>
              <p>
                Spec v{latest.number} · Approved by {latest.approved_by ?? 'nobody'} ·{' '}
                {latest.pool_id} generation {latest.pool_generation} ·{' '}
                {grantOkay ? 'Ready and exact' : 'unavailable or out of date'}
              </p>
              <p>Recorded Vibe 5 Flash proposals · Local processes only · No GitHub writes</p>
              <p>
                Spec SHA-256 <code>{latest.digest}</code>
              </p>
              {selection && (
                <p>
                  Selected {selection.branch} · <code>{selection.sha256}</code>
                </p>
              )}
              <PathView v={latest} />
              <ReportView report={latest.report} />
              {timeline}
              {history}
            </div>
          </div>
        }
      />
    )
  }

  const reviewing = stream?.task?.state !== 'unknown' && latest?.stage === 'review'
  const approved = stream?.task?.state !== 'unknown' && latest?.stage === 'approved'
  const awaitingDecision = reviewing || approved
  const decision = !grantOkay
    ? 'Compute grant changed'
    : reviewing
      ? 'Review this spec'
      : 'Spec approved'
  const explanation = !grantOkay
    ? readyPools.length
      ? 'Revise the spec to confirm a current pool and request a new approval.'
      : isOwner
        ? 'Reconnect compute, then revise this spec for the new grant.'
        : 'Ask the owner to reconnect compute and approve a new version.'
    : reviewing
      ? isOwner
        ? 'Approval locks this version. You decide when to start the run.'
        : 'Only the workspace owner can approve this version.'
      : canEdit
        ? 'Run the recorded proposals in isolated local processes.'
        : 'Ask an owner or operator to start the run.'
  return (
    <div className="wsPage wsWorkspace" data-request-id={rid} aria-busy={busy || pending}>
      <div className="wsTop">
        <Trail
          items={[
            { label: 'Back to projects', href: '#/projects' },
            ...(id
              ? [{ label: 'All tasks', href: '#/tasks' }, { label: id.slice(3, 11) }]
              : [{ label: 'New task' }]),
          ]}
        />
        <Button
          variant="ghost"
          size="sm"
          aria-label="Reload"
          onClick={() => void reload()}
          disabled={loading || pending}
        >
          <RotateCw size={14} aria-hidden /> <span>Reload</span>
        </Button>
      </div>
      <header className="wsIntro">
        <div className="wsOrigin">
          <GitBranch size={16} aria-hidden /> vercel/ms <span>/</span> <code>index.js</code>{' '}
          <Badge>Local replay</Badge>
          <span className="taskBlueprint">Fortnight v1</span>
        </div>
        <h1 ref={heading} tabIndex={-1}>
          Support fortnight units
        </h1>
        <p>
          Parse fortnight, fortnights, fn and ftn as 14 days. Keep existing units and formatting.
        </p>
      </header>
      {error && (
        <p className="wsError" role="alert">
          {error}
        </p>
      )}
      {id && !stream ? (
        loading ? (
          <Loading>Loading task…</Loading>
        ) : (
          <p>Task unavailable.</p>
        )
      ) : id && !latest ? (
        <p>Spec unavailable. Reload this task.</p>
      ) : (
        <>
          <SpecProgress step={!id || editing ? 0 : reviewing ? 1 : 2} />
          {(!id || editing) && (
            <>
              {editing && latest && (
                <div className="wsRevision">
                  Revising v{latest.number} · A new version needs its own approval.
                </div>
              )}
              {specForm}
              <p className="wsProvenance">
                Recorded Vibe 5 Flash proposals · Local processes only · No model calls or GitHub
                writes
              </p>
            </>
          )}
          {!id && items.length > 0 && (
            <section className="wsSaved" aria-labelledby="ws-saved">
              <h2 id="ws-saved">Saved tasks</h2>
              {items.map((item) => {
                const version = latestVersion(item)
                return (
                  <a key={item.id} href={taskHref(item)}>
                    <strong>Support fortnight units</strong>
                    <code>
                      v{item.version} · {item.id.slice(3, 11)}
                    </code>
                    <Badge>
                      {version ? stageInfo(version, item.task, readyPools).label : 'Unavailable'}
                    </Badge>
                    <ChevronRight size={16} aria-hidden />
                  </a>
                )
              })}
            </section>
          )}
          {!editing && stream && latest && (
            <>
              {stream.task?.state === 'unknown' && (
                <p role="alert" className="wsError">
                  This task record needs review. Check its history before continuing.
                </p>
              )}
              {awaitingDecision && (
                <section className="wsDecision" aria-label="Lifecycle actions">
                  <div className="wsDecisionText" role="status">
                    <h2>{decision}</h2>
                    <p>{explanation}</p>
                    <p className="wsSummaryLine">
                      v{latest.number} · {latest.pool_id} gen {latest.pool_generation} ·{' '}
                      {latest.budget} attempts · {latest.repair ? 'One repair' : 'No repair'}
                    </p>
                  </div>
                  <div className="wsDecisionActions">
                    {canEdit && (
                      <Button disabled={busy || pending} onClick={startRevision}>
                        Revise spec
                      </Button>
                    )}
                    {!grantOkay && connect}
                    {reviewing && (
                      <Button
                        variant="default"
                        disabled={!isOwner || !grantOkay || busy || pending}
                        onClick={() =>
                          void post('/api/workstreams/' + stream.id + '/approve', {
                            version: latest.number,
                            digest: latest.digest,
                          })
                        }
                      >
                        <ShieldCheck size={16} aria-hidden /> Approve spec
                      </Button>
                    )}
                    {approved && (
                      <Button
                        variant="default"
                        disabled={!canEdit || !grantOkay || busy || pending}
                        onClick={() =>
                          void post('/api/workstreams/' + stream.id + '/run', {
                            version: latest.number,
                            digest: latest.digest,
                          })
                        }
                      >
                        Run candidates
                      </Button>
                    )}
                  </div>
                </section>
              )}
              {activeRun && (
                <section aria-label="Run progress" className="wsLive">
                  {latest.stage === 'held' ? (
                    <p className="wsError" role="status">
                      Outcome unknown. Check the ledger before continuing. Automatic retry is
                      paused.
                    </p>
                  ) : (
                    <Loading rows={1}>
                      {latest.stage === 'queued'
                        ? 'Queued for a Fleet slot…'
                        : 'Testing each candidate in isolation…'}
                    </Loading>
                  )}
                  <ExecutionDetails execution={latest.execution} />
                  <PathView v={latest} />
                </section>
              )}
              {readback}
              <p className="wsProvenance">
                Recorded Vibe 5 Flash proposals · Local processes only · No model calls or GitHub
                writes
              </p>
              {timeline}
              {history}
            </>
          )}
        </>
      )}
    </div>
  )
}
