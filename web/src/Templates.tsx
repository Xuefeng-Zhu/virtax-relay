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
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Boxes,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock3,
  Download,
  FileCheck2,
  History,
  Layers,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react'
import { Modal } from './jobs'
import { accessHeaders, Rejected, Unauthorized } from './model'
import { PoolSelect } from './Cloud'
import { matchesProfile, operates, readyPool, type Pool, type Workspace } from './workspace'
import './templates.css'

const rules = {
  max_shortage: { label: 'Total shortage', unit: 'units', max: 80000, initial: 2 },
  max_surplus: { label: 'Total surplus', unit: 'units', max: 80000, initial: 0 },
  max_mismatches: { label: 'Mismatched items', unit: 'items', max: 8, initial: 1 },
}
const skus = ['PAPER', 'PENS', 'FOLDERS', 'LABELS', 'TAPE', 'BOXES', 'CLIPS', 'NOTES'] as const
type Kind = keyof typeof rules
const kinds = Object.keys(rules) as Kind[]
type Check = { kind: Kind; limit: number }
type Pin = { name: string; version: number; digest: string }
type Version = Pin & { status: 'draft' | 'active' | 'retired'; checks: Check[] }
type Item = { sku: (typeof skus)[number]; ordered: number; received: number }
type Run = Pin & {
  tenant: string
  role: string
  id: string
  status: 'queued' | 'paused' | 'running' | 'completed' | 'cancelled' | 'expired' | 'blocked'
  generation: number
  pool_id: string
  pool_generation: number
  node_id: string | null
  input_hash: string
  artifact_hash: string | null
  rows: Item[]
  checks: Check[]
  checkpoint: { completed: number; digest: string } | null
  completed: number
  deadline_at: string
  created_at: string
  report: {
    passed: boolean
    checks: (Check & { actual: number; passed: boolean })[]
    rows: (Item & { shortage: number; surplus: number })[]
  } | null
  events: { kind: string; detail: string; generation: number; at: string }[]
}
export type TemplateRun = Omit<Run, 'events'>
type Library = { tenant: string; role: string; versions: Version[]; runs: TemplateRun[] }
type Page = { ws: Workspace; offline: boolean; runId?: string; token: string; lock: () => void }
type Action = 'resume' | 'restore' | 'cancel'
type Dialog =
  | { type: 'draft'; source?: Version }
  | { type: 'review' | 'launch'; version: Version }
  | { type: 'restore' | 'cancel'; generation: number; grant: number; status: Run['status'] }
type Controls = { disabled: boolean; post: (path: string, body: object) => void }
const runPattern = /^tr_[0-9a-f]{32}$/
const pin = ({ name, version, digest }: Pin) => ({ name, version, digest })
const date = (iso: string) =>
  new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
const canRun = (ws: Workspace) => operates(ws.role) && (ws.role === 'owner' || ws.operator_enabled)
const inRange = (n: number, max: number, min = 0) => Number.isInteger(n) && n >= min && n <= max

function Scope() {
  return (
    <p className="tmScope">
      Local simulation · 1 slot · 1 checkpoint · 15 min
      <br />
      Synthetic data only. No network or publishing.
    </p>
  )
}

function Limits({ checks }: { checks: Check[] }) {
  return (
    <div className="tmLimits">
      {checks.map(({ kind, limit }) => (
        <span key={kind}>
          {rules[kind].label} ≤ <b>{limit}</b>
        </span>
      ))}
    </div>
  )
}

function Digest({ label, value }: { label: string; value: string }) {
  return (
    <div className="tmHash">
      <small>{label} · SHA-256</small>
      <code>{value}</code>
    </div>
  )
}

function Editor({
  source,
  versions,
  disabled,
  post,
}: { source?: Version; versions: Version[] } & Controls) {
  const [name, setName] = useState(source?.name ?? (versions.length ? '' : 'stock-check'))
  const duplicate = !source && versions.some((v) => v.name === name)
  const [values, setValues] = useState(() =>
    kinds.map((kind) => {
      const check = source?.checks.find((c) => c.kind === kind)
      return {
        kind,
        enabled: !source || !!check,
        value: String(check?.limit ?? rules[kind].initial),
      }
    }),
  )
  const checks = values
    .filter((v) => v.enabled)
    .map(({ kind, value }) => ({ kind, limit: value === '' ? NaN : Number(value) }))
  const valid =
    !duplicate &&
    /^[a-z][a-z0-9-]{2,31}$/.test(name) &&
    checks.length > 0 &&
    checks.every((c) => inRange(c.limit, rules[c.kind].max))
  return (
    <form
      className="tmForm"
      onSubmit={(e) => {
        e.preventDefault()
        if (valid && !disabled)
          post('/draft', {
            name,
            checks,
            replace_draft: source?.status === 'draft' ? source.digest : undefined,
          })
      }}
    >
      <label>
        Template name
        <Input
          aria-label="Template name"
          placeholder="stock-check"
          required
          maxLength={32}
          value={name}
          readOnly={!!source}
          onChange={(e) => setName(e.target.value)}
          autoComplete="off"
          spellCheck={false}
        />
        <small>
          {source
            ? 'Saves a new version after v' +
              source.version +
              '. Earlier runs keep their pinned rules.'
            : 'Use 3–32 lowercase letters, digits or hyphens. Start with a letter.'}
        </small>
      </label>
      {duplicate && (
        <p role="alert">
          This template already exists. Use New version or review the pending draft.
        </p>
      )}
      <fieldset>
        <legend>Inventory checks</legend>
        <p>Choose at least one limit. Count shortages and surplus separately across all items.</p>
        {values.map((v, i) => {
          const rule = rules[v.kind]
          const update = (patch: Partial<typeof v>) =>
            setValues((rows) => rows.map((row, j) => (j === i ? { ...row, ...patch } : row)))
          return (
            <div key={v.kind} className="tmRule">
              <label>
                <Input
                  type="checkbox"
                  checked={v.enabled}
                  onChange={(e) => update({ enabled: e.target.checked })}
                />
                {rule.label}
              </label>
              <span>≤</span>
              <Input
                type="number"
                inputMode="numeric"
                min={0}
                max={rule.max}
                required
                disabled={!v.enabled}
                aria-label={rule.label + ' limit'}
                value={v.value}
                onChange={(e) => update({ value: e.target.value })}
              />
              <small>{rule.unit}</small>
            </div>
          )
        })}
        {checks.length === 0 && <small role="alert">Select one or more checks to continue.</small>}
      </fieldset>
      <Scope />
      <Button type="submit" variant="default" className="dark" disabled={disabled || !valid}>
        Save draft <ArrowRight />
      </Button>
    </form>
  )
}

function Review({ version, disabled, post }: { version: Version } & Controls) {
  return (
    <div className="tmStack">
      <h2>
        {version.name} · v{version.version}
      </h2>
      <p>
        Check the limits before activation. Only this version will accept new runs. Existing runs
        keep their rules and inputs.
      </p>
      <Limits checks={version.checks} />
      <Digest label="Template" value={version.digest} />
      <Scope />
      <Button
        variant="default"
        className="dark"
        disabled={disabled}
        onClick={() => post('/activate', pin(version))}
      >
        <ClipboardCheck /> Activate version
      </Button>
    </div>
  )
}

type Row = { sku: Item['sku']; ordered: string; received: string }
function Launch({ version, ws, disabled, post }: { version: Version; ws: Workspace } & Controls) {
  const [items, setItems] = useState<Row[]>([
    { sku: 'PAPER', ordered: '20', received: '18' },
    { sku: 'PENS', ordered: '12', received: '12' },
  ])
  const [target, setTarget] = useState<Pool | undefined>(() => {
    const ready = ws.pools.filter(readyPool)
    return ready.length === 1 ? ready[0] : undefined
  })
  const pool = ws.pools.find(
    (p) => readyPool(p) && p.id === target?.id && p.generation === target.generation,
  )
  const next = skus.find((s) => !items.some((row) => row.sku === s))
  const rows = items.map(({ sku, ordered, received }) => ({
    sku,
    ordered: Number(ordered),
    received: received === '' ? NaN : Number(received),
  }))
  const valid =
    rows.every((r) => inRange(r.ordered, 10000, 1) && inRange(r.received, 10000)) &&
    new Set(rows.map((r) => r.sku)).size === rows.length
  function edit(i: number, patch: Partial<Row>) {
    setItems((prev) => prev.map((row, j) => (j === i ? { ...row, ...patch } : row)))
  }
  return (
    <form
      className="tmForm"
      onSubmit={(e) => {
        e.preventDefault()
        if (pool && valid && !disabled)
          post('/runs', {
            ...pin(version),
            pool_id: pool.id,
            pool_generation: pool.generation,
            rows,
          })
      }}
    >
      <div>
        <h2>
          {version.name} · v{version.version}
        </h2>
        <Limits checks={version.checks} />
      </div>
      <fieldset>
        <legend>Inventory · {items.length} of 8 items</legend>
        <div className="tmInputs">
          <small>Item</small>
          <small>Ordered</small>
          <small>Received</small>
          <span />
          {items.map((row, i) => (
            <div className="tmRow" key={i}>
              <NativeSelect
                aria-label={'Item ' + (i + 1)}
                value={row.sku}
                onChange={(e) => edit(i, { sku: e.target.value as Item['sku'] })}
              >
                {skus.map((s) => (
                  <NativeSelectOption
                    key={s}
                    value={s}
                    disabled={items.some((r) => r !== row && r.sku === s)}
                  >
                    {s}
                  </NativeSelectOption>
                ))}
              </NativeSelect>
              {(['ordered', 'received'] as const).map((field) => (
                <Input
                  key={field}
                  type="number"
                  inputMode="numeric"
                  aria-label={(field === 'ordered' ? 'Ordered ' : 'Received ') + (i + 1)}
                  required
                  min={field === 'ordered' ? 1 : 0}
                  max={10000}
                  value={row[field]}
                  onChange={(e) => edit(i, { [field]: e.target.value })}
                />
              ))}
              <Button
                variant="ghost"
                size="icon-sm"
                type="button"
                aria-label={'Remove ' + row.sku}
                className="icon"
                disabled={items.length <= 2}
                onClick={() => setItems(items.filter((_, j) => j !== i))}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
        </div>
        {next && (
          <Button
            variant="link"
            className="tmText"
            type="button"
            onClick={() => setItems([...items, { sku: next, ordered: '1', received: '1' }])}
          >
            <Plus /> Add item
          </Button>
        )}
        {!valid && (
          <p role="alert">
            Use distinct items and whole units up to 10,000. Order at least one of each. Received
            may be zero.
          </p>
        )}
      </fieldset>
      <PoolSelect
        pools={ws.pools}
        value={pool?.id ?? ''}
        change={(id) => setTarget(ws.pools.find((p) => p.id === id))}
      />
      {target && !pool && <p role="alert">Pool access changed. Select a ready pool again.</p>}
      <div>
        <Scope />
        <p>Runs pause halfway. Resume for the report.</p>
      </div>
      <Button
        type="submit"
        variant="default"
        className="dark"
        disabled={disabled || !valid || !pool}
      >
        <Play /> Start run
      </Button>
    </form>
  )
}

function Status({ value }: { value: string }) {
  const color = value === 'active' ? 'completed' : value === 'draft' ? 'review' : value
  return (
    <Badge variant={statusTone(color)} className={'flStatus ' + color}>
      <i />
      {value}
    </Badge>
  )
}

function Catalog({
  ws,
  data,
  disabled,
  show,
}: {
  ws: Workspace
  data: Library
  disabled: boolean
  show: (d: Dialog) => void
}) {
  const owner = ws.role === 'owner'
  const launch = canRun(ws)
  const ready = ws.pools.some(readyPool)
  const previous = data.versions.filter((v) => v.status === 'retired')
  const current = data.versions.filter((v) => v.status !== 'retired')
  function entry(v: Version) {
    const draft = current.some((other) => other.name === v.name && other.status === 'draft')
    return (
      <div className="tmEntry" key={v.name + ':' + v.version}>
        <div>
          <div className="tmLine">
            <b>{v.name}</b>
            <code>v{v.version}</code>
            <Status value={v.status} />
          </div>
          <Limits checks={v.checks} />
          <details>
            <summary>Template SHA-256</summary>
            <code>{v.digest}</code>
          </details>
        </div>
        <div className="tmLine">
          {owner && v.status === 'draft' && (
            <Button
              variant="default"
              className="dark"
              disabled={disabled}
              onClick={() => show({ type: 'review', version: v })}
            >
              <ClipboardCheck /> Review draft
            </Button>
          )}
          {owner && (v.status === 'draft' || (v.status === 'active' && !draft)) && (
            <Button
              className="outline"
              disabled={disabled}
              onClick={() => show({ type: 'draft', source: v })}
            >
              {v.status === 'draft' ? 'Revise draft' : 'New version'}
            </Button>
          )}
          {launch && v.status === 'active' && (
            <Button
              variant="default"
              className="dark"
              disabled={disabled || !ready}
              onClick={() => show({ type: 'launch', version: v })}
            >
              <Play /> Run template
            </Button>
          )}
        </div>
      </div>
    )
  }
  return (
    <>
      <div className="tmBetween ovTitle">
        <div>
          <h1>Templates</h1>
          <p>Review a rule once. Each inventory run keeps the exact version and input you chose.</p>
        </div>
        {owner && (
          <Button
            variant="default"
            className="dark"
            disabled={disabled}
            onClick={() => show({ type: 'draft' })}
          >
            <Plus /> New template
          </Button>
        )}
      </div>
      <div className="tmLayout">
        <section className="box">
          <div className="panelHead">
            <h2>
              <Boxes /> Inventory validation
            </h2>
          </div>
          {current.length === 0 && (
            <EmptyState
              compact
              title="No templates yet"
              description={
                owner
                  ? 'Set limits for shortages, surplus or mismatched items. Review the saved draft before activating it.'
                  : 'Ask a workspace owner to create and activate a template.'
              }
            />
          )}
          {current.map(entry)}
          {previous.length > 0 && (
            <details className="tmPrevious">
              <summary>Previous versions ({previous.length})</summary>
              {previous.map(entry)}
            </details>
          )}
        </section>
        <aside className="box flPanel">
          <h2>
            <Layers /> Run limits
          </h2>
          <Scope />
          <p>
            Enter 2–8 items per run. Relay keeps the reviewed rules and quantities fixed, even after
            a new version goes live.
          </p>
          {!launch ? (
            <p>Read only. An owner or authorized operator can start and resume runs.</p>
          ) : !ready ? (
            <a className="tmText" href="#/compute">
              {owner ? 'Link a pool to run' : 'Ask the owner to link a pool'} <ArrowRight />
            </a>
          ) : null}
        </aside>
      </div>
      <section className="box">
        <div className="panelHead">
          <h2>
            <History /> Recent runs
          </h2>
          <small>Latest 50</small>
        </div>
        {data.runs.length === 0 && (
          <EmptyState
            compact
            title="Runs appear here after launch."
            description="Open a paused run to continue from its local checkpoint."
          />
        )}
        {data.runs.map((r) => (
          <a key={r.id} className="tmRun" href={'#/templates/' + r.id}>
            <b>
              {r.name} · v{r.version}
            </b>
            <code>{r.id.slice(0, 11)}</code>
            <time dateTime={r.created_at}>{date(r.created_at)}</time>
            <Status value={r.status} />
            <small>
              {r.report
                ? r.report.passed
                  ? 'Checks passed'
                  : 'Checks failed'
                : r.completed + ' / ' + r.rows.length + ' items'}
            </small>
            <ChevronRight />
          </a>
        ))}
      </section>
    </>
  )
}

function Inventory({ run }: { run: Run }) {
  const report = run.report
  return (
    <section className="box">
      <div className="panelHead">
        <h2>
          <Boxes /> {report ? 'Inventory report' : 'Inventory input'}
        </h2>
        <small>
          {run.completed} / {run.rows.length} processed
        </small>
      </div>
      <Table aria-label="Inventory">
        <TableHeader>
          <TableRow>
            <TableHead>Item</TableHead>
            <TableHead>Ordered</TableHead>
            <TableHead>Received</TableHead>
            {report && (
              <>
                <TableHead>Short</TableHead>
                <TableHead>Over</TableHead>
              </>
            )}
          </TableRow>
        </TableHeader>
        <TableBody>
          {run.rows.map((row) => {
            const result = report?.rows.find((x) => x.sku === row.sku)
            return (
              <TableRow key={row.sku}>
                <TableCell>{row.sku}</TableCell>
                <TableCell>{row.ordered}</TableCell>
                <TableCell>{row.received}</TableCell>
                {report && (
                  <>
                    <TableCell>{result?.shortage}</TableCell>
                    <TableCell>{result?.surplus}</TableCell>
                  </>
                )}
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
      <div className="tmChecks">
        <h2>
          <ClipboardCheck /> Pinned checks · v{run.version}
        </h2>
        {run.checks.map(({ kind, limit }) => {
          const result = report?.checks.find((c) => c.kind === kind)
          return (
            <div key={kind} className="tmBetween">
              <span>
                {rules[kind].label} ≤ {limit}
              </span>
              {result ? (
                <b className={result.passed ? 'tmPass' : 'tmFail'}>
                  {result.actual} · {result.passed ? 'Passed' : 'Failed'}
                </b>
              ) : (
                <small>Pending</small>
              )}
            </div>
          )
        })}
      </div>
    </section>
  )
}

function Detail({
  ws,
  run,
  disabled,
  show,
  act,
  download,
}: {
  ws: Workspace
  run: Run
  disabled: boolean
  show: (d: Dialog) => void
  act: (a: Action) => void
  download: () => void
}) {
  const pool = ws.pools.find((p) => p.id === run.pool_id)
  const ready = !!pool && readyPool(pool)
  const stale = pool?.generation !== run.pool_generation
  const expired = Date.parse(run.deadline_at) <= Date.now()
  const restore =
    run.generation < 16 &&
    !!run.checkpoint &&
    ['paused', 'completed', 'blocked'].includes(run.status) &&
    !expired
  const cancel = ['queued', 'paused', 'blocked', 'running'].includes(run.status)
  const resume = run.status === 'paused' && !expired && !stale
  const confirm = (type: 'restore' | 'cancel') =>
    show({
      type,
      generation: run.generation,
      status: run.status,
      grant: pool?.generation ?? run.pool_generation,
    })
  const summary = {
    paused: 'Resume to finish the report using the original inputs and rules.',
    running: 'Finishing the report from the local checkpoint.',
    queued: 'Waiting for a local slot. Relay pauses after the first half of the rows.',
    blocked: run.checkpoint
      ? 'Check access and pool health before restoring a saved checkpoint.'
      : 'No checkpoint was saved. Check pool health and cancel this run before starting another.',
    cancelled: 'This run was cancelled.',
    expired: 'The 15-minute run window has ended.',
    completed: run.report?.passed
      ? 'All inventory checks passed.'
      : 'One or more inventory limits were exceeded.',
  }
  return (
    <>
      <div className="ovBack">
        <Trail
          items={[
            {
              href: '#/templates',
              label: (
                <>
                  <ArrowLeft /> Back to templates
                </>
              ),
            },
            { label: <code>{run.id.slice(0, 11)}</code> },
          ]}
        />
        <a href="#/runs" className="wkAll">
          All runs <ArrowRight />
        </a>
      </div>
      <div className="tmBetween ovTitle">
        <div>
          <div className="tmLine">
            <h1>{run.name}</h1>
            <b>v{run.version}</b>
            <Status value={run.status} />
          </div>
          <p>
            Local simulation · Database checkpoint · Generation {run.generation} · Deadline{' '}
            {date(run.deadline_at)}
          </p>
        </div>
        <div className="tmLine">
          {canRun(ws) && (
            <>
              {cancel && (
                <Button
                  variant="destructive"
                  className="outline"
                  disabled={disabled}
                  onClick={() => confirm('cancel')}
                >
                  Cancel run
                </Button>
              )}
              {restore && (
                <Button
                  className="outline"
                  disabled={disabled || !ready}
                  onClick={() => confirm('restore')}
                >
                  <RotateCcw /> Restore checkpoint
                </Button>
              )}
              {resume && (
                <Button
                  variant="default"
                  className="dark"
                  disabled={disabled || !ready}
                  onClick={() => act('resume')}
                >
                  <Play /> Resume
                </Button>
              )}
            </>
          )}
          {run.artifact_hash && run.status === 'completed' && (
            <Button variant="default" className="dark" disabled={disabled} onClick={download}>
              <Download /> Download report
            </Button>
          )}
        </div>
      </div>
      <section className="tmProgress">
        <div className="tmBetween">
          <h2>
            {run.report ? <FileCheck2 /> : <Clock3 />}
            {run.report
              ? 'Report ready'
              : run.checkpoint
                ? 'Local checkpoint saved'
                : 'Local execution'}
          </h2>
          <b>
            {run.completed} / {run.rows.length} items
          </b>
        </div>
        <progress max={run.rows.length} value={run.completed} aria-label="Items processed" />
        <p role="status">
          {run.status === 'paused' && stale
            ? 'Pool access changed. Restore under the current grant before resuming.'
            : summary[run.status]}
        </p>
        {!ready && cancel && (
          <a href="#/compute">
            Pool {pool?.status ?? 'unavailable'} · Check compute <ArrowRight />
          </a>
        )}
        {run.generation >= 16 && <p>Generation limit reached. This run has no restores left.</p>}
        {!canRun(ws) && <p>Read only. Ask an authorized operator or owner to continue.</p>}
      </section>
      <div className="tmLayout">
        <div className="flColumn">
          <Inventory run={run} />
          <section className="box flPanel">
            <h2>
              <History /> Run history
            </h2>
            <ol className="tmEvents">
              {run.events.map((event, i) => (
                <li key={i}>
                  <div className="tmBetween">
                    <b>
                      {event.kind} · Gen {event.generation}
                    </b>
                    <time dateTime={event.at}>{date(event.at)}</time>
                  </div>
                  <p>{event.detail}</p>
                </li>
              ))}
            </ol>
          </section>
        </div>
        <aside className="box flPanel">
          <h2>
            <Layers /> Placement
          </h2>
          <p>
            {pool?.name ?? run.pool_id} · Grant {run.pool_generation}
            <br />
            {run.node_id ?? 'No assigned node'}
          </p>
          <Scope />
          <h2>
            <CheckCircle2 /> Run record
          </h2>
          <div className="tmHash">
            <small>Run ID</small>
            <code>{run.id}</code>
          </div>
          <Digest label={'Pinned template v' + run.version} value={run.digest} />
          <Digest label="Normalized input" value={run.input_hash} />
          {run.checkpoint && (
            <Digest
              label={'Checkpoint · ' + run.checkpoint.completed + ' of ' + run.rows.length}
              value={run.checkpoint.digest}
            />
          )}
          {run.artifact_hash && <Digest label="JSON report" value={run.artifact_hash} />}
        </aside>
      </div>
    </>
  )
}

async function request(
  ws: Workspace,
  token: string,
  path: string,
  signal: AbortSignal,
  body?: object,
) {
  const headers = accessHeaders(token, ws.profile)
  if (body) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] =
      'relay.ui1:' + ws.tenant + ':' + ws.role + ':' + crypto.randomUUID()
  }
  const response = await fetch('/api/templates' + path, {
    method: body ? 'POST' : 'GET',
    body: body && JSON.stringify(body),
    headers,
    mode: 'same-origin',
    credentials: 'omit',
    redirect: 'error',
    referrerPolicy: 'no-referrer',
    cache: 'no-store',
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  })
  if (response.status === 401) throw new Unauthorized()
  if (response.status >= 400 && response.status < 500 && response.status !== 408) {
    const data = await response.json().catch(() => null)
    throw new Rejected(
      typeof data?.detail === 'string' && !(token && data.detail.includes(token))
        ? data.detail
        : 'Request rejected (' + response.status + '). Refresh and check your access.',
    )
  }
  if (!response.ok) throw new Error()
  return response
}

// Both the template catalog and the Runs list use the same scoped, read-only response.
export async function readLibrary(
  ws: Workspace,
  token: string,
  signal: AbortSignal,
): Promise<Library> {
  if (!matchesProfile(ws.profile, ws))
    throw new Rejected('Templates require a local sample workspace.')
  const response = await request(ws, token, '', signal)
  const result: Library = await response.json()
  if (result.tenant !== ws.tenant || result.role !== ws.role)
    throw new Rejected('Workspace changed. Reopen Templates.')
  if (
    !Array.isArray(result.runs) ||
    result.runs.some((r) => r.tenant !== ws.tenant || r.role !== ws.role || !runPattern.test(r.id))
  )
    throw new Rejected('Run history does not match this workspace.')
  return result
}

async function saveReport(response: Response, expected: string, signal: AbortSignal) {
  const bytes = await response.arrayBuffer()
  if (bytes.byteLength > 4096) throw new Rejected('Report exceeds 4 KiB. Download blocked.')
  const sha = await crypto.subtle.digest('SHA-256', bytes)
  const hash = Array.from(new Uint8Array(sha), (b) => b.toString(16).padStart(2, '0')).join('')
  if (hash !== expected) throw new Rejected('Report SHA-256 mismatch. Download blocked.')
  if (signal.aborted) return
  const href = URL.createObjectURL(new Blob([bytes], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = href
  link.download = 'inventory-report.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(href), 1000)
}

function WorkspaceTemplates({ ws, offline, runId, token, lock }: Page) {
  const [library, setLibrary] = useState<Library>()
  const [run, setRun] = useState<Run>()
  const [dialog, show] = useState<Dialog>()
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [uncertain, setUncertain] = useState<'checking' | 'observed' | null>(null)
  const [refresh, reload] = useState(0)
  const operation = useRef<AbortController | null>(null)
  const path = runId ? '/runs/' + runId : ''
  const disabled = offline || pending || !!loadError || !!uncertain
  async function read(signal: AbortSignal) {
    if (!runId) {
      const library = await readLibrary(ws, token, signal)
      if (!signal.aborted) {
        setLibrary(library)
        setLoadError('')
      }
      return
    }
    const result: Run = await (await request(ws, token, path, signal)).json()
    if (signal.aborted) return
    if (result.tenant !== ws.tenant || result.role !== ws.role)
      throw new Rejected('Workspace changed. Reopen Templates.')
    if (result.id !== runId) throw new Rejected('Run identity changed. Reopen it from Templates.')
    setRun(result)
    setLoadError('')
    return result.status
  }
  useEffect(() => () => operation.current?.abort(), [])
  useEffect(() => {
    if (pending || offline) return
    const controller = new AbortController()
    let timer: number
    async function observe() {
      let delay = 3500
      try {
        const status = await read(controller.signal)
        if (controller.signal.aborted || operation.current) return
        setUncertain((prev) => (prev === 'checking' ? 'observed' : prev))
        if (status === 'queued' || status === 'running') delay = 800
      } catch (e) {
        if (controller.signal.aborted || operation.current) return
        if (e instanceof Unauthorized) return lock()
        if (e instanceof Rejected) {
          setRun(undefined)
          setLibrary(undefined)
          show(undefined)
          setLoadError(e.message)
          return
        }
        setLoadError(
          'Unable to refresh templates. Controls are disabled until the next successful read.',
        )
      }
      timer = window.setTimeout(observe, delay)
    }
    observe()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
    // Workspace polling also refreshes node metrics. Only identity changes reset this page.
  }, [ws.profile, path, refresh, pending, offline, token])

  async function send(url: string, body?: object) {
    if (disabled || operation.current) return
    const controller = new AbortController()
    operation.current = controller
    setPending(true)
    setError('')
    try {
      const response = await request(ws, token, url, controller.signal, body)
      if (!body) {
        if (run?.artifact_hash) await saveReport(response, run.artifact_hash, controller.signal)
        return
      }
      const result = await response.json()
      if (controller.signal.aborted) return
      if (url === '/runs') {
        if (typeof result.id !== 'string' || !runPattern.test(result.id)) throw new Error()
        location.hash = '/templates/' + result.id
      } else {
        await read(controller.signal)
      }
      show(undefined)
    } catch (e) {
      if (controller.signal.aborted) return
      if (e instanceof Unauthorized) return lock()
      if (e instanceof Rejected) setError(e.message)
      else if (body) {
        show(undefined)
        setUncertain('checking')
        reload((i) => i + 1)
      } else setError('Could not verify the report. No download started.')
    } finally {
      if (!controller.signal.aborted) {
        operation.current = null
        setPending(false)
      }
    }
  }
  function open(d?: Dialog) {
    setError('')
    show(d)
  }
  const pool = ws.pools.find((p) => p.id === run?.pool_id)
  const grant = pool?.generation ?? run?.pool_generation
  function act(action: Action) {
    if (run && grant)
      send(path + '/actions', { action, generation: run.generation, pool_generation: grant })
  }
  const controls = { disabled, post: send }
  function renderDialog(d: Dialog) {
    let title: string
    let content: ReactNode
    if (d.type === 'draft') {
      title =
        d.source?.status === 'draft' ? 'Revise draft' : d.source ? 'New version' : 'New template'
      content =
        d.source &&
        !library?.versions.some(
          (v) => v.digest === d.source?.digest && v.status === d.source?.status,
        ) ? (
          <p role="alert">The version changed. Reopen the current template.</p>
        ) : (
          <Editor source={d.source} versions={library?.versions ?? []} {...controls} />
        )
    } else if ('version' in d) {
      const unchanged = library?.versions.some(
        (v) => v.digest === d.version.digest && v.status === d.version.status,
      )
      title = d.type === 'review' ? 'Review draft' : 'Run template'
      content = !unchanged ? (
        <p role="alert">This version changed. Close and review the current template.</p>
      ) : d.type === 'review' ? (
        <Review version={d.version} {...controls} />
      ) : (
        <Launch version={d.version} ws={ws} {...controls} />
      )
    } else {
      const action = d.type
      const restore = action === 'restore'
      title = restore ? 'Restore checkpoint' : 'Cancel run'
      const changed =
        !run ||
        run.status !== d.status ||
        run.generation !== d.generation ||
        grant !== d.grant ||
        (restore && (!pool || !readyPool(pool)))
      content = changed ? (
        <p role="alert">Run or grant changed. Close and review the current state.</p>
      ) : (
        <div className="tmStack">
          <h2>
            {run.name} · v{run.version} · Generation {run.generation}
          </h2>
          <p>
            {restore
              ? 'Return to ' +
                run.checkpoint?.completed +
                ' of ' +
                run.rows.length +
                ' items under ' +
                pool?.name +
                ' grant ' +
                grant +
                '. A new generation will pause with the same inputs and deadline. Download any current report first.'
              : 'The run will stop. Cancelled runs cannot be resumed.'}
          </p>
          <Button
            variant="default"
            className="dark"
            disabled={disabled}
            onClick={() => act(action)}
          >
            {restore ? 'Confirm restore' : 'Confirm cancellation'}
          </Button>
        </div>
      )
    }
    return (
      <Modal title={title} close={() => open()}>
        {content}
        {alerts}
      </Modal>
    )
  }
  const blocked = !run && !library && (offline || !!loadError)
  const message = offline ? 'Workspace offline. Wait for reconnection.' : loadError || error
  const refreshButton = loadError && (
    <Button className="outline" onClick={() => reload((i) => i + 1)}>
      <RefreshCw /> Refresh
    </Button>
  )
  const alerts = (
    <>
      {message && (
        <p className="tmError" role="alert">
          {message}
        </p>
      )}
      {refreshButton}
    </>
  )
  return (
    <div className="tm flColumn" aria-busy={pending}>
      {!dialog && !blocked && alerts}
      {uncertain && (
        <div className="tmError" role="alert">
          Outcome unknown. Check the version or run history before submitting another request. Relay
          did not retry.
          <Button
            disabled={offline || !!loadError || uncertain !== 'observed'}
            className="outline"
            onClick={() => setUncertain(null)}
          >
            I checked the history
          </Button>
        </div>
      )}
      {run ? (
        <Detail
          ws={ws}
          run={run}
          disabled={disabled}
          show={open}
          act={act}
          download={() => send(path + '/artifact')}
        />
      ) : library ? (
        <Catalog ws={ws} data={library} disabled={disabled} show={open} />
      ) : blocked ? (
        <ErrorState
          page
          title={runId ? 'Could not load this run' : 'Could not load templates'}
          description={message}
          action={
            <>
              {refreshButton}
              <a className="tmText" href={runId ? '#/templates' : '#/compute'}>
                <ArrowLeft /> {runId ? 'Back to templates' : 'Check compute'}
              </a>
            </>
          }
        />
      ) : (
        <Loading>{runId ? 'Loading template run…' : 'Loading templates…'}</Loading>
      )}
      {dialog && renderDialog(dialog)}
    </div>
  )
}

export default function Templates(props: Page) {
  const { ws, runId } = props
  if (!matchesProfile(ws.profile, ws) || (runId !== undefined && !runPattern.test(runId)))
    return <ErrorState page title="Open Templates from a local sample workspace." />
  return <WorkspaceTemplates key={ws.profile + ':' + (runId ?? '')} {...props} />
}
