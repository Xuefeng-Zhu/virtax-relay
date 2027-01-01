import { NewTask, type TaskProject } from './NewTask'
import { TargetHistory, sameTarget } from './TaskCompute'
import { grantKey, preferredPool, savedCompute, saveCompute } from './defaultCompute'
import {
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
import { EmptyState, ErrorState } from './ui'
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
import { Textarea } from './components/ui/textarea'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { TaskProgress, PlanChanges, type Guidance, type Answer } from './TaskPlan'
import { AgentBinding, agentLabel, type AgentPair } from './AgentBinding'
import { OrderPlan, OrderReview } from './OrderReview'
import { AgentPlan, AgentTrail, TerminalGate, exampleBrief, initialFields } from './AgentOrders'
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
import { PolicyPicker, BoundRule, fields, useCatalog, type Pinned, type Picked } from './FactoryPolicy'
import './workstream.css'
import { JourneyReview, type JourneySource, type Decision } from './JourneyTask'
import type { AppSource } from './AppTask'
import { NextRun } from './NextFlow'
import { ShopRun } from './ShopRun'
import { FormReview, type FormSource } from './FormTask'
import { PathView } from './PathView'

type Example = { input: string; expected: number }
type Pool = { id: string; name: string; status: string; generation: number }

function TaskDefaultAction({ profile, pool }: { profile: string; pool: Pool }) {
  const [saved, setSaved] = useState(() => savedCompute(profile))
  if (saved === grantKey(pool)) return <p>Default for new tasks in this browser</p>
  return (
    <Button
      size="sm"
      variant="link"
      onClick={() => {
        if (saveCompute(profile, pool)) setSaved(grantKey(pool))
        else notify('Browser storage is unavailable. Your task selection still applies.', true)
      }}
    >
      Set as default for new tasks
    </Button>
  )
}
type Check = {
  group: string
  input: string
  expected: unknown
  before: unknown
  after: unknown
  passed: boolean
}
type ModelObservation = {
  model: string
  elapsed_ms: number
  cost_usd: number
  usage: { total_tokens?: number }
}
type Attempt = {
  columns?: string[]
  observed?: { valid: boolean; reason: string }[]
  proposal?: { html?: string; guard?: string }
  browser?: { chrome: string; frames: { key: string; png: string }[] }
  build?: { build_ms: number; entry_sha256: string }
  source?: string
  meta?: ModelObservation
  samples?: Record<string, string>
  sha256: string
  diff: string
  passed: boolean
  checks: Check[]
}
type Report = {
  reviews?: Array<{
    step: string
    verdict: { decision: string; shortfall_cents: number; missing_ids: number[] }
  }>
  install?: { installer: string; lock_sha256: string; install_ms: number; packages: number }
  first?: number
  probe?: string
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
export type Version = Pinned & import('./BriefTask').BriefFields & {
  requirement?: string
  agents?: AgentPair
  journey?: Decision
  question?: string
  blueprint?: 'orders' | 'orders_live' | 'github_form' | 'github_app'
  snapshot?: FormSource | AppSource
  source_ref?: string
  field_id?: string
  brief?: string
  columns?: string[]
  scope?: 'matching' | 'page'
  guidance?: Guidance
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
  events: {
    kind: string
    nonce?: string
    screens?: string[]
    at: string
    branch?: string
    attempt?: number | Attempt
    step?: string
    meta?: ModelObservation
    probe?: string
    verdict?: { decision: 'pass' | 'repair'; missing_ids: number[]; shortfall_cents: number }
    feedback?: Pick<Check, 'input' | 'expected' | 'after'>[]
  }[]
}
type Stream = {
  armed?: boolean
  task?: TaskProjection
  id: `ws_${string}`
  versions: Version[]
  title: string
  version: number
}
type Environment = { ready: boolean; reason: string }
type ListResponse = {
  items: Stream[]
  environment: Environment
  order_environment?: Environment
  order_agent?: boolean
}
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

// Tab memory only. No request text or notes in URLs or browser storage.
const revisions = new Map<string, { answer: Answer; pool: string; requirement: string }>()

export function Workstream({
  profile,
  pools,
  sampleHost,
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
  sampleHost?: { name: string; node: string; link: () => Promise<Pool | void> }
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
  const [pick,choose] = useState<Picked>({})
  const [repair, setRepair] = useState(true)
  const [answer, setAnswer] = useState<Answer>({ answer: 'matching', consistent: false, note: '' })
  const scope = answer.answer ?? 'matching'
  const pinnedVersion = location.hash.match(/\?v=([1-9]\d*)$/)?.[1]
  const [agentAvailable, setAgentAvailable] = useState(false)
  const [orderEnvironment, setOrderEnvironment] = useState<Environment | null>(null)
  const [brief, setBrief] = useState(exampleBrief)
  const [requirementDraft, setRequirementDraft] = useState('')
  const [columns, setColumns] = useState(initialFields)
  const query = new URLSearchParams(location.hash.split('?')[1])
  const issueImport = !rid && query.has('issue')
  const blueprintId = !rid && !issueImport ? query.get('factory') : null
  const catalog = useCatalog(blueprintId !== null ? profile : undefined)
  const [poolChoice, setPoolId] = useState(() => {
    const pool = !rid && preferredPool(profile, readyPools)
    return pool ? grantKey(pool) : ''
  })
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState('')
  const conflictTarget = useRef<HTMLDivElement>(null)
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState(false)
  const keys = useRef(new Map<string, string>())
  const poolTouched = useRef(false)
  const id = rid
  const latest = stream?.versions.find((v) => v.number === stream.version)
  const requiredPool = pick.rule?.pool
  const eligible = readyPools.filter((pool) => !requiredPool || pool.id === requiredPool)
  const selectedPool = eligible.find((pool) => grantKey(pool) === poolChoice)
  const fixedRow = examples.findIndex(
    (item) => item.input === '2ftn' && item.expected === 2419200000,
  )
  const errors = examples.map((_, i) => exampleError(examples, i))
  const binding = editing || !latest ? index.profiles?.orders_live : latest.agents
  const live = latest?.blueprint === 'orders_live'
  const orders = latest?.blueprint === 'orders' || live
  const guardDecision = orders || !!latest?.journey || latest?.field_id === 'shopAuto' || latest?.field_id === 'publicNext' || latest?.field_id==='nextTask'
  const visibleRule = (editing || !latest) ? pick.rule : latest.factory
  const baseLabel = orders ? 'Northwind · 766fd0d' : 'vercel/ms@1c6264b'
  const validRequirement = latest?.requirement
    ? !!requirementDraft.trim() && Array.from(requirementDraft.trim()).length <= 500
    : !latest?.request || !!latest.github || !!pick.request?.trim()
  const validSpec = validRequirement && (
    live
      ? isOwner && brief.trim().length >= 12 && columns.length >= 3
      : orders || (examples.length >= 2 && examples.length <= 5 && fixedRow >= 0 && !errors.some(Boolean))
  )

  const request = useCallback(
    async <T,>(path: string, method = 'GET', body?: unknown, permit?: string): Promise<T> => {
      const headers: Record<string, string> = {
        'X-Relay-Profile': profile,
        Accept: 'application/json',
      }
      if (permit && method==='POST' && path.endsWith('/run')) headers['X-Relay-Shop-Permit']=permit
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
      if (response.status === 409)
        throw Object.assign(new Error(await reason(response)), { status: 409 })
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
        setConflict('')
      } else {
        const result = await request<ListResponse>('/api/workstreams')
        if (version !== readVersion.current) return
        setItems(result.items)
        setAgentAvailable(result.order_agent === true)
        setEnvironment(result.environment)
        setOrderEnvironment(result.order_environment ?? {
          ready: false,
          reason: 'The order app is unavailable on this server.',
        })
        setStream(null)
      }
      setError('')
    } catch (cause) {
      if (version === readVersion.current) {
        setStream((current) => (current?.armed ? { ...current, armed: false } : current))
        setError(errorText(cause))
      }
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
    if (id || poolTouched.current || poolChoice) return
    const available = pools.filter(ready)
    const pool = requiredPool
      ? available.find((p) => p.id === requiredPool)
      : preferredPool(profile, available)
    if (pool) setPoolId(grantKey(pool))
  }, [pools, poolChoice, profile, id, requiredPool])
  useEffect(() => {
    if (conflict || pending) return
    if (
      latest?.plan_state!=='pending' &&
      latest?.stage !== 'running' &&
      latest?.stage !== 'queued' &&
      !(
        (live || latest?.blueprint === 'github_form' || latest?.blueprint === 'github_app') &&
        latest?.stage === 'approved' &&
        isOwner &&
        !editing
      )
    )
      return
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
  }, [
    latest?.stage,latest?.plan_state,
    latest?.number,
    reload,
    live,
    isOwner,
    editing,
    latest?.blueprint,
    pending,
    conflict,
  ])

  // A decision belongs to the revision on screen. Never retarget it after refocus.
  const verifyCurrent = useCallback(
    async (rejected?: string) => {
      if (!id || !latest) return
      const token = ++readVersion.current
      try {
        const fresh = await request<Stream>('/api/workstreams/' + id)
        if (token !== readVersion.current) return
        const now = fresh.versions.find((v) => v.number === fresh.version)
        if (
          !now ||
          now.digest !== latest.digest ||
          now.stage !== latest.stage ||
          now.number !== latest.number
        ) {
          setConflict(
            'This task changed in another window. ' +
              (now ? 'The current plan is v' + now.number + '. ' : '') +
              'Review it before making a new decision.',
          )
          index.reload()
        } else if (rejected) {
          setConflict(
            /stale version|digest/i.test(rejected)
              ? 'This plan could not be confirmed. Reopen the current plan to check its version.'
              : rejected,
          )
        } else if (!editing) setStream(fresh)
      } catch {
        if (token === readVersion.current)
          setConflict('Unable to confirm this plan. Check the connection before continuing.')
      }
    },
    [id, latest, request, editing, index.reload],
  )
  useEffect(() => {
    if (
      !guardDecision ||
      pending ||
      conflict ||
      !latest ||
      !['review', 'approved', 'tested', 'selected', 'blocked'].includes(latest.stage)
    )
      return
    const check = () => {
      if (document.visibilityState === 'visible') void verifyCurrent()
    }
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    return () => {
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
    }
  }, [guardDecision, latest, pending, conflict, verifyCurrent])
  useEffect(() => {
    if (!conflict) return
    conflictTarget.current?.focus({ preventScroll: true })
    conflictTarget.current?.scrollIntoView({ block: 'center' })
  }, [conflict])
  const conflictNotice = conflict && stream && (
    <div role="alert" ref={conflictTarget} tabIndex={-1} className="wsConflict">
      <div>
        <strong>Decision paused</strong>
        <p>{conflict}</p>
      </div>
      <Button
        type="button"
        onClick={() => {
          setEditing(false)
          if (pinnedVersion) location.hash = taskHref(stream)
          void reload()
        }}
      >
        Open current plan
      </Button>
    </div>
  )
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
  const post = async (path: string, body: unknown, permit?: string) => {
    if (pending || conflict) return null
    readVersion.current++
    setPending(true)
    setError('')
    try {
      const next = await request<Stream>(path, 'POST', body, permit)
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
      if (
        guardDecision &&
        latest &&
        cause instanceof Error &&
        'status' in cause &&
        cause.status === 409
      ) {
        setConflict('The server declined this decision. Checking the current version…')
        await verifyCurrent(cause.message)
      } else setError(errorText(cause))
      return null
    } finally {
      setPending(false)
    }
  }
  const grantMatches = (version: Version) => {
    const pool = pools.find((candidate) => candidate.id === version.pool_id)
    if (version.field_id === 'nextTask' && (index.error || !sameTarget(version.target, index.briefGate?.target))) return false
    return ready(pool) && pool.generation === version.pool_generation
  }
  const revisionKey =
    latest?.guidance && stream
      ? [profile, stream.id, latest.number, latest.digest, latest.stage].join(':')
      : ''
  const unchanged = !!(
    editing &&
    latest?.guidance &&
    requirementDraft.trim() === (latest.requirement ?? '') &&
    answer.answer === latest.guidance.answer &&
    answer.consistent === latest.guidance.consistent &&
    answer.note.trim() === latest.guidance.note.trim() &&
    poolChoice === latest.pool_id + ':' + latest.pool_generation
  )
  const saved = revisionKey && revisions.get(revisionKey)
  useEffect(() => {
    if (!editing || !revisionKey) return
    revisions.delete(revisionKey)
    if (!unchanged) {
      if (revisions.size >= 12) revisions.delete(revisions.keys().next().value!)
      revisions.set(revisionKey, { answer, pool: poolChoice, requirement: requirementDraft })
    }
  }, [editing, revisionKey, answer, poolChoice, requirementDraft, unchanged])
  const startRevision = () => {
    window.scrollTo(0, 0)
    if (!latest) return
    setExamples(latest.examples.map((example) => ({ ...example })))
    choose({rule:latest.factory,request:latest.request})
    setRepair(latest.repair)
    setRequirementDraft(saved ? saved.requirement : latest.requirement ?? '')
    if (latest.scope)
      setAnswer({
        answer: latest.guidance ? latest.guidance.answer : latest.scope,
        consistent: latest.guidance?.consistent ?? false,
        note: latest.guidance?.note ?? '',
      })
    if (latest.brief) setBrief(latest.brief)
    if (latest.columns) setColumns(latest.columns)
    const grant = grantMatches(latest)
      ? pools.find((p) => p.id === latest.pool_id)
      : readyPools.length === 1
        ? readyPools[0]
        : undefined
    setPoolId(grant ? grantKey(grant) : '')
    if (saved) {
      setAnswer(saved.answer)
      setPoolId(saved.pool)
    }
    poolTouched.current = true
    setEditing(true)
    setError('')
  }
  const submitSpec = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (unchanged) return
    if (!canEdit) {
      setError('Owner or operator role required.')
      return
    }
    if (!validSpec || !selectedPool || !ready(selectedPool) || (!editing && !environment?.ready)) {
      setError(
        orders
          ? 'Check the local browser and select a current Ready grant.'
          : 'Enter 2–5 valid rows and select an exact current Ready grant.',
      )
      return
    }
    if (issueImport && !pick.issue) {
      setError('Import an issue before saving, or open a new task without an issue.')
      return
    }
    if (!orders && pick.rule && pick.rule.pool !== selectedPool.id) {setError('Choose the authorized pool for this blueprint.');return}
    const body = {
      ...(!orders ? fields(pick) : {}),
      ...(latest?.requirement ? { requirement: requirementDraft.trim() } : {}),
      ...(live
        ? {
            blueprint: 'orders_live',
            brief: brief.trim(),
            columns,
            scope: 'matching',
            examples: [],
            repair: true,
          }
        : orders
          ? { blueprint: 'orders', scope, examples: [], repair: false, guidance: answer }
          : {
              examples: examples.map((example) => ({
                input: example.input,
                expected: example.expected,
              })),
              repair,
            }),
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
      revisions.delete(revisionKey)
      if (pinnedVersion) location.hash = taskHref(next) + '?v=' + next.version
      setEditing(false)
      window.scrollTo(0, 0)
    } else if (next) window.location.hash = taskHref(next)
  }
  const [requested, setRequested] = useState('')
  if (!id && !issueImport) {
    const rule = catalog.data?.blueprints.find((r) => r.mode === 'replay' && r.digest === blueprintId)
    if (blueprintId !== null && !rule) {
      if (!catalog.data && !catalog.error) return <Loading rows={2}>Loading blueprint…</Loading>
      return (
        <div className="taskCreate">
          <ErrorState
            page
            title={catalog.error || 'This blueprint version is unavailable.'}
            action={
              <Button asChild>
                <a href="#/blueprints">View blueprints</a>
              </Button>
            }
          />
        </div>
      )
    }
    const pool = rule
      ? readyPools.find((p) => p.id === rule.pool)
      : preferredPool(profile, readyPools)
    const sample = !savedCompute(profile) && (!rule || rule.pool === 'linux') ? sampleHost : undefined
    async function createTask(project: TaskProject, requirement: string) {
      const href = location.href
      const revision = readVersion.current
      const grant = pool ?? (await sample?.link())
      // Only the acknowledged grant may be used. Leaving the form cancels this second step.
      if (location.href !== href || revision !== readVersion.current) return
      if (!grant) {
        setError('Compute was not confirmed. Check Compute before trying again.')
        return
      }
      const settings = rule
        ? { ...fields({ rule, request: requirement }), examples: defaults, repair: rule.repairs === 1 }
        : project === 'orders_live'
          ? { blueprint: project, brief: requirement, columns: initialFields, scope: 'matching', examples: [], repair: true }
          : project === 'orders'
            ? { blueprint: project, requirement, scope: 'matching', examples: [], repair: false, guidance: answer }
            : { requirement, examples: defaults, repair: true }
      const next = await post('/api/workstreams', {
        ...settings,
        pool_id: grant.id,
        pool_generation: grant.generation,
      })
      if (next && location.href === href) location.hash = taskHref(next)
    }
    return (
      <NewTask
        initialProject={!rule && location.hash.split('?')[0] === '#/tasks/new/orders' ? 'orders' : 'ms'}
        blueprint={rule}
        agent={isOwner && agentAvailable ? agentLabel(binding) : undefined}
        environments={{ ms: environment, orders: orderEnvironment }}
        owner={isOwner}
        canEdit={canEdit}
        compute={pool?.name}
        sample={sample?.name}
        busy={busy || pending || loading}
        error={error}
        reload={reload}
        create={createTask}
      />
    )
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
    const attempt = branch.attempts?.at(-1)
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
  const quickSetup = !id && isOwner && sampleHost && (!requiredPool || requiredPool === 'linux')
  const connect =
    isOwner &&
    !eligible.length &&
    (pools.some((p) => (!requiredPool || p.id === requiredPool) && p.status !== 'unlinked') ? (
      <Button asChild variant="outline">
        <a href="#/compute">Check compute</a>
      </Button>
    ) : (
      <Button variant={quickSetup ? 'outline' : 'default'} onClick={link} disabled={busy || pending}>
        Connect compute
      </Button>
    ))
  const policy = (
    <>
      {!latest?.requirement && (
        <PolicyPicker
          profile={profile}
          pick={pick}
          pinned={latest}
          change={(next) => {
            choose(next)
            if (next.rule) setRepair(next.rule.repairs === 1)
            if (next.rule?.pool !== requiredPool) {
              const grant = next.rule
                ? readyPools.find((g) => g.id === next.rule?.pool)
                : preferredPool(profile, readyPools)
              setPoolId(grant ? grantKey(grant) : '')
              poolTouched.current = false
            }
          }}
        />
      )}
      <div className="wsRepair">
        <h2>Repair policy</h2>
        <label className="wsCheck">
          <Input
            type="checkbox"
            checked={repair}
            disabled={!!pick.rule}
            onChange={(event) => setRepair(event.target.checked)}
          />
          <span>Allow one repair on branch B</span>
        </label>
        <p>
          The locked case <code>2ftn</code> tests a missing alias. The recorded repair runs
          only if the failures match its original feedback.
        </p>
      </div>
    </>
  )
  const specForm = (
    <form
      className="wsComposer"
      onSubmit={submitSpec}
      aria-label={editing ? 'Revise specification' : 'Create task'}
    >
      {quickSetup && (
        <div className="wsQuickSetup">
          <div>
            <strong>Choose your default computer</strong>
            <p>Allow simulated tasks on {sampleHost.node}. No cloud charges. Nothing starts yet.</p>
          </div>
          <div>
            <Button variant="default" disabled={busy || pending || !!conflict} onClick={sampleHost.link}>
              Use {sampleHost.name}
            </Button>
            {connect}
          </div>
        </div>
      )}
      <fieldset className="wsFields" disabled={!canEdit || busy || pending || !!conflict}>
        <div className="wsDraft">
          {latest?.requirement && (
            <div className="wsEditRequirement">
              <label htmlFor="ws-requirement">Requirement</label>
              <Textarea
                id="ws-requirement"
                value={requirementDraft}
                onChange={(e) => setRequirementDraft(e.target.value)}
                required
                rows={3}
                aria-invalid={!validRequirement}
              />
              {!validRequirement && <p role="alert">Enter 1 to 500 characters.</p>}
            </div>
          )}
          {orders ? (
            <>
              {live ? (
                <AgentPlan
                  brief={brief}
                  columns={columns}
                  onBrief={setBrief}
                  onColumns={setColumns}
                />
              ) : (
                <OrderPlan scope={scope} draft={answer} change={setAnswer} revision={editing} />
              )}
            </>
          ) : (
            <>
              {policy}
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
            </>
          )}
        </div>
        <aside className="wsContext" aria-label="Run settings">
          <h2>Run settings</h2>
          {live && (
            <div className="wsLocal">
              <AgentBinding pair={binding} />
              <p>
                Up to six agent sessions with terminal consent. QA plans the browser test and
                reviews each download set. The coding agent can write a patch and repair it once.
                Use synthetic data only.
              </p>
            </div>
          )}
          <div className="wsFacts">
            <span>Base</span>
            <code>{baseLabel}</code>
            <span>Evaluation limit</span>
            <strong>
              {live
                ? 'Up to 3 browser runs'
                : orders
                  ? answer.consistent
                    ? '2 runs · 6 checks + file comparison each'
                    : '2 browser runs'
                  : repair
                    ? '3 attempts'
                    : '2 attempts'}
            </strong>
          </div>
          {!editing && (
            <div className="wsLocal">
              <div>
                <strong>Local tools</strong>
                <Badge variant={environment?.ready ? 'positive' : 'neutral'}>
                  {environment
                    ? environment.ready
                      ? orders
                        ? 'Detected'
                        : 'Verified'
                      : 'Unavailable'
                    : loading
                      ? 'Checking'
                      : 'Unknown'}
                </Badge>
              </div>
              {environment && !environment.ready && <p>{environment.reason}</p>}
              {environment?.ready && (
                <details>
                  <summary>Tool checks</summary>
                  <p>{orders ? 'Each candidate will run in a local browser.' : environment.reason}</p>
                </details>
              )}
            </div>
          )}
          {!quickSetup && (
            <>
              <label htmlFor="ws-pool">Task compute</label>
              <NativeSelect
                id="ws-pool"
                value={selectedPool ? poolChoice : ''}
                disabled={!eligible.length}
                onChange={(event) => {
                  poolTouched.current = true
                  setPoolId(event.target.value)
                }}
                required
              >
                <NativeSelectOption value="">
                  {eligible.length ? 'Select a ready pool' : 'No ready pool'}
                </NativeSelectOption>
                {pools.map((pool) => (
                  <NativeSelectOption
                    key={pool.id}
                    value={grantKey(pool)}
                    disabled={!ready(pool) || (!!requiredPool && pool.id !== requiredPool)}
                  >
                    {pool.name} · {pool.status}
                  </NativeSelectOption>
                ))}
              </NativeSelect>
              <p role="status">
                {!canEdit
                  ? 'Read-only access. Ask an owner or operator to save a spec.'
                  : !eligible.length
                    ? requiredPool
                      ? `This blueprint requires the ${requiredPool} pool. ${isOwner ? 'Connect it before saving.' : 'Ask an owner to connect it.'}`
                      : isOwner
                        ? 'Connect simulated compute before saving.'
                        : 'Ask an owner to link a sample pool.'
                    : !selectedPool && (poolChoice || (!editing && savedCompute(profile)))
                      ? 'The grant changed. Choose a current pool before saving.'
                      : requiredPool
                        ? 'This blueprint sets the compute pool.'
                        : 'Simulated compute. Saving does not start a run.'}
              </p>
              {!editing && !requiredPool && canEdit && selectedPool && (
                <TaskDefaultAction profile={profile} pool={selectedPool} />
              )}
            </>
          )}
          {unchanged && (
            <p role="status">
              Make a change before saving a new version.
            </p>
          )}
          <div className="wsSave">
            {!quickSetup && connect}
            <Button
              variant={connect ? 'outline' : 'default'}
              type="submit"
              disabled={
                unchanged || !validSpec || !ready(selectedPool) || (!editing && !environment?.ready)
              }
            >
              {pending ? 'Saving…' : editing ? 'Save new version' : 'Save spec'}
            </Button>
            {editing && (
              <Button
                type="button"
                onClick={() => {
                  revisions.delete(revisionKey)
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
              {typeof event.attempt === 'number' ? event.attempt : event.step}
            </li>
          ))}
        </ol>
      ) : (
        <EmptyState compact title="No events recorded." />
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
                {version.guidance ? (
                  <PlanChanges v={version} />
                ) : version.blueprint === 'github_form' || version.blueprint === 'github_app' ? (
                  <p>{version.brief}</p>
                ) : version.scope ? (
                  <p>
                    Export scope ·{' '}
                    {version.scope === 'matching' ? 'All matching orders' : 'Current page only'}
                  </p>
                ) : (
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
                )}
                {version.stage === 'selected' && (
                  <Button
                    className="wsSecondary"
                    onClick={() => void download(version)}
                    disabled={pending}
                  >
                    Download v{version.number} draft
                  </Button>
                )}
                {version.report &&
                  (version.scope ||
                  version.blueprint === 'github_form' ||
                  version.blueprint === 'github_app' ? (
                    <PathView v={version} />
                  ) : (
                    <ReportView report={version.report} />
                  ))}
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
  const previous = stream?.versions.find((v) => v.number === (latest?.number ?? 0) - 1)
  const unanswered = latest?.guidance?.answer === null
  const requirement = latest?.requirement ?? latest?.request
  const [firstLine, ...remaining] = requirement?.split('\n') ?? []
  const details = requirement === stream?.title ? ''
    : firstLine?.trimEnd() === stream?.title ? remaining.join('\n') : requirement
  const readback = latest && (
    <div className="wsReadback">
      <section>
        <PlanChanges v={latest} previous={previous} />
        {unanswered ? (
          <p>Choose the scope before reviewing the acceptance checks.</p>
        ) : live ? (
          <div>
            <AgentBinding pair={latest.agents} pinned />
            <AgentPlan brief={latest.brief!} columns={latest.columns!} />
          </div>
        ) : latest.scope ? (
          <OrderPlan scope={latest.scope} />
        ) : (
          <>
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
          </>
        )}
      </section>
      <aside className="wsContext" aria-label="Approval scope">
        <h2>Spec v{latest.number}</h2>
        <div className="wsFacts">
          <span>Blueprint</span>
          <strong>{latest.factory ? latest.factory.name+' v'+latest.factory.version : live ? 'Agent review v1' : orders ? 'Order export v1' : 'Fortnight v1'}</strong>
          <span>Base</span>
          <code>{baseLabel}</code>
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
  if (pinnedVersion && stream && latest && String(latest.number) !== pinnedVersion) {
    const archived = stream.versions.find((v) => String(v.number) === pinnedVersion)
    const currentPlan = <a href={taskHref(stream)}>Open current plan · v{latest.number}</a>
    return (
      <section className="wsPage wsWorkspace">
        <h1>{stream.title}</h1>
        {archived ? (
          <>
            <p role="status">
              Version {pinnedVersion} is read-only. No decisions can be made from this link.
            </p>
            <PlanChanges v={archived} />
            {currentPlan}
          </>
        ) : (
          <ErrorState
            title="This version is unavailable."
            description="No decisions can be made from this link."
            action={<Button asChild>{currentPlan}</Button>}
          />
        )}
        {history}
      </section>
    )
  }
  if (
    stream &&
    (latest?.blueprint === 'github_form' || latest?.blueprint === 'github_app') &&
    latest.snapshot &&
    latest.source_ref
  ) {
    if (latest.field_id === 'publicNext' || latest.field_id==='nextTask') return <><BoundRule v={latest} sid={stream.id} profile={profile} current={grantOkay}/><TargetHistory v={latest} current={index.error?undefined:index.briefGate?.target}/><NextRun profile={profile} key={latest.digest} v={latest} owner={isOwner && stream.task?.state!=='unknown'} busy={busy || pending || !!conflict} grant={grantOkay} ready={downloadReady} error={error} id={stream.id} conflict={conflictNotice} history={<><ExecutionDetails execution={latest.execution} />{history}</>} download={()=>void download()} action={(op,extra,permit)=>void post('/api/workstreams/'+stream.id+'/'+op,{version:latest.number,digest:latest.digest,...extra},permit).then(next=>{if(next&&op==='revise'&&pinnedVersion)location.hash=taskHref(next)+'?v='+next.version})}/>
    </>
    if (latest.field_id === 'shopAuto') return <ShopRun key={latest.digest} v={latest} owner={isOwner && stream.task?.state!=='unknown'} busy={busy || pending || !!conflict} grant={grantOkay} ready={downloadReady} error={error} id={stream.id} conflict={conflictNotice} history={<><ExecutionDetails execution={latest.execution} />{history}</>} download={()=>void download()} action={(op,extra,permit)=>void post('/api/workstreams/'+stream.id+'/'+op,{version:latest.number,digest:latest.digest,...extra},permit)}/>
    if (latest.journey)
      return (
        <JourneyReview
          key={latest.digest}
          v={latest}
          src={{ ...latest.snapshot, ref: latest.source_ref } as JourneySource}
          currentPair={index.profiles?.github_form}
          tenant={tenant}
          api={request}
          id={stream.id}
          owner={isOwner && stream.task?.state !== 'unknown'}
          armed={!!stream.armed}
          grant={grantOkay}
          ready={downloadReady}
          busy={busy || pending}
          previous={stream.versions.at(-2)}
          conflict={conflictNotice}
          {...{ pools, link, error }}
          download={() => void download()}
          action={(op, extra) =>
            void post('/api/workstreams/' + stream.id + '/' + op, {
              version: latest.number,
              digest: latest.digest,
              ...extra,
            })
          }
          history={
            <>
              <ExecutionDetails execution={latest.execution} />
              {history}
            </>
          }
        />
      )
    return (
      <FormReview
        key={latest.digest}
        v={latest}
        currentPair={
          latest.blueprint === 'github_app'
            ? index.profiles?.github_app
            : index.profiles?.github_form
        }
        src={{ ...latest.snapshot, ref: latest.source_ref }}
        id={stream.id}
        owner={isOwner && stream.task?.state !== 'unknown'}
        armed={!!stream.armed}
        grant={grantOkay}
        ready={downloadReady}
        pools={pools}
        link={link}
        error={error}
        busy={busy || pending}
        action={(op, extra) =>
          void post('/api/workstreams/' + stream.id + '/' + op, {
            version: latest.number,
            digest: latest.digest,
            ...extra,
          })
        }
        download={() => void download()}
        history={
          <>
            <ExecutionDetails execution={latest.execution} />
            {history}
          </>
        }
      />
    )
  }
  if (stream && latest?.report && !editing && !orders) {
    const links = reviewLinks(
      [stream, ...index.items.filter((item) => item.id !== stream.id)],
      readyPools,
    )
    const title = links.find((item) => item.id === stream.id)?.title ?? stream.title
    const downloadButton = (
      <Button
        variant="default"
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
        description={details || 'Parse fortnight, fortnights, fn and ftn as 14 days. Keep existing units and formatting.'}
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
        workflow={latest.factory && <BoundRule v={latest} sid={stream.id} profile={profile} />}
        progress={!latest.factory && <TaskProgress v={latest} compact />}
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
                aria-description={`Candidate SHA-256 ${candidate.attempt.sha256}`}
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
  const decision = unanswered
    ? 'Answer before approval'
    : !grantOkay
      ? 'Compute grant changed'
      : reviewing
        ? 'Review this spec'
        : 'Spec approved'
  const explanation = unanswered
    ? canEdit
      ? 'Save your answer as a new plan version.'
      : 'Ask the owner or an operator to confirm the export scope.'
    : !grantOkay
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
          ? orders
            ? live
              ? 'The QA agent tests the current export before the coding agent edits it. You decide which result to approve.'
              : 'Run the order apps locally and check actual browser downloads.'
            : 'Run the recorded proposals in isolated local processes.'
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
          onClick={() => (editing ? void verifyCurrent() : void reload())}
          disabled={loading || pending}
        >
          <RotateCw size={14} aria-hidden /> <span>Reload</span>
        </Button>
      </div>
      {orders ? (
        <header className="wsIntro">
          <div className="wsOrigin">
            <GitBranch size={16} /> Northwind Orders <span>/</span> <code>exporter.py</code>
            <Badge>
              {live ? agentLabel(binding, 'Agent CLI · Local browser') : 'Local web app'}
            </Badge>
            <span className="taskBlueprint">SQLite · 766fd0d</span>
          </div>
          <h1 ref={heading} tabIndex={-1}>
            {latest?.requirement ? stream?.title : live ? 'Reconcile filtered shipments' : 'Export filtered orders'}
          </h1>
          {requirement ? (
            details && !editing && <p className="wsRequirement">{details}</p>
          ) : (
            <p>
              {live
                ? 'Repair the export, verify its contents in Chrome and review the patch before delivery.'
                : 'Let admins export the orders they need as CSV. Keep the list available to viewers.'}
            </p>
          )}
        </header>
      ) : (
        (!rid || stream) && (
          <header className="wsIntro">
            <div className="wsOrigin">
              <GitBranch size={16} aria-hidden /> vercel/ms <span>/</span> <code>index.js</code>{' '}
              <Badge>Local replay</Badge>
              <span className="taskBlueprint">
                {visibleRule ? visibleRule.name + ' v' + visibleRule.version : 'Fortnight v1'}
              </span>
            </div>
            <h1 ref={heading} tabIndex={-1}>
              {latest?.factory || latest?.requirement ? stream?.title : pick.issue?.title || 'Support fortnight units'}
            </h1>
            {requirement ? (
              details && !editing && <p className="wsRequirement">{details}</p>
            ) : (
              <p>Parse fortnight, fortnights, fn and ftn as 14 days. Keep existing units and formatting.</p>
            )}
          </header>
        )
      )}
      {error && (!id || latest) && (
        <p className="wsError" role="alert">
          {error}
        </p>
      )}
      {latest?.factory&&id&&!editing?<BoundRule v={latest} sid={id} profile={profile}/>:(!id||latest)&&<TaskProgress v={latest} editing={editing}/>}
      {id && !stream ? (
        loading ? (
          <Loading>Loading task…</Loading>
        ) : (
          <ErrorState page title="Task unavailable." description={error} />
        )
      ) : id && !latest ? (
        <ErrorState title="Spec unavailable. Reload this task." description={error} />
      ) : orders && stream && latest?.report && !editing ? (
        <OrderReview
          key={latest.digest}
          profile={profile}
          id={stream.id}
          previous={previous}
          v={latest}
          busy={pending || busy || !!conflict}
          conflict={conflictNotice}
          owner={isOwner && stream.task?.state !== 'unknown'}
          editable={canEdit && (!live || isOwner)}
          grant={grantOkay}
          ready={downloadReady}
          downloaded={requested === stream.id + ':' + latest.digest}
          revise={startRevision}
          hasDraft={!!saved}
          download={() => void download()}
          history={
            <>
              <ExecutionDetails execution={latest.execution} />
              {timeline}
              {history}
            </>
          }
          select={(branch, sha256) =>
            void post('/api/workstreams/' + stream.id + '/select', {
              version: latest.number,
              digest: latest.digest,
              branch,
              sha256,
            })
          }
        />
      ) : (
        <>
          {(!id || editing) && (
            <>
              {editing && latest && (
                <div className="wsRevision">
                  Revising v{latest.number} · A new version needs its own approval.
                  {latest.guidance && (
                    <p>
                      Saving creates a plan for review. Unsaved edits stay in this tab while you
                      browse. Cancel revision discards them.
                    </p>
                  )}
                  {latest.guidance && <div>{latest.guidance.question}</div>}
                </div>
              )}
              {conflictNotice}
              {specForm}
              <p className="wsProvenance">
                {orders
                  ? live
                    ? 'Agent CLI · Local browser QA · Simulated pool · No GitHub writes'
                    : 'Local adaptation of cloudflare/d1-northwind · Simulated grant · No cloud or GitHub writes'
                  : 'Recorded Vibe 5 Flash proposals · Local processes only · No model calls or GitHub writes'}
              </p>
            </>
          )}
          {!id &&
            items.some((item) =>
              orders
                ? item.task?.blueprint === (live ? 'orders_live' : 'orders')
                : !item.task?.blueprint?.startsWith('orders'),
            ) && (
              <section className="wsSaved" aria-labelledby="ws-saved">
                <h2 id="ws-saved">Saved tasks</h2>
                {items
                  .filter((item) =>
                    orders
                      ? item.task?.blueprint === (live ? 'orders_live' : 'orders')
                      : !item.task?.blueprint?.startsWith('orders'),
                  )
                  .map((item) => {
                    const version = latestVersion(item)
                    return (
                      <a key={item.id} href={taskHref(item)}>
                        <strong>
                          {version?.requirement || item.task?.blueprint?.startsWith('orders')
                            ? item.title
                            : 'Support fortnight units'}
                        </strong>
                        <code>
                          v{item.version} · {item.id.slice(3, 11)}
                        </code>
                        <Badge>
                          {version
                            ? stageInfo(version, item.task, readyPools).label
                            : 'Unavailable'}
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
              {awaitingDecision && orders && (latest.guidance || live) && readback}
              {!conflict && saved && (
                <p className="wsRevision" role="status">
                  Unsaved edits for v{latest.number} in this tab. Resume the draft to review them.
                </p>
              )}
              {conflictNotice}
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
                    {canEdit && (!live || isOwner) && (
                      <Button
                        variant={unanswered ? 'default' : 'outline'}
                        disabled={busy || pending || !!conflict}
                        onClick={startRevision}
                      >
                        {unanswered
                          ? 'Answer question'
                          : latest.guidance
                            ? saved
                              ? 'Resume draft'
                              : 'Edit plan'
                            : 'Revise spec'}
                      </Button>
                    )}
                    {!grantOkay && connect}
                    {reviewing && !unanswered && (
                      <Button
                        variant="default"
                        disabled={!isOwner || !grantOkay || busy || pending || !!conflict}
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
                        disabled={
                          !canEdit ||
                          !grantOkay ||
                          busy ||
                          pending ||
                          !!conflict ||
                          (live && (!stream.armed || !isOwner))
                        }
                        onClick={() =>
                          void post('/api/workstreams/' + stream.id + '/run', {
                            version: latest.number,
                            digest: latest.digest,
                          })
                        }
                      >
                        {live ? 'Start agent run' : 'Run candidates'}
                      </Button>
                    )}
                  </div>
                </section>
              )}
              {live && approved && isOwner && grantOkay && (
                <TerminalGate v={latest} id={stream.id} armed={!!stream.armed} />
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
                        : live
                          ? 'Running coding and browser checks…'
                          : 'Testing each candidate in isolation…'}
                    </Loading>
                  )}
                  {live && <AgentTrail v={latest} />}
                  <ExecutionDetails execution={latest.execution} />
                  {!live && <PathView v={latest} />}
                </section>
              )}
              {!(awaitingDecision && orders && (latest.guidance || live)) && readback}
              <p className="wsProvenance">
                {orders
                  ? live
                    ? 'Agent CLI · Local browser QA · Simulated pool · No GitHub writes'
                    : 'Local adaptation of cloudflare/d1-northwind · Simulated grant · No cloud or GitHub writes'
                  : 'Recorded Vibe 5 Flash proposals · Local processes only · No model calls or GitHub writes'}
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
