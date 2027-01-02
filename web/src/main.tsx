import { EmptyState, ErrorState } from './ui'
import { Spinner } from './components/ui/spinner'
import { Loading } from './components/ui/skeleton'
import { TooltipProvider } from './components/ui/tooltip'
import { notify, toast, Toaster } from './components/ui/sonner'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowDownToLine,
  Check,
  ChevronDown,
  Clock3,
  History,
  KeyRound,
  LogOut,
  Plus,
} from 'lucide-react'
import {
  api,
  downloadFile,
  Rejected,
  Unauthorized,
  unresolved,
  saveIntents,
  type Intent,
  pending,
  removed,
  short,
  time,
  type Command,
  type Listing,
  type Operation,
  type Run,
} from './model'
import { Dialogs } from './Dialogs'
import { RestoreEvidence } from './RestoreEvidence'
import { ProofLab } from './ProofLab'
import { Graph } from './Graph'
import { describe, Inspector, Result, Sidebar, type DialogKind } from './Panels'
import './style.css'
import Fleet from './Fleet'
import LiveFactory from './LiveFactory'
import './relaySystem.css'
import './controls.css'
import './navigation.css'
import './motion.css'

function SignIn({
  error,
  authenticate,
}: {
  error: string
  authenticate: (token: string) => Promise<void>
}) {
  const field = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  return (
    <main className="wrap">
      <form
        className="box signIn"
        autoComplete="off"
        onSubmit={async (event) => {
          event.preventDefault()
          if (busy || !field.current) return
          const value = field.current.value.trim()
          field.current.value = ''
          setBusy(true)
          await authenticate(value)
          setBusy(false)
          field.current?.focus()
        }}
      >
        <div className="brand">
          <img src="/symbol.svg" alt="" />
          Relay
        </div>
        <h1>Open your workspace</h1>
        <p>Enter a Relay access token. It stays in memory until you sign out or reload this tab.</p>
        <label>
          Access token
          <Input
            ref={field}
            type="password"
            autoFocus
            required
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            disabled={busy}
            pattern="[a-zA-Z0-9._~+\/\-]+=*"
            title="Enter only the token, without the Bearer prefix"
          />
        </label>
        {error && (
          <span className="fail" role="alert">
            {error}
          </span>
        )}
        <Button type="submit" variant="default" className="dark" disabled={busy}>
          {busy ? <Spinner /> : <KeyRound />}
          {busy ? 'Checking access…' : 'Sign in'}
        </Button>
      </form>
    </main>
  )
}

function App() {
  const token = useRef('')
  const [locked, setLocked] = useState(false)
  const [listing, setListing] = useState<Listing>()
  const [run, setRun] = useState<Run>()
  const [id, focus] = useState('')
  const [dialog, setDialog] = useState<{ kind: DialogKind; op?: Operation }>()
  // A new operation can finish while the previous toast is still leaving.
  // Never reuse that toast's ID or its pending dismissal will hide this reply.
  const lastNotice = useRef<string | number | undefined>(undefined)
  function setNotice(value?: { message: string; error?: boolean }) {
    if (lastNotice.current !== undefined) toast.dismiss(lastNotice.current)
    lastNotice.current = value ? notify(value.message, value.error) : undefined
  }
  const [submitting, submittingNow] = useState(false)
  const [tracking, track] = useState<string[]>([])
  const [unanswered, setUnanswered] = useState<Intent[]>([])
  const revision = useRef(0)
  const inFlight = useRef(false)
  const [failure, setFailure] = useState('')
  const fee = run?.task === 'fee'
  const b =
    run?.branches.find((a) => a.id === (id || (fee && run.selected?.branch_id))) ||
    run?.branches.at(-1)
  const busy = submitting || !!run?.operations.some(pending)
  const open = (kind: DialogKind, op?: Operation) => setDialog({ kind, op })
  const close = () => setDialog(undefined)

  function lock(message = '') {
    ++revision.current
    token.current = ''
    setLocked(true)
    setRun(undefined)
    setListing(undefined)
    focus('')
    track([])
    close()
    setNotice(undefined)
    setUnanswered([])
    setFailure(message)
  }
  function expired() {
    lock('Access expired or the token was not accepted. Enter a valid Relay token.')
  }
  function loadError(e: unknown) {
    if (e instanceof Unauthorized) {
      if (token.current) expired()
      else lock()
    } else if (locked) {
      lock('Unable to reach the controller. Check the connection and try again.')
    } else setFailure(String(e))
  }
  async function load() {
    const request = ++revision.current
    try {
      const list = await api<Listing>('', token.current)
      if (request !== revision.current) return
      if (token.current && (!list.tenant || !list.role)) throw new Unauthorized()
      const requested = location.hash.slice(1)
      const rid = list.runs.find((a) => a.id === requested)?.id || list.runs[0]?.id
      const next = rid ? await api<Run>('/' + rid, token.current) : undefined
      if (request !== revision.current) return
      if (rid) history.replaceState(null, '', '#' + rid)
      if (!token.current) setUnanswered(unresolved(!!list.role))
      setListing(list)
      setRun(next)
      setLocked(false)
      setFailure('')
    } catch (e) {
      if (request === revision.current) loadError(e)
    }
  }
  useEffect(() => {
    void load()
    const clear = () => {
      if (token.current) lock()
    }
    window.addEventListener('pagehide', clear)
    return () => window.removeEventListener('pagehide', clear)
  }, [])
  const reading = !dialog || ['operation', 'history', 'activity', 'ledger'].includes(dialog.kind)
  useEffect(() => {
    if (!run || submitting || !reading) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      const request = revision.current
      try {
        const next = await api<Run>('/' + run.id, token.current)
        if (cancelled || request !== revision.current) return
        setRun(next)
        setFailure('')
      } catch (e) {
        if (!cancelled && request === revision.current) loadError(e)
      } finally {
        if (!cancelled) timer = setTimeout(poll, 4000)
      }
    }
    timer = setTimeout(poll, busy || tracking.length ? 300 : 4000)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [run, submitting, reading, busy, tracking])
  useEffect(() => {
    const op = run?.operations.find((o) => tracking.includes(o.id) && !pending(o))
    if (!run || !op) return
    if (op.kind === 'fork' && op.result?.branch_id) focus(op.result.branch_id)
    const message =
      op.error ||
      (op.kind === 'restore'
        ? 'Branch restored · current policy v' + op.result?.policy_version + ' retained'
        : describe(run, op).title)
    setNotice({ message, error: op.status !== 'succeeded' })
    track((ids) => ids.filter((id) => id !== op.id))
  }, [run, tracking])

  function choose(rid: string) {
    close()
    location.hash = rid
    if (!token.current) return location.reload()
    focus('')
    track([])
    setRun(undefined)
    setListing(undefined)
    setNotice(undefined)
    void load()
  }
  async function download(artifact: boolean) {
    if (!run) return
    try {
      await downloadFile(run, artifact, token.current)
    } catch (e) {
      if (e instanceof Unauthorized) expired()
      else setNotice({ message: 'Download failed. Check access and try again.', error: true })
    }
  }
  function remember(entries: Intent[]) {
    saveIntents(entries, !!listing?.role)
    setUnanswered(entries)
  }
  function send(cmd: Command) {
    const start = cmd.kind === 'start'
    const data = start
      ? { provider: listing!.provider, ...(cmd.task === 'fee' && { task: 'fee' }) }
      : cmd.kind === 'policy'
        ? cmd
        : { branch_id: b!.id, generation: b!.generation, ...cmd }
    return dispatch({
      key: crypto.randomUUID(),
      path: start ? '' : '/' + run!.id + '/operations',
      data,
      provider: listing!.provider,
    })
  }
  async function dispatch(intent: Intent) {
    if (inFlight.current) return
    inFlight.current = true
    const request = ++revision.current
    close()
    setNotice(undefined)
    submittingNow(true)
    const others = unanswered.filter((item) => item.key !== intent.key)
    try {
      remember([...others, intent])
      const op = await api<Operation>(intent.path, token.current, intent)
      if (request !== revision.current) return
      remember(others)
      if (!intent.path || op.run_id !== run?.id) {
        choose(op.run_id)
        return
      }
      track((ids) => [...ids, op.id])
      await load()
    } catch (e) {
      if (request !== revision.current) return
      if (e instanceof Unauthorized) return expired()
      if (e instanceof Rejected) remember(others)
      setNotice({ message: String(e), error: true })
    } finally {
      inFlight.current = false
      submittingNow(false)
    }
  }

  if (locked)
    return (
      <SignIn
        error={failure}
        authenticate={(value) => {
          token.current = value
          return load()
        }}
      />
    )

  const activeOp = run?.operations.find(pending)
  const live = run?.branches.filter((branch) => !removed(run, branch.machine_id)) ?? []
  const stateLabel = live.some((branch) => branch.phase === 'running')
    ? 'Active'
    : live.some((branch) => branch.phase === 'uncertain')
      ? 'Review'
      : live.length
        ? 'Hibernated'
        : run?.branches.length
          ? run.operations.some((o) => o.kind === 'worker_loss' && o.status === 'review')
            ? 'Blocked'
            : 'Removed'
          : 'Review'
  const controls = run &&
    b && {
      run,
      active: b,
      role: listing?.role,
      download,
      busy,
      submitting,
      open,
      send,
      focus: (a: typeof b) => focus(a.id),
    }
  return (
    <>
      <header>
        <nav className="wrap">
          <div className="brand">
            <img src="/symbol.svg" alt="" />
            Relay
          </div>
          <span className="slash">/</span>
          <Button
            variant="plain"
            className="runSwitch"
            onClick={() => {
              void load()
              open('runs')
            }}
            disabled={!run || submitting}
          >
            <History />
            <span>Runs</span>
            {run && <code>{short(run.id)}</code>}
            <ChevronDown />
          </Button>
          {listing && (
            <Badge className="mode">
              <i />
              {listing.provider === 'emulator' ? 'Local emulator' : 'Virtax native'}
            </Badge>
          )}
          {listing?.role !== 'read' && (
            <Button
              className="outline new"
              disabled={submitting || !listing}
              onClick={() => open('start')}
            >
              <Plus />
              New run
            </Button>
          )}
        </nav>
      </header>
      <main className="wrap">
        {listing?.role && (
          <div className="scope between">
            <span>
              <KeyRound />
              {listing.tenant} ·{' '}
              {listing.role === 'read'
                ? 'Read only'
                : listing.role === 'agent'
                  ? 'Agent'
                  : 'Operator'}
            </span>
            <Button variant="link" className="link" onClick={() => lock()}>
              <LogOut />
              Sign out
            </Button>
          </div>
        )}
        {!submitting &&
          unanswered
            .filter((item) => item.provider === listing?.provider)
            .map((item) => (
              <div key={item.key} className="banner fail retry" role="alert">
                <span>
                  No confirmation for {item.data.kind || 'start'}
                  {item.path ? ' on run ' + short(item.path.split('/')[1]) : ''}. Check activity.
                  Retrying uses the same key. Dismissal won’t cancel the operation.
                </span>
                <Button className="outline" onClick={() => dispatch(item)}>
                  Retry
                </Button>
                <Button
                  className="outline"
                  onClick={() => remember(unanswered.filter((a) => a.key !== item.key))}
                >
                  Dismiss retry
                </Button>
              </div>
            ))}
        {failure && !run ? (
          <ErrorState
            page
            className="box"
            title="Runs unavailable"
            description={failure}
            action={<Button disabled={submitting} onClick={load}>Reconnect</Button>}
          />
        ) : failure && (
          <div className="banner fail" role="alert">
            {failure}
            <Button className="outline" disabled={submitting} onClick={load}>
              Reconnect
            </Button>
          </div>
        )}
        {run ? (
          <>
            <div className="hero">
              <div>
                <div className="title">
                  <h1>{fee ? 'Calculate parking fees' : 'Fix the duration parser'}</h1>
                  <Badge
                    variant={run.selected ? 'positive' : busy ? 'info' : statusTone(stateLabel)}
                    className={
                      'status ' +
                      (run.selected ? 'selected' : busy ? 'working' : stateLabel.toLowerCase())
                    }
                  >
                    {run.selected ? <Check /> : busy ? <Spinner /> : <i />}
                    {run.selected ? 'Selected' : busy ? 'Working' : stateLabel}
                  </Badge>
                </div>
                <p>
                  {fee ? (
                    <>
                      <code>fee.py</code> · First 15 minutes free, then 125¢ per started 30 minutes,
                      up to 1,000¢.
                    </>
                  ) : (
                    <>
                      Handle milliseconds and compound units in <code>duration.py</code>
                    </>
                  )}
                </p>
              </div>
              <div className="toolbar">
                {listing?.role ? (
                  <Button className="outline" onClick={() => download(false)}>
                    <ArrowDownToLine />
                    Export JSON
                  </Button>
                ) : (
                  <Button asChild>
                    <a
                      href={'/api/runs/' + run.id}
                      download={'relay-' + short(run.id) + '.json'}
                      className="outline button"
                    >
                      <ArrowDownToLine />
                      Export JSON
                    </a>
                  </Button>
                )}
                {controls && <Result {...controls} />}
              </div>
            </div>
            {activeOp && (
              <div className="banner" role="status">
                <Spinner />
                {activeOp.kind} · {activeOp.error || activeOp.status}
              </div>
            )}
            {run.selected && (
              <div className="banner success">
                <Check />
                Selected {run.branches.find((a) => a.id === run.selected?.branch_id)?.name} · Gen{' '}
                {run.selected.generation} · SHA-256 {run.selected.sha256.slice(0, 12)}
              </div>
            )}
            {controls ? (
              <div className="grid">
                <div className="left">
                  <Graph
                    {...controls}
                    history={() => open('history')}
                    inspect={(op) => open('operation', op)}
                  />
                  <ProofLab
                    key={run.id + controls.active.id + controls.active.generation}
                    {...controls}
                  />
                  <RestoreEvidence
                    run={run}
                    branchId={controls.active.id}
                    inspect={(op) => open('operation', op)}
                  />
                  <Inspector {...controls} />
                </div>
                <Sidebar {...controls} />
              </div>
            ) : (
              !busy && <div className="banner fail">{run.operations[0]?.error}</div>
            )}
            <footer>
              <span>
                Virtax Relay · Synthetic workload ·{' '}
                {run.ci ? 'Private HTTP receiver' : 'Mock effects'}
              </span>
              <span>
                <Clock3 />
                Started {time(run.created_at)}
              </span>
            </footer>
          </>
        ) : listing?.role && !failure ? (
          <EmptyState
            page
            className="box"
            title="No runs yet"
            description="Refresh after a run starts in this workspace."
            action={<Button disabled={submitting} onClick={load}>Refresh runs</Button>}
          />
        ) : listing && !failure ? (
          <EmptyState
            page
            className="box"
            title="Fix the duration parser"
            description="Start the synthetic coding task to create a branch."
            action={
              <Button variant="default" disabled={submitting} onClick={() => open('start')}>
                New run
              </Button>
            }
          />
        ) : (
          !failure && <Loading>Loading runs…</Loading>
        )}
      </main>
      {dialog && listing && (
        <Dialogs
          key={dialog.kind}
          {...dialog}
          op={dialog.op && run?.operations.find((o) => o.id === dialog.op?.id)}
          listing={listing}
          run={run!}
          active={b!}
          open={open}
          send={send}
          choose={choose}
          close={close}
        />
      )}
    </>
  )
}
const GuestLanding = lazy(() => import('../showcase/Landing'))
const Hub = lazy(() => import('./Hub'))
createRoot(document.getElementById('root')!).render(
  <TooltipProvider>
    <Toaster />
    {document.documentElement.dataset.showcase === 'true' && location.pathname === '/' ? (
      <Suspense fallback={<Loading>Opening Relay</Loading>}><GuestLanding /></Suspense>
    ) : document.documentElement.dataset.hub === 'true' ? (
      <Suspense fallback={<Loading>Opening Relay</Loading>}><Hub /></Suspense>
    ) : document.documentElement.dataset.liveLine === 'true' ? (
      <LiveFactory />
    ) : document.documentElement.dataset.fleet === 'true' ? (
      <Fleet
        cloud={document.documentElement.dataset.cloud === 'true'}
        native={document.documentElement.dataset.nativePool === 'true'}
      />
    ) : (
      <App />
    )}
  </TooltipProvider>,
)
