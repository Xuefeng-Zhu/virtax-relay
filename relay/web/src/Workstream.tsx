import { Hint } from './components/ui/tooltip'
import { ExecutionDetails, type Execution } from './ExecutionDetails'
import { Trail } from './components/ui/breadcrumb'
import { notify } from './components/ui/sonner'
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
import { reviewLinks, type useWorkIndex } from './WorkIndex'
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
  const latest =
    stream && stream.versions.length ? stream.versions[stream.versions.length - 1] : undefined
  const selectedPool = pools.find((pool) => pool.id + ':' + pool.generation === poolChoice)
  const validSpec =
    examples.length >= 2 &&
    examples.length <= 5 &&
    examples.every((example) => example.input.trim() && Number.isFinite(example.expected))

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

  const post = async (path: string, body: unknown) => {
    readVersion.current++
    setPending(true)
    setError('')
    try {
      const next = await request<Stream>(path, 'POST', body)
      readVersion.current++
      setStream(next)
      if (path.endsWith('/run') && next.versions.at(-1)?.stage === 'queued')
        notify('Run queued', false, 'workstream')
      if (path.endsWith('/select') && next.versions.at(-1)?.selection)
        notify('Result selected · PR draft ready', false, 'workstream')
      index.reload()
      if (next.versions.at(-1)?.report) window.scrollTo(0, 0)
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
    } else if (next) window.location.hash = `#/projects/workstreams/${next.id}`
  }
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
    !!selection &&
    finalCandidates.some(
      (candidate) =>
        candidate.branch === selection.branch && candidate.attempt.sha256 === selection.sha256,
    )
  const updateExample = (index: number, patch: Partial<Example>) =>
    setExamples((current) =>
      current.map((example, at) => (at === index ? { ...example, ...patch } : example)),
    )
  const specForm = (
    <form
      className="wsForm"
      onSubmit={submitSpec}
      aria-label={editing ? 'Revise specification' : 'Create workstream'}
    >
      <h2>{editing ? `Revise from version ${latest?.number ?? ''}` : 'Author a specification'}</h2>
      <p>
        Author-created request · Add fortnight, fortnights, fn and ftn to the duration parser. Keep
        2ftn = 2419200000 as the repair example. Edit the other cases before review.
      </p>
      <fieldset className="wsFields" disabled={!canEdit || busy || pending}>
        <div className="wsExamples">
          {examples.map((example, index) => (
            <div className="wsExampleRow" key={index}>
              <label htmlFor={`ws-input-${index}`}>Input {index + 1}</label>
              <Input
                id={`ws-input-${index}`}
                value={example.input}
                onChange={(event) => updateExample(index, { input: event.target.value })}
                required
              />
              <label htmlFor={`ws-expected-${index}`}>Expected ms</label>
              <Input
                id={`ws-expected-${index}`}
                type="number"
                value={Number.isFinite(example.expected) ? example.expected : ''}
                onChange={(event) => updateExample(index, { expected: event.target.valueAsNumber })}
                required
              />
              <Button
                type="button"
                className="wsSecondary"
                disabled={examples.length <= 2}
                onClick={() => setExamples((current) => current.filter((_, at) => at !== index))}
                aria-label={`Remove example ${index + 1}`}
              >
                Remove
              </Button>
            </div>
          ))}
        </div>
        <Button
          type="button"
          className="wsSecondary"
          disabled={examples.length >= 5}
          onClick={() => setExamples((current) => [...current, { input: '', expected: 0 }])}
        >
          Add example
        </Button>
        <label className="wsCheck">
          <Input
            type="checkbox"
            checked={repair}
            onChange={(event) => setRepair(event.target.checked)}
          />{' '}
          Allow one recorded repair for B when failed tests match the original feedback.
        </label>
        <label htmlFor="ws-pool">Compute grant</label>
        <NativeSelect
          id="ws-pool"
          value={selectedPool ? poolChoice : ''}
          onChange={(event) => {
            poolTouched.current = true
            setPoolId(event.target.value)
          }}
          required
        >
          <NativeSelectOption value="">Select a Ready grant</NativeSelectOption>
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
        <p className="wsHint">
          {!readyPools.length
            ? isOwner
              ? 'Connect a sample pool first. This grant authorizes local execution only.'
              : 'Ask an owner to connect a pool.'
            : 'Simulated grant · Runs use local processes. Saving a spec never starts a run.'}
        </p>
        <Button
          variant="default"
          className="wsPrimary"
          type="submit"
          disabled={!validSpec || !ready(selectedPool) || (!editing && !environment?.ready)}
        >
          {pending ? 'Saving…' : editing ? 'Save new version' : 'Save spec'}
        </Button>
        {editing && (
          <Button className="wsSecondary" type="button" onClick={() => setEditing(false)}>
            Cancel revision
          </Button>
        )}
      </fieldset>
      {!canEdit && (
        <p className="wsHint">
          Viewer access is read-only. Ask an owner or operator to save a spec.
        </p>
      )}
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
            .slice(0, -1)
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
        Download PR draft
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
        description="Parse fortnight, fn and ftn without changing existing units."
        mode="Local replay"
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
                  Neither candidate passed. Revise the spec to try another run.
                </p>
              )}
              {!isOwner && !selection && <p>Only the owner can select a passing result.</p>}
              {!grantOkay && !selection && (
                <p>
                  The approved pool generation is unavailable. Check compute and revise the spec for
                  a new grant.
                </p>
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
          latest.stage === 'tested' ? (
            finalCandidates.map((candidate) => (
              <Button
                variant="default"
                key={candidate.branch}
                size="lg"
                type="button"

                disabled={editing || !isOwner || !grantOkay || busy || pending}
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
                Select {candidate.branch}
              </Button>
            ))
          ) : selection ? (
            <div className="rxDownload">
              <span className="ruiSrOnly">Selected {selection.branch}</span>
              {downloadButton}
            </div>
          ) : (
            revise
          )
        }
        inboxFooter={
          <div className="rxReviewLinks">
            <a href="#/projects">Back to projects</a>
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
                <a href="#/projects/workstreams">All workstreams</a>
                <Button variant="outline" disabled={pending} onClick={() => void reload()}>
                  Reload
                </Button>
                {latest.stage !== 'blocked' && revise}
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
  return (
    <div className="wsPage" data-request-id={rid} aria-busy={busy || pending}>
      <header className="wsHeader">
        <Trail
          items={[{ label: 'Back to projects', href: '#/projects' }, { label: 'Workstreams' }]}
        />
        <div>
          <h1>Support fortnight units</h1>
          <p>
            vercel/ms · Replay recorded Vibe 5 Flash proposals locally. No new model calls or GitHub
            writes.
          </p>
        </div>
        {isOwner && !readyPools.length && (
          <Button
            variant="default"
            type="button"
            className="wsPrimary"
            onClick={link}
            disabled={busy}
          >
            Connect compute
          </Button>
        )}
      </header>
      {error && (
        <p className="wsError" role="alert">
          {error}
        </p>
      )}
      {!id ? (
        <>
          <section className="wsEnvironment" aria-label="Compute environment">
            <strong>Local tools · {environment?.ready ? 'Ready' : 'Checking requirements'}</strong>
            {environment ? (
              <p>{environment.reason}</p>
            ) : (
              <Loading rows={1}>Checking environment…</Loading>
            )}
            <Button type="button" className="wsSecondary" onClick={() => void reload()}>
              Reload
            </Button>
          </section>
          {items.length > 0 && (
            <section className="wsList">
              <h2>Saved requests</h2>
              {loading ? (
                <Loading>Loading workstreams…</Loading>
              ) : items.length === 0 ? (
                <p>No saved requests yet.</p>
              ) : (
                <ul>
                  {items.map((item) => (
                    <li key={item.id}>
                      <a href={`#/projects/workstreams/${item.id}`}>
                        <strong>Support fortnight units</strong> ·{' '}
                        <code>{item.id.slice(3, 11)}</code> · v{item.version} ·{' '}
                        {item.versions[item.versions.length - 1]?.stage ?? 'unknown'}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
          {specForm}
        </>
      ) : (
        <>
          <nav className="wsNav" aria-label="Workstream">
            <a href="#/projects/workstreams">All workstreams</a>
            <Button type="button" className="wsSecondary" onClick={() => void reload()}>
              Reload
            </Button>
          </nav>
          {loading && !stream ? (
            <Loading>Loading workstream…</Loading>
          ) : !stream || !latest ? (
            <p>Workstream unavailable or response is incomplete.</p>
          ) : (
            <>
              <ExecutionDetails execution={latest.execution} />
              <div className="wsSpecId">
                <strong>Spec v{latest.number}</strong> · {stream.id.slice(0, 11)} ·{' '}
                <Hint label={latest.digest}>
                  <code tabIndex={0}>SHA-256 {latest.digest.slice(0, 12)}</code>
                </Hint>
              </div>
              <PathView v={latest} />
              {!editing && (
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
              )}
              {['queued', 'running', 'held'].includes(latest.stage) && (
                <p className="wsHint">Queued, running and held versions cannot be revised.</p>
              )}
              {editing && specForm}
              <section className="wsReview">
                <h3>Acceptance criteria</h3>
                <p>
                  Parse fortnight, fortnights, fn and ftn as 14 days. Keep all existing units and
                  formatting.
                </p>
                <Table className="wsTable">
                  <TableCaption>Acceptance examples</TableCaption>
                  <TableHeader>
                    <TableRow>
                      <TableHead scope="col">Input</TableHead>
                      <TableHead scope="col">Expected ms</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {latest.examples.map((example, index) => (
                      <TableRow key={index}>
                        <TableCell>{example.input}</TableCell>
                        <TableCell>{example.expected}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                <p>
                  Repair limit <strong>{latest.repair ? 'yes, B only once' : 'no'}</strong>.
                  Baseline <code>vercel/ms@1c6264b795492e8fdecbc82cb8802fcfbfc08d26</code>.
                </p>
                <details className="wsDesign">
                  <summary>Review design and dependencies</summary>
                  <p>
                    Spec SHA-256 <code>{latest.digest}</code>
                  </p>
                  <p>
                    Compare recorded proposals A and B1. B2 can run only when the failed checks
                    match its recorded feedback. A keeps its original proposal.
                  </p>
                  <p>
                    Real local POSIX fork in an isolated Python helper, explicit filesystem copies,
                    and independent Node checks on the controller. No VM or native Point in local
                    mode.
                  </p>
                </details>
                <p>
                  Sample grant{' '}
                  <strong>
                    {latest.pool_id} generation {latest.pool_generation}
                  </strong>{' '}
                  · {grantOkay ? 'Ready and exact' : 'unavailable or out of date'}.
                </p>
              </section>
              {(latest.stage === 'review' ||
                latest.stage === 'approved' ||
                (!grantOkay && !selection)) && (
                <section className="wsActions" aria-label="Lifecycle actions">
                  {latest.stage === 'review' && (
                    <Button
                      variant="default"
                      type="button"
                      className="wsPrimary"
                      disabled={editing || !isOwner || !grantOkay || busy || pending}
                      onClick={() =>
                        void post(`/api/workstreams/${stream.id}/approve`, {
                          version: latest.number,
                          digest: latest.digest,
                        })
                      }
                    >
                      Approve spec
                    </Button>
                  )}
                  {latest.stage === 'approved' && (
                    <Button
                      variant="default"
                      type="button"
                      className="wsPrimary"
                      disabled={editing || !canEdit || !grantOkay || busy || pending}
                      onClick={() =>
                        void post(`/api/workstreams/${stream.id}/run`, {
                          version: latest.number,
                          digest: latest.digest,
                        })
                      }
                    >
                      Run candidates
                    </Button>
                  )}
                  {!isOwner && ['review', 'tested'].includes(latest.stage) && (
                    <p className="wsHint">Only the owner can approve and make final selection.</p>
                  )}
                  {!grantOkay && (
                    <p className="wsHint">
                      Writes require the exact current Ready pool generation.
                    </p>
                  )}
                </section>
              )}
              {!latest.report &&
                latest.stage !== 'review' &&
                latest.stage !== 'approved' &&
                !editing &&
                (latest.stage === 'held' ? (
                  <p role="status">Outcome unknown. Review the ledger before continuing.</p>
                ) : (
                  <Loading rows={1}>
                    {latest.stage === 'queued'
                      ? 'Queued for a Fleet slot…'
                      : 'Waiting for the isolated candidate checks.'}
                  </Loading>
                ))}
              {timeline}
              {history}
            </>
          )}
        </>
      )}
    </div>
  )
}
