import { ErrorState } from './ui'
import { TaskCompute } from './TaskCompute'
import { firstSampleHost, saveCompute } from './defaultCompute'
import { Loading } from './components/ui/skeleton'
import { Hint } from './components/ui/tooltip'
import { Trail } from './components/ui/breadcrumb'
import { notify } from './components/ui/sonner'
import { SidebarProvider } from './components/ui/sidebar'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import {
  Connection,
  Enrollment,
  Highlights,
  LinkedRuns,
  extension,
  usePrivateLinks,
} from './FleetLinks'
import { NativeRecords } from './NativeRecords'
import { StartPage, Welcome, WorkspaceStart } from './FirstUse'
import { singleBase } from './links'
import {
  interruptedGeneration,
  nativeView,
  sampleView,
  readyGeneration,
  rememberInterruption,
} from './nativeGrant'
import {clearBriefSession} from './BriefTask'
import { Blueprints, Integration } from './FactoryPolicy'
import { Workstream } from './Workstream'
import { useWorkIndex, WorkIndex, workTitle, isReview, latestVersion, taskHref } from './WorkIndex'
import { RelayRail } from './RelayRail'
import { Catalog } from './Catalog'
import { Repository } from './Repository'
import { Projects } from './Factory'
import type { FactoryRequest } from './jobs'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, LogOut, Plus, Server } from 'lucide-react'
import { Rejected, Unauthorized, accessHeaders, downloadFile, short, type Command } from './model'
import './style.css'
import './fleet.css'
import Templates, { readLibrary, type TemplateRun } from './Templates'
import './workspaceShell.css'
import { BranchMachines, JobView } from './JobDetail'
import { PriorityField, sweepName } from './Intermission'
import {
  FirstRun,
  Overview,
  InboxView,
  needsReview,
  type Observations,
  type SearchView,
} from './Overview'
import Records from './Records'
import {
  AddCompute,
  Compute,
  Directory,
  PlacementBanner,
  PoolSelect,
  ProfileSwitch,
  WorkspaceSettings,
} from './Cloud'
import {
  matchesProfile,
  operates,
  readOnly,
  readProfile,
  readyPool,
  tenantName,
  type Change,
  type Pool,
  type Profile,
  type Workspace,
} from './workspace'
import {
  Modal,
  isInvoice,
  taskName,
  type Intent,
  type Controls,
  type Queue,
  type JobResponse,
  type FleetTask,
  type Priority,
} from './jobs'
export type { Detail } from './jobs'
export { JobView, publicationPlan, suggested } from './JobDetail'

export async function jobsAPI<T>(
  path: string,
  token: string,
  intent?: Intent,
  signal?: AbortSignal,
  profile?: Profile,
  native = false,
): Promise<T> {
  const headers = accessHeaders(token, profile)
  if (intent) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] = intent.key
  }
  const url = intent?.resource ? '/api/workspace/' + intent.resource : '/api/jobs' + path
  const response = await fetch(singleBase() + url, {
    method: intent ? 'POST' : 'GET',
    body: intent && JSON.stringify(intent.body),
    headers,
    signal,
    mode: 'same-origin',
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: native ? 'same-origin' : 'no-referrer',
  })
  if (response.status === 401) throw new Unauthorized()
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = typeof data?.detail === 'string' ? data.detail : data?.detail?.[0]?.msg
    const message =
      typeof detail === 'string' && !(token && detail.includes(token))
        ? detail
        : 'Request failed (' + response.status + ')'
    if (response.status >= 400 && response.status < 500 && response.status !== 408)
      throw new Rejected(message)
    throw new Error(message)
  }
  return response.json()
}

// The controller fences dispatch on missed browser heartbeats. Reads are
// deliberately separate: polling history must never refresh a grant.
export async function pulse(signal: AbortSignal) {
  const response = await fetch(singleBase() + '/api/link/pulse', {
    method: 'POST',
    headers: { ...accessHeaders('', 'atlas-owner'), 'Content-Type': 'application/json' },
    body: '{}',
    signal,
    mode: 'same-origin',
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: 'same-origin',
  })
  if (response.status === 401 || response.status === 403) throw new Unauthorized()
  // A long SDK operation can hold the host lock. The worker answered, but
  // this pulse did not renew the lease. Never exempt a worker identity conflict.
  if (response.status === 409) {
    const body = await response.json().catch(() => null)
    if (body?.detail === 'Browser heartbeat expired while waiting') return 'busy'
  }
  if (!response.ok) throw new Error('Worker link offline')
  return 'accepted'
}

export function QueueForm({
  role,
  busy,
  send,
  initial,
  urgent = false,
  batch = false,
  pools,
  native = false,
}: Controls & {
  role: Queue['role']
  initial?: FleetTask
  urgent?: boolean
  batch?: boolean
  pools?: Pool[]
  native?: boolean
}) {
  // Default once when the dialog opens. A poll can invalidate this grant,
  // but it must never switch the user's destination or adopt a new grant.
  const [selection, setSelection] = useState<Pick<Pool, 'id' | 'generation'> | undefined>(() => {
    const ready = pools?.filter(readyPool)
    if (ready?.length !== 1) return
    const [{ id, generation }] = ready
    return { id, generation }
  })
  const [confirmed, confirm] = useState(false)
  const [deadline, setDeadline] = useState('900')
  const target = pools?.find(
    (p) => p.id === selection?.id && p.generation === selection.generation && readyPool(p),
  )
  const placed = !pools || !!target
  const destination = pools && (
    <>
      <PoolSelect
        native={native}
        pools={pools}
        value={target?.id ?? ''}
        change={(id) => {
          const pool = pools.find((p) => p.id === id && readyPool(p))
          setSelection(pool && { id: pool.id, generation: pool.generation })
          confirm(false)
        }}
      />
      {selection && !target && (
        <p className="fail" role="alert">
          The selected pool or permission changed. Check Compute or choose a ready pool again.
        </p>
      )}
    </>
  )
  const [task, setTask] = useState<FleetTask>(role === 'agent' ? 'fee' : (initial ?? 'duration'))
  const eligible = operates(role) && task === 'duration'
  const [choice, choose] = useState<Priority | undefined>(
    eligible && urgent ? 'urgent' : eligible && batch ? 'batch' : undefined,
  )
  const priority = eligible ? choice : undefined
  const [title, setTitle] = useState(priority ? sweepName[priority] : taskName[task])
  function configure(next: FleetTask, nextPriority?: Priority) {
    if (title === (priority ? sweepName[priority] : taskName[task]))
      setTitle(nextPriority ? sweepName[nextPriority] : taskName[next])
    choose(nextPriority)
    setTask(next)
  }
  if (native) {
    const permitted =
      !busy &&
      role === 'owner' &&
      target?.id === 'linux' &&
      target.active_jobs === 0 &&
      target.nodes.length === 1 &&
      target.nodes[0].id === 'worker-0'
    if (confirmed && !permitted) confirm(false)
    return (
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (permitted && confirmed)
            send({
              title: 'Duration parser',
              task: 'duration',
              model: 'fixture',
              budget: 1,
              deadline_seconds: 600,
              pool_id: target.id,
              pool_generation: target.generation,
            })
        }}
      >
        <label>
          Task
          <Input readOnly value="Duration parser" />
        </label>
        {destination}
        <p>
          Up to 3 VMs and 3 Points · 10 minute job deadline. Compare two fixes and download one
          tested file. This synthetic task makes no model calls or external writes.
        </p>
        {target && target.active_jobs > 0 && (
          <p role="status">This worker already has a job. Open the existing run in Fleet.</p>
        )}
        <div className="clWizard">
          <label className="clConsent">
            <Input
              aria-label="Confirm native job"
              type="checkbox"
              required
              checked={confirmed}
              disabled={!permitted}
              onChange={(e) => confirm(e.target.checked)}
            />
            <span>
              Run on my <b>worker-0</b>. Cloud charges may apply. The job deadline does not shut
              down the host.
            </span>
          </label>
        </div>
        <Button
          type="submit"
          variant="default"
          className="dark"
          disabled={!permitted || !confirmed}
        >
          <Plus /> Queue job
        </Button>
      </form>
    )
  }
  const titleField = (
    <label>
      Title
      <Input maxLength={64} required value={title} onChange={(e) => setTitle(e.target.value)} />
    </label>
  )
  const options = (
    <>
      <label>
        Model
        <NativeSelect
          name="model"
          key={task}
          defaultValue={task === 'fee' ? 'recorded' : 'fixture'}
        >
          <NativeSelectOption value="fixture">Local fixture</NativeSelectOption>
          {task === 'fee' && (
            <NativeSelectOption value="recorded">Recorded model replay</NativeSelectOption>
          )}
        </NativeSelect>
      </label>
      {eligible && <PriorityField value={priority} change={(p) => configure(task, p)} />}
      <div className={priority ? undefined : 'flPair'}>
        {!priority && (
          <label>
            Effect budget
            <NativeSelect name="budget" defaultValue={2}>
              <NativeSelectOption value={1}>1 unit</NativeSelectOption>
              <NativeSelectOption value={2}>2 units</NativeSelectOption>
            </NativeSelect>
          </label>
        )}
        <label>
          Deadline in seconds
          <Input
            type="number"
            min={60}
            max={3600}
            name="deadline"
            required
            value={deadline}
            onChange={(e) => setDeadline(e.target.value)}
          />
        </label>
      </div>
    </>
  )
  const valid = !busy && title.trim() && placed && !readOnly(role)
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        const data = new FormData(e.currentTarget)
        if (valid)
          send({
            ...(target && { pool_id: target.id, pool_generation: target.generation }),
            title: title.trim(),
            task,
            model: String(data.get('model')),
            budget: priority ? 1 : Number(data.get('budget')),
            deadline_seconds: Number(deadline),
            ...(priority && { priority }),
          })
      }}
    >
      {pools && (
        <div className="wkChoice">
          <p>
            Each job creates one run. Choose a built-in task below or open a reviewed template to
            enter inventory data.
          </p>
          <a className="wkText" href="#/templates">
            Inventory templates <ArrowRight />
          </a>
        </div>
      )}
      {!pools && titleField}
      <label>
        Task
        <NativeSelect
          aria-label="Task"
          value={task}
          onChange={(e) => configure(e.target.value as FleetTask)}
        >
          {role !== 'agent' && (
            <NativeSelectOption value="duration">Duration parser · duration.py</NativeSelectOption>
          )}
          <NativeSelectOption value="fee">Parking fee · fee.py</NativeSelectOption>
          {role !== 'agent' && (
            <NativeSelectOption value="invoice">Invoice reconciliation</NativeSelectOption>
          )}
        </NativeSelect>
      </label>
      {destination}
      {!pools && options}
      <p>
        {pools && (
          <>
            <b>1 simulated slot · {deadline || '—'} s deadline</b>
            {target && target.used >= target.capacity && ' · Waiting for a free node'}
            <br />
          </>
        )}
        {priority
          ? priority === 'batch'
            ? 'Run 16 test batches on one emulated machine. An urgent job can interrupt the sweep. Relay resumes it automatically.'
            : 'Run 2 test batches. Relay can interrupt a longer sweep if the remaining wait exceeds the cost of sleeping and waking it.'
          : task === 'invoice'
            ? 'Local simulation · no payments. A local Python process compares synthetic records. Pause it, change the purchase order, then resume to check the new exception.'
            : 'Relay checkpoints the starting code and tests two branches. You choose which file to keep. The local emulator makes no live model calls.'}
      </p>
      {pools && (
        <details className="box clGuide">
          <summary>Advanced options</summary>
          <div className="clNodeBody clStack">
            {titleField}
            {options}
          </div>
        </details>
      )}
      <Button type="submit" variant="default" className="dark" disabled={!valid}>
        <Plus />
        Queue job
      </Button>
    </form>
  )
}

export function route(hash: string, cloud = false, native = false) {
  const machine = cloud && /^#\/compute\/(run_[a-f0-9]{32})$/.exec(hash)
  if (machine) return { page: 'compute', id: machine[1], receipt: false }
  if (cloud && (hash === '#/compute' || (!native && hash === '#/compute/virtax')))
    return { page: 'compute', id: '', receipt: false }
  if (hash === '#/runs' || (cloud && !native && hash === '#/tasks'))
    return { page: 'runs', id: '', receipt: false }
  const match = /^#\/(fleet|runs|approvals)\/(run_[0-9a-f]{32})(\/receipt)?$/.exec(hash)
  if (native) {
    if (match && match[1] !== 'approvals') return { page: match[1], id: match[2], receipt: false }
    return { page: 'fleet', id: '', receipt: false }
  }
  if (match) return { page: match[1], id: match[2], receipt: !!match[3] }
  return {
    page: hash === '#/approvals' ? 'approvals' : hash === '#/evidence' ? 'evidence' : 'fleet',
    id: '',
    receipt: false,
  }
}

export function workspaceKey(queue: Pick<Queue, 'tenant' | 'role'>) {
  return 'relay.ui1:' + queue.tenant + ':' + queue.role + ':'
}

const overview = { key: 'fleet', label: 'Home' }
const runs = { key: 'runs', label: 'Tasks' }
const projects = { key: 'projects', label: 'Projects' }
const compute = { key: 'compute', label: 'Compute', Icon: Server }
const templates = { key: 'templates', label: 'Templates' }
const reviews = [
  { key: 'approvals', label: 'Reviews' },
  { key: 'evidence', label: 'Evidence' },
]
const cloudPages = [overview, runs, compute, ...reviews]
const samplePages = [
  overview,
  projects,
  runs,
  {key:'blueprints',label:'Blueprints'},
  templates,
  compute,
  ...reviews,
  { key: 'settings', label: 'Settings' },
]
const nativePages = [overview, runs, compute]
const pageTitles: Record<string, string> = {
  projects: 'Projects', blueprints:'Blueprints',
  approvals: 'Approval inbox',
  evidence: 'Evidence',
  compute: 'Compute',
  templates: 'Templates',
  settings: 'Workspace settings',
  runs: 'Runs',
  fleet: 'Fleet overview',
}

function Dashboard({
  token,
  lock,
  profile,
  native = false,
}: {
  token: string
  lock: () => void
  profile?: Profile
  native?: boolean
}) {
  useEffect(()=>{if(profile!=='atlas-owner')clearBriefSession();return ()=>clearBriefSession()},[profile])
  const [snapshot, setQueue] = useState<Queue>()
  const [readAt, setReadAt] = useState<number>()
  const workspace = useRef('')
  const [loaded, setLoaded] = useState('')
  function currentScreen() {
    const line =
      profile && !native
        ? (location.hash.match(/^#\/tasks\/(ws_[0-9a-f]{32})(?:\?v=[1-9]\d*)?$/) ??
          location.hash.match(/^#\/tasks\/new(?:\/orders|\?(?:issue=1|factory=[a-f0-9]{64}))?$/) ??
          location.hash.match(/^#\/projects\/workstreams(?:\/(ws_[0-9a-f]{32}))?$/))
        : null
    const catalog =
      profile && !native
        ? location.hash.match(/^#\/projects\/catalog(?:\/(ra_[0-9a-f]{32})|\?(?:issue=1|factory=[a-f0-9]{64}))?$/)
        : null
    const repo =
      profile && !native ? location.hash.match(/^#\/projects\/repo(?:\/(ra_[0-9a-f]{32}))?$/) : null
    const view = !profile ? extension(location.hash) : undefined
    const screen = route(location.hash, !!profile || location.hash === '#/compute', native)
    const template =
      profile && !native ? /^#\/templates(?:\/(tr_[a-f0-9]{32}))?$/.exec(location.hash) : null
    return {
      ...screen,
      page: template
        ? 'templates'
        : profile && !native && location.hash === '#/blueprints' ? 'blueprints' : profile && !native && ['#/settings','#/settings/integrations'].includes(location.hash)
          ? 'settings'
          : profile && !native && (line || catalog || repo || location.hash === '#/projects')
            ? 'projects'
            : (view?.page ?? screen.page),
      line: Boolean(line),
      lineId: line?.[1],
      catalog: Boolean(catalog),
      catalogId: catalog?.[1],
      repo: Boolean(repo),
      repoId: repo?.[1],
      templateId: template?.[1],
      view,
    }
  }
  const [screen, navigate] = useState(currentScreen)
  const { view: panel } = screen
  const links = usePrivateLinks(!profile && !token)
  const recording = screen.page === 'evidence'
  const { page, id, receipt } = screen
  const [library, setLibrary] = useState<TemplateRun[] | null>()
  const [observations, observe] = useState<Observations>({})
  const [view, filter] = useState<SearchView>({ query: '', key: 'all' })
  const main = useRef<HTMLElement>(null)
  const previous = useRef('')
  const [initial, preset] = useState<FleetTask>()
  const [urgent, setUrgent] = useState(false)
  const [batch, setBatch] = useState(false)
  const [refresh, reload] = useState(0)
  const [creating, create] = useState(false)
  const [adding, showAdd] = useState(false)
  const [pollError, disconnect] = useState('')
  const [waitingOn, setWaitingOn] = useState(0)
  const [interrupted, setInterrupted] = useState(() => (native ? interruptedGeneration() : 0))
  const grant = native ? snapshot?.workspace?.pools.find((p) => p.id === 'linux') : undefined
  const current = readyGeneration(grant)
  const renew = current > interrupted ? current : 0
  const checking = !!renew && waitingOn === renew
  function interrupt() {
    if (!renew) return
    rememberInterruption(renew)
    setInterrupted(renew)
  }
  const offline =
    native && pollError
      ? 'Worker link offline. Showing the last known state. Actions paused while Relay retries.'
      : pollError
  const queue =
    snapshot &&
    (native
      ? nativeView(snapshot, !!offline, interrupted, checking)
      : sampleView(snapshot, !!offline))
  const [error, report] = useState('')
  const [sending, submit] = useState(false)
  const [settling, settle] = useState(false)
  const [unknown, retry] = useState<Intent & { makeDefault?: boolean }>()
  const inflight = useRef(false)
  const controller = useRef<AbortController | null>(null)
  const busy = sending || settling || !!unknown || !!offline || checking
  const needsQueue = !panel && !recording && (page !== 'compute' || !!profile)
  const selected = id && loaded === id ? observations[id] : undefined
  const ws = profile && queue?.workspace
  const sampleHost = ws && !native ? firstSampleHost(ws) : undefined
  const interruptedGrant = ws?.pools.some((p) => p.status === 'interrupted')
  const hasCompute = (!ws || ws.pools.some(readyPool)) && (!native || queue?.jobs.length === 0)
  function add() {
    report('')
    showAdd(true)
  }
  function open(next: string, showReceipt = false) {
    const from =
      page === 'approvals' || page === 'runs' ? page : page === 'projects' ? 'runs' : 'fleet'
    location.hash = '/' + from + '/' + next + (showReceipt ? '/receipt' : '')
  }
  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => {
    const read = () => {
      const next = currentScreen()
      report('')
      create(false)
      showAdd(false)
      navigate(next)
    }
    window.addEventListener('hashchange', read)
    return () => window.removeEventListener('hashchange', read)
  }, [profile, native])
  useEffect(() => {
    // Do not renew a previously interrupted grant, even on a fast reconnect.
    // Reads can continue; only a fresh, higher pool generation restarts pulses.
    if (!renew) return
    const controller = new AbortController()
    const { signal } = controller
    async function beat() {
      try {
        const result = await pulse(AbortSignal.any([signal, AbortSignal.timeout(2800)]))
        if (!signal.aborted) setWaitingOn(result === 'busy' ? renew : 0)
      } catch (error) {
        if (signal.aborted) return
        if (error instanceof Unauthorized) return lock()
        interrupt()
        disconnect('Worker heartbeat failed.')
      }
    }
    void beat()
    const timer = setInterval(beat, 3000)
    return () => {
      clearInterval(timer)
      controller.abort()
    }
  }, [renew, lock])
  useEffect(() => {
    document.title =
      (selected?.job.manifest.title ||
        (id
          ? 'Run detail'
          : screen.line
            ? screen.lineId
              ? 'Task ' + screen.lineId.slice(3, 11)
              : 'New task'
            : profile && !native && page === 'approvals'
              ? 'Reviews'
              : profile && !native && page === 'runs'
                ? 'Tasks'
                : pageTitles[page])) + ' · Relay'
  }, [page, id, selected?.job.manifest.title, profile, native, screen.line, screen.lineId])

  const visible = queue?.jobs.find((j) => j.id === id)
  // Independent panels render immediately. Move focus once before paint,
  // never after a background local-queue response has arrived.
  useLayoutEffect(() => {
    const independent = panel || page === 'evidence' || (page === 'compute' && !profile)
    if (!independent && loaded !== (id || page)) return
    const path =
      page +
      id +
      (screen.lineId ||
        screen.catalogId ||
        screen.repoId ||
        (screen.line ? 'workstreams' : screen.catalog ? 'catalog' : screen.repo ? 'repo' : '')) +
      (screen.templateId || '') +
      (location.hash === '#/compute/virtax' ? 'virtax' : '') +
      receipt +
      (panel?.target || '') +
      (panel?.run || '')
    if (path === previous.current) return
    previous.current = path
    main.current?.focus({ preventScroll: true })
    const record = receipt && document.querySelector<HTMLDetailsElement>('#receipt')
    if (record) {
      record.open = true
      record.querySelector('summary')?.focus({ preventScroll: true })
      record.scrollIntoView({ block: 'center' })
    } else window.scrollTo(0, 0)
  }, [loaded, page, id, receipt, selected, panel, profile, screen])

  useEffect(() => {
    if (sending) return
    const request = new AbortController()
    const { signal } = request
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      let interval = 2500
      try {
        const timeout = AbortSignal.any([signal, AbortSignal.timeout(12000)])
        const list = await jobsAPI<Queue>('', token, undefined, timeout, profile)
        if (signal.aborted) return
        if (
          profile &&
          (!matchesProfile(profile, list.workspace, native) ||
            list.tenant !== list.workspace?.tenant ||
            list.role !== list.workspace.role)
        )
          return lock()
        if (workspace.current && workspace.current !== workspaceKey(list)) return lock()
        workspace.current = workspaceKey(list)
        // Only fetch live destination revisions for the bounded set awaiting
        // review (at most eight active jobs), never for every archived run.
        const targets = list.jobs.filter((j) =>
          id
            ? j.id === id
            : page !== 'templates' &&
              page !== 'evidence' &&
              page !== 'compute' &&
              page !== 'settings' &&
              j.status === 'review',
        )
        const updates: Observations = {}
        await Promise.all(
          targets.map(async (j) => {
            const data = await jobsAPI<JobResponse>(
              '/' + encodeURIComponent(j.id),
              token,
              undefined,
              timeout,
              profile,
            )
            if (
              data.job.id !== j.id ||
              data.run.id !== j.id ||
              data.job.manifest.task !== j.manifest.task ||
              data.run.task !== j.manifest.task
            )
              throw new Error('Mismatched job identity')
            updates[j.id] = data
          }),
        )
        if (signal.aborted) return
        const changed = list.jobs.some(
          (j) => updates[j.id] && updates[j.id].job.status !== j.status,
        )
        // Keep counts, reasons and row state from the same snapshot as their binding.
        list.jobs = list.jobs.map((j) => updates[j.id]?.job ?? j)
        if (
          changed ||
          list.jobs.some((j) =>
            ['queued', 'running', 'publishing', 'pausing', 'cleaning'].includes(j.status),
          )
        )
          interval = 650
        if (native && interrupted) {
          const pool = list.workspace?.pools.find((p) => p.id === 'linux')
          if (!pool || pool.status === 'unlinked' || readyGeneration(pool) > interrupted) {
            rememberInterruption(0)
            setInterrupted(0)
          }
        }
        setQueue(list)
        setReadAt(Date.now())
        observe(updates)
        setLoaded(id || page)
        settle(false)
        disconnect('')
      } catch (e) {
        if (signal.aborted) return
        if (e instanceof Unauthorized) return lock()
        interrupt()
        disconnect('Cannot refresh the queue. Job actions are paused.')
      }
      if (!signal.aborted) timer = setTimeout(poll, interval)
    }
    void poll()
    return () => {
      clearTimeout(timer)
      request.abort()
    }
  }, [token, profile, screen, page, id, refresh, sending, lock, native, renew, interrupted])

  const showLibrary = !!profile && !native && !id && ['fleet', 'runs', 'compute'].includes(page)
  useEffect(() => {
    if (!showLibrary || !ws?.simulated || offline) {
      setLibrary(undefined)
      return
    }
    const scope = ws
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function refreshLibrary() {
      try {
        const { runs } = await readLibrary(scope, token, signal)
        if (!signal.aborted) setLibrary(runs)
      } catch (e) {
        if (signal.aborted) return
        if (e instanceof Unauthorized) return lock()
        setLibrary(null)
      }
      if (!signal.aborted) timer = window.setTimeout(refreshLibrary, 3500)
    }
    void refreshLibrary()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
    // A new pool observation does not change the identity of the reader.
  }, [showLibrary, ws?.profile, ws?.simulated, token, lock, offline, page])

  async function dispatch(intent: Intent & { makeDefault?: boolean }) {
    if (inflight.current) return
    inflight.current = true
    const request = new AbortController()
    controller.current = request
    const timer = setTimeout(() => request.abort(), 15000)
    submit(true)
    settle(true)
    report('')
    retry(undefined)
    try {
      if (intent.resource) {
        if (!profile) return lock()
        const ack = await jobsAPI<Workspace>('', token, intent, request.signal, profile, native)
        if (!matchesProfile(profile, ack, native))
          throw new Error('Unknown workspace acknowledgement')
        let linked: Pool | undefined
        if (intent.makeDefault && ack.simulated && intent.resource === 'compute') {
          linked = ack.pools.find((p) =>
            p.id === intent.body.pool_id && p.generation === intent.body.generation + 1 && readyPool(p),
          )
          if (linked && !saveCompute(profile, linked))
            report('Compute linked. Browser storage is unavailable for the default.')
        }
        showAdd(false)
        if (page !== 'projects') location.hash = '/compute'
        return linked
      }
      const ack = await jobsAPI<{ id: string }>(
        intent.path,
        token,
        intent,
        request.signal,
        profile,
        native,
      )
      if (
        !/^run_[0-9a-f]{32}$/.test(ack.id) ||
        (intent.path && intent.path !== '/' + encodeURIComponent(ack.id) + '/actions')
      )
        throw new Error('Missing acknowledgement')
      if (!intent.path || ack.id !== id) open(ack.id)
      create(false)
      if (!intent.path) notify('Job accepted', false, 'job-accepted')
    } catch (e) {
      if (e instanceof Unauthorized) return lock()
      if (e instanceof Rejected) report(e.message)
      else {
        interrupt()
        create(false)
        showAdd(false)
        retry(intent)
      }
    } finally {
      clearTimeout(timer)
      inflight.current = false
      submit(false)
    }
  }

  function send(body: Command | FactoryRequest) {
    if (busy || interruptedGrant || !queue || readOnly(queue.role)) return
    if (
      native &&
      (body.action
        ? !['pause', 'resume', 'cancel', 'select'].includes(String(body.action))
        : !hasCompute)
    )
      return
    if (
      !body.action &&
      ws &&
      !ws.pools.some(
        (p) => p.id === body.pool_id && p.generation === body.pool_generation && readyPool(p),
      )
    )
      return
    if (body.action && (!selected || !selected.job.actions.includes(String(body.action)))) return
    const path = body.action ? '/' + encodeURIComponent(id) + '/actions' : ''
    void dispatch({ key: workspaceKey(queue) + crypto.randomUUID(), path, body })
  }

  async function change(request: Change, makeDefault = false) {
    if (busy || !queue || ws?.role !== 'owner') return
    return dispatch({ key: workspaceKey(queue) + crypto.randomUUID(), path: '', ...request, makeDefault })
  }

  async function download() {
    if (!selected || isInvoice(selected)) return
    try {
      await downloadFile(selected.run, true, token, profile)
      notify('Artifact download started')
    } catch (e) {
      if (e instanceof Unauthorized) return lock()
      report('Could not retrieve the selected artifact.')
    }
  }

  function start(task?: FleetTask, asUrgent = false) {
    report('')
    preset(task)
    setUrgent(asUrgent)
    setBatch(false)
    create(true)
  }
  const index = useWorkIndex(
    ws?.simulated && !native ? profile : undefined,
    page + id + (screen.lineId ?? ''),
    offline ? [] : ws?.pools.filter(readyPool),
  )
  const pending = (queue?.jobs.filter(needsReview).length ?? 0) + index.pending
  const work = (view: 'fleet' | 'runs' | 'compute' | 'approvals') =>
    ws?.simulated && !native ? (
      <WorkIndex
        key={profile + view}
        index={index}
        view={view}
        canCreate={!!queue && !readOnly(queue.role)}
        grants={offline ? [] : ws.pools.filter(readyPool)}
        profile={profile}
      />
    ) : null
  const awaitingHistory = showLibrary && library === undefined && !offline
  const machines = !!id && page === 'compute'
  const setupFirst = location.hash === '#/compute/virtax'
  const githubCompute = ws?.simulated && !native && !index.shop && !index.nextFlow && !index.formAgent && (
    <TaskCompute owner={profile === 'atlas-owner'} detail session={index.briefGate}
      error={index.error} retry={index.reload} />
  )
  const activeLine = index.items.find((item) => item.id === screen.lineId)
  const reviewingResult = activeLine && ['tested', 'selected'].includes(latestVersion(activeLine)?.stage ?? '')
  const activePage =
    screen.line && location.hash.startsWith('#/tasks/')
      ? reviewingResult ? 'approvals' : 'runs'
      : activeLine
        ? isReview(activeLine)
          ? 'approvals'
          : 'runs'
        : screen.templateId || (id && page === 'fleet')
          ? 'runs'
          : page
  return (
    <SidebarProvider className={profile ? 'fleet clApp rxWorkspace' : 'fleet lnApp rxWorkspace'}>
      <RelayRail
        key={native ? 'native' : (profile ?? 'fleet')}
        scope={
          ws && !native
            ? tenantName[ws.tenant] + ' · ' + ws.role
            : native
              ? 'Private Virtax'
              : 'Relay Fleet'
        }
        destinations={[
          ...index.items.map((item) => ({
            id: item.id,
            label: workTitle(item),
            hint: 'v' + item.version + ' · ' + item.id.slice(3, 11),
            keywords: [item.id, item.title, 'vercel/ms'],
            group: 'Tasks' as const,
            href: taskHref(item),
          })),
          ...(queue?.jobs ?? []).map((job) => ({
            id: job.id,
            label: job.manifest.title,
            hint: job.status + ' · ' + job.id.slice(4, 12),
            keywords: [job.id, job.status, job.manifest.task],
            group: 'Other runs' as const,
            href: '#/runs/' + job.id,
          })),
          ...(ws?.simulated && !native ? (library ?? []) : []).map((run) => ({
            id: run.id,
            label: run.name,
            hint: 'v' + run.version + ' · ' + run.id.slice(3, 11),
            keywords: [run.id, run.status, 'template'],
            group: 'Other runs' as const,
            href: '#/templates/' + run.id,
          })),
        ]}
        active={activePage}
        pages={native ? nativePages : profile ? samplePages : cloudPages}
        mode={
          native
            ? offline
              ? 'Private link offline'
              : 'Private Virtax'
            : page === 'evidence'
              ? panel
                ? 'Recorded AWS'
                : 'Recorded trials'
              : panel || (!profile && page === 'compute')
                ? panel && panel.target !== 'single' && links.enabled.includes(panel.target)
                  ? links[panel.target].offline
                    ? 'Link offline'
                    : 'Private link'
                  : links.enabled.length
                    ? 'Owner links'
                    : 'Local emulator'
                : profile
                  ? 'Local simulation'
                  : selected && isInvoice(selected)
                    ? 'Local Python'
                    : 'Local emulator'
        }
        workspace={
          ws && !native && <ProfileSwitch ws={ws} disabled={sending || settling || !!unknown} />
        }
        role={queue?.role}
        back={
          native &&
          singleBase() && (
            <a aria-label="All compute" className="lnReturn" href="/#/compute">
              <ArrowLeft />
              <span>All compute</span>
            </a>
          )
        }
        settings={!!ws?.simulated && !native}
        pending={pending}
        footer={
          !!token && (
            <Hint label="Sign out" side="right">
              <Button className="outline" onClick={lock} aria-label="Sign out">
                <LogOut />
                <span>Sign out</span>
              </Button>
            </Hint>
          )
        }
        action={
          page !== 'templates' &&
          page !== 'settings' && page !== 'blueprints' &&
          page !== 'projects' &&
          !(ws?.simulated && !id && (page === 'runs' || page === 'approvals' ||
            (page === 'fleet' && !queue?.jobs.length))) &&
          queue &&
          !readOnly(queue.role) &&
          (!native || !queue.jobs.length) &&
          !panel && (
            <Hint
              label={
                hasCompute
                  ? ws?.simulated
                    ? 'Start a built-in sample job'
                    : 'New job'
                  : 'Connect an authorized pool first'
              }
              side="right"
            >
              <span className="rxActionHint" tabIndex={hasCompute ? undefined : 0}>
                <Button
                  aria-label="New job"
                  variant={hasCompute && !ws?.simulated ? 'default' : 'outline'}
                  className={hasCompute && !ws?.simulated ? 'dark rxNewJob' : 'outline rxNewJob'}
                  disabled={busy || !hasCompute}
                  onClick={() => start()}
                >
                  <Plus />
                  <span>
                    New job{ws?.simulated && <span className="taskSample"> · Sample</span>}
                  </span>
                </Button>
              </span>
            </Hint>
          )
        }
      />
      <main className={screen.lineId ? 'flWrap rxLine' : 'flWrap'} ref={main} tabIndex={-1}>
        {offline && needsQueue && (!queue || loaded !== (id || page)) ? (
          <ErrorState
            page
            title={native ? 'Worker link offline' : 'Queue unavailable'}
            description={native ? 'Check the private link while Relay retries.' : offline}
            action={<Button onClick={() => reload((x) => x + 1)}>Retry</Button>}
          />
        ) : offline && (
          <div role="alert" className="banner fail">
            {offline}
            <Button className="outline" onClick={() => reload((x) => x + 1)}>
              Retry
            </Button>
          </div>
        )}
        {error && !creating && !adding && (
          <div role="alert" className="banner fail">
            {error}
            <Button className="outline" onClick={() => report('')}>
              Dismiss
            </Button>
          </div>
        )}
        {unknown && (
          <div role="alert" className="banner">
            No confirmation for{' '}
            {unknown.resource === 'members'
              ? 'access change'
              : unknown.body.action || 'job creation'}
            {unknown.path && ' on run ' + short(unknown.path.split('/')[1])}. Check history. A retry
            uses the same key.
            <Button
              className="outline"
              disabled={sending || settling || !!offline}
              onClick={() => dispatch(unknown)}
            >
              Retry request
            </Button>
            <Button className="outline" onClick={() => retry(undefined)}>
              Dismiss
            </Button>
          </div>
        )}
        {adding && ws && (
          <AddCompute
            ws={ws}
            readAt={readAt}
            refresh={() => reload((v) => v + 1)}
            busy={busy}
            change={change}
            close={() => showAdd(false)}
            error={offline || error}
          />
        )}
        {panel && recording ? (
          <NativeRecords key={panel.target} target={panel.target} />
        ) : panel ? (
          <Connection key={panel.target} target={panel.target} links={links} run={panel.run} />
        ) : page === 'compute' && !profile ? (
          <Enrollment
            links={links}
            localBatch={
              queue && operates(queue.role) && !busy
                ? () => {
                    start('duration')
                    setBatch(true)
                  }
                : undefined
            }
          />
        ) : page === 'evidence' ? (
          <Records highlights={!profile && <Highlights />} />
        ) : queue && loaded === (id || page) ? (
          id ? (
            <>
              <Trail
                className="ovBack"
                items={[
                  {
                    href: page === 'runs' && visible?.manifest.brief ? '#/projects' : '#/' + page,
                    label: (
                      <>
                        {' '}
                        <ArrowLeft /> Back to{' '}
                        {machines
                          ? 'compute'
                          : page === 'approvals'
                            ? 'inbox'
                            : page === 'runs'
                              ? visible?.manifest.brief
                                ? 'projects'
                                : 'runs'
                              : 'fleet'}
                      </>
                    ),
                  },
                  { label: <code>{short(id)}</code> },
                ]}
              />
              {ws && visible?.placement && (
                <PlacementBanner
                  placement={visible.placement}
                  native={native}
                  liveGeneration={grant?.generation}
                />
              )}
              {machines && selected && visible?.placement ? (
                <section className="wkMachines">
                  <div className="ovTitle ovRunTitle">
                    <div>
                      <h1>{selected.job.manifest.title}</h1>
                      <p>
                        {native ? 'Private Virtax' : 'Local simulation'} · {short(id)} ·{' '}
                        {selected.job.status}
                      </p>
                    </div>
                    <a href={'#/runs/' + id}>
                      Open run <ArrowRight />
                    </a>
                  </div>
                  <div className="box jdAudit">
                    {isInvoice(selected) ? (
                      <h2>This invoice runs in a local process.</h2>
                    ) : !selected.run.branches.length ? (
                      <h2>No branch machines recorded.</h2>
                    ) : (
                      <BranchMachines run={selected.run} />
                    )}
                    <p>
                      The pool records the last dispatch. A branch’s last reported worker can differ
                      from that node. Retained records do not confirm that a VM is still running.
                    </p>
                  </div>
                </section>
              ) : selected && !machines ? (
                <JobView
                  key={id}
                  native={native}
                  handoffGeneration={
                    native && ws && matchesProfile('atlas-owner', ws, true) && singleBase()
                      ? readyGeneration(ws.pools.find((p) => p.id === 'linux'))
                      : 0
                  }
                  data={selected}
                  busy={busy || interruptedGrant || readOnly(queue.role)}
                  send={send}
                  download={download}
                  queueUrgent={
                    operates(queue.role) && hasCompute ? () => start('duration', true) : undefined
                  }
                />
              ) : !visible && !settling ? (
                <ErrorState
                  page
                  title="Run unavailable"
                  description="This run is missing or outside this workspace."
                  action={
                    <Button asChild>
                      <a href="#/runs" className="button outline">
                        View all runs
                      </a>
                    </Button>
                  }
                />
              ) : (
                !offline && <Loading>Loading run…</Loading>
              )}
            </>
          ) : page === 'blueprints' && profile && ws?.simulated && !native ? (
            <Blueprints key={profile} profile={profile} />
          ) : page === 'settings' && profile && ws?.simulated && !native ? (
            location.hash==='#/settings/integrations'?<Integration key={profile} profile={profile}/>:<>
            <WorkspaceSettings ws={ws} busy={busy} change={change} />
            <div className="fpLine fpIntegrations"><b>Integrations</b><a href="#/settings/integrations">GitHub · repository access →</a></div></>
          ) : page === 'compute' && ws ? (
            <>
              {setupFirst && githubCompute}
              <Compute
                ws={ws}
                jobs={queue.jobs}
                templates={library ?? undefined}
                historyUnavailable={showLibrary && (library === null || !!offline)}
                historyLoading={awaitingHistory}
                busy={busy}
                add={add}
                change={change}
                firstJob={
                  !index.items.length &&
                  hasCompute &&
                  !busy &&
                  operates(queue.role) &&
                  !queue.jobs.length &&
                  (!showLibrary || library?.length === 0)
                    ? () => start('duration')
                    : undefined
                }
              />
              {work('compute')}
              {!setupFirst && githubCompute}
            </>
          ) : page === 'projects' && ws?.simulated && profile && !native ? (
            screen.line ? (
              <Workstream
                key={profile + location.hash}
                rid={screen.lineId}
                index={index}
                jobReviews={queue.jobs
                  .filter((job) => needsReview(job) || job.status === 'completed')
                  .map((job) => ({
                    id: job.id,
                    title: job.manifest.title,
                    subtitle: job.manifest.artifact + ' · ' + short(job.id),
                    href: '#/approvals/' + job.id,
                    done: job.status === 'completed' && !needsReview(job),
                  }))}
                profile={profile}
                link={add}
                sampleHost={sampleHost && {
                  ...sampleHost,
                  link: () => change({
                    resource: 'compute',
                    body: { action: 'link', pool_id: 'linux', generation: 0, nodes: [sampleHost.node] },
                  }, true),
                }}
                pools={ws.pools}
                busy={busy}
              />
            ) : screen.catalog ? (
              <Catalog
                key={profile + screen.catalogId}
                rid={screen.catalogId}
                forms={index.formAgent}
                briefGate={index.briefGate} nextFlow={index.nextFlow}
                shop={index.shop}
                currentPair={index.briefGate || index.nextFlow || index.shop || index.formAgent === 'app' || index.formAgent === 'pages' ? index.profiles?.github_app : index.profiles?.github_form}
                pools={ws.pools}
                busy={busy}
                link={add}
                profile={profile}
              />
            ) : screen.repo ? (
              <Repository
                key={profile + screen.repoId}
                pools={ws.pools}
                busy={busy}
                link={add}
                profile={profile}
                rid={screen.repoId}
              />
            ) : (
              <Projects
                key={profile}
                index={index}
                queue={queue}
                profile={profile}
                busy={busy}
                link={add}
                send={send}
              />
            )
          ) : page === 'templates' && ws?.simulated && profile && !native ? (
            <Templates
              key={ws.profile + (screen.templateId || '')}
              ws={ws}
              token={token}
              lock={lock}
              runId={screen.templateId}
              offline={!!offline || busy}
            />
          ) : page === 'approvals' ? (
            <InboxView
              work={work('approvals')}
              hasWork={
                index.items.some((item) =>
                  isReview(item, offline ? [] : ws?.pools.filter(readyPool)),
                ) ||
                index.error ||
                index.loading
              }
              queue={queue}
              observations={observations}
              open={open}
            />
          ) : awaitingHistory && !queue.jobs.length ? (
            <Loading>Loading run history…</Loading>
          ) : page === 'fleet' &&
            !queue.jobs.length &&
            !index.items.length &&
            !index.error &&
            !index.loading &&
            (!showLibrary || library?.length === 0) &&
            ws ? (
            <WorkspaceStart
              ws={ws}
              add={add}
              start={() => start('duration')}
              busy={busy}
              offline={!!offline}
            />
          ) : page === 'fleet' &&
            !queue.jobs.length &&
            !profile &&
            !token &&
            operates(queue.role) ? (
            <>
              <LinkedRuns links={links} />
              <Welcome enabled={links.enabled} sample={() => start('duration')} />
              <FirstRun queue={queue} start={start} busy={busy} />
            </>
          ) : (
            <>
              <LinkedRuns links={links} />
              {awaitingHistory && <Loading>Loading inventory runs…</Loading>}
              <Overview
                workPending={index.pending}
                workUnavailable={index.loading || index.error}
                work={work(page === 'runs' ? 'runs' : 'fleet')}
                hasWork={index.items.length > 0 || (!!ws?.simulated && page === 'runs')}
                mode={page === 'runs' ? 'runs' : 'overview'}
                templates={showLibrary ? (library ?? undefined) : undefined}
                templatesUnavailable={showLibrary && (library === null || !!offline)}
                queue={queue}
                observations={observations}
                open={open}
                busy={busy}
                start={start}
                add={add}
                view={view}
                filter={filter}
              />
            </>
          )
        ) : (
          !offline && <Loading>Loading the queue…</Loading>
        )}
        {creating && queue && (
          <Modal title="New job" close={() => create(false)}>
            {(offline || error) && (
              <p role="alert" className="fail">
                {offline || error}
              </p>
            )}
            {!profile && (
              <div className="lnDestination">
                <span>Local emulator</span>
                <a href="#/compute" onClick={() => create(false)}>
                  Choose compute <Server />
                </a>
              </div>
            )}
            <QueueForm
              native={native}
              role={queue.role}
              pools={ws?.pools}
              send={send}
              busy={busy}
              initial={initial}
              urgent={urgent}
              batch={batch}
            />
          </Modal>
        )}
      </main>
    </SidebarProvider>
  )
}

export default function Fleet({
  cloud = false,
  native = false,
}: {
  cloud?: boolean
  native?: boolean
}) {
  const [token, authenticate] = useState<string | null>('')
  const [failed, fail] = useState(false)
  const lock = useRef(() => authenticate(null)).current
  useEffect(() => {
    if (!token) return
    window.addEventListener('pagehide', lock)
    return () => window.removeEventListener('pagehide', lock)
  }, [token, lock])
  useEffect(() => {
    if (!cloud) return
    // A browser history snapshot may predate operator revocation or a pool
    // change. Hide it before caching and re-read the profile on restoration.
    const hide = (event: PageTransitionEvent) => {
      if (event.persisted) document.body.hidden = true
    }
    const recheck = (event: PageTransitionEvent) => {
      if (event.persisted) location.reload()
    }
    window.addEventListener('pagehide', hide)
    window.addEventListener('pageshow', recheck)
    return () => {
      window.removeEventListener('pagehide', hide)
      window.removeEventListener('pageshow', recheck)
    }
  }, [cloud])
  if (cloud) {
    if (native)
      return token === null ? (
        <main className="flWrap clLanding">
          <ErrorState
            page
            title="Worker access unavailable"
            description="Relay could not confirm this workspace. Check the private link and reload."
          />
        </main>
      ) : (
        <Dashboard token="" lock={lock} profile="atlas-owner" native />
      )
    const profile = readProfile(location.search)
    if (!profile && token !== null && !location.search) return <StartPage />
    if (!profile || token === null)
      return (
        <main className="flWrap clLanding">
          <Directory denied={token === null} />
        </main>
      )
    return <Dashboard token="" lock={lock} profile={profile} />
  }
  if (token !== null) return <Dashboard token={token} lock={lock} />
  return (
    <main className="wrap">
      <form
        className="box signIn"
        onSubmit={(e) => {
          e.preventDefault()
          const input = e.currentTarget.elements.namedItem('access') as HTMLInputElement
          const value = input.value.trim()
          input.value = ''
          if (value) {
            fail(true)
            authenticate(value)
          }
        }}
      >
        <div className="brand">
          <img src="/symbol.svg" alt="" />
          Relay
        </div>
        <h1>Open the job queue</h1>
        <p>Use a Relay access token. It stays in this tab’s memory until sign-out or reload.</p>
        <label>
          Access token
          <Input name="access" type="password" autoComplete="off" required autoFocus />
        </label>
        {failed && (
          <p className="fail" role="alert">
            Sign in again to open this workspace.
          </p>
        )}
        <Button type="submit" variant="default" className="dark">
          Sign in
        </Button>
      </form>
    </main>
  )
}
