import { Hint } from './components/ui/tooltip'
import { Badge } from './components/ui/badge'
import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  TableBody,
} from './components/ui/table'
import { Button } from './components/ui/button'
import { SectionTabs } from './SectionTabs'
import { useState } from 'react'
import {
  CircleCheck,
  CircleDot,
  CirclePlay,
  Clock3,
  Diamond,
  GitBranch,
  GitFork,
  History,
  RotateCcw,
  Server,
  ServerCrash,
  ShieldCheck,
  Trash2,
} from 'lucide-react'
import { Modal } from './jobs'
import { time } from './model'
import './pairRun.css'

type Sample = {
  progress: number
  strategy: string
  marker: string
  sha256: string
  passed: number
  total: number
}
type Guest = Sample & { machine_id: string }
type Point = Sample & { id: string; ready: boolean }
type Observation = { kind: string; detail: string; ms: number; at: string }

export type PairState = {
  stage: string
  run_id: string | null
  worker: string | null
  generation: number
  points: Point[]
  source: Guest | null
  restored: Guest | null
  final: Guest | null
  chosen: string | null
  events: Observation[]
  safe_to_drain: boolean
  error: string | null
  version: string
  checks: { label: string; ok: boolean; detail: string }[]
  pool_bytes: number
  nodes: { id: string; cpu: number; memory_mib: number; health: string }[]
  inventory?: { machines: number; points: number; writable: number; frozen: number }
}

const labels: Record<string, string> = {
  inventory: 'Checking workers',
  linked: 'Workers linked',
  queued: 'Waiting for dispatch',
  running: 'Testing on worker-1',
  capturing: 'Requesting a Point',
  armed: 'Watching for source loss',
  dead: 'Source loss detected',
  fenced: 'Old generation fenced',
  restoring: 'Restoring on worker-0',
  verified: 'Verifying the replay',
  complete: 'Replay complete',
  rejoined: 'Source rejoined',
  releasing: 'Releasing resources',
  released: 'Resources released',
  blocked: 'Review required',
}

function matches(a: Sample, b: Sample) {
  return (
    !!a.marker &&
    !!a.sha256 &&
    a.marker === b.marker &&
    a.sha256 === b.sha256 &&
    a.strategy === b.strategy &&
    a.progress === b.progress &&
    a.passed === b.passed &&
    a.total === b.total
  )
}

// A restore must match the chosen shared Point. The replay must separately
// match the last source observation on the replacement VM.
export function pairEvidence(state: PairState) {
  const { points, chosen, restored, final, source, events } = state
  const point = points.at(-1)
  const dead = events.find((e) => e.kind === 'dead')
  const verified = events.find((e) => e.kind === 'verified')
  const complete = events.find((e) => e.kind === 'complete')
  const recovery = !!(
    point?.ready &&
    point.id === chosen &&
    restored &&
    source &&
    state.generation === 2 &&
    source.machine_id &&
    restored.machine_id &&
    source.machine_id !== restored.machine_id &&
    source.progress > point.progress &&
    matches(point, restored) &&
    dead &&
    verified &&
    verified.ms >= dead.ms
  )
  const replay = !!(
    recovery &&
    final &&
    source &&
    restored &&
    verified &&
    complete &&
    complete.ms >= verified.ms &&
    restored.machine_id === final.machine_id &&
    final.total > 0 &&
    final.passed === final.total &&
    matches(source, final)
  )
  const gap = point?.ready && source ? source.progress - point.progress : null
  return { recovery, replay, gap, dead, verified, complete }
}

type Step = {
  title: string
  sample?: Point | Guest
  event?: Observation
  icon: typeof Diamond
  column: number
  target?: boolean
}

function steps(state: PairState) {
  const { source, points, events, restored, final } = state
  const result: Step[] = []
  const event = (kind: string) => events.find((e) => e.kind === kind)
  if (source) result.push({ title: 'Start', event: event('running'), icon: CirclePlay, column: 0 })
  points.forEach((sample, i) =>
    result.push({ title: 'Point ' + (i + 1), sample, icon: Diamond, column: i + 1 }),
  )
  if (source && source.progress > (points.at(-1)?.progress ?? 1))
    result.push({
      title: 'Source edit',
      sample: source,
      icon: CircleDot,
      column: points.length + 1,
    })
  if (event('dead'))
    result.push({ title: 'Source loss', event: event('dead'), icon: ServerCrash, column: 4 })
  if (restored)
    result.push({
      title: 'Restore',
      sample: restored,
      event: event('verified'),
      icon: RotateCcw,
      column: 4,
      target: true,
    })
  if (final)
    result.push({
      title: 'Replay',
      sample: final,
      event: event('complete'),
      icon: CircleCheck,
      column: 5,
      target: true,
    })
  return result
}

function EventList({ events }: { events: Observation[] }) {
  return (
    <ol className="jdEvents">
      {events.map((e) => (
        <li key={e.ms}>
          <Hint label={e.at}>
            <time dateTime={e.at} aria-label={e.at}>
              {time(e.at)}
            </time>
          </Hint>
          <div>{e.detail}</div>
        </li>
      ))}
    </ol>
  )
}

function Inspector({ step, state }: { step: Step; state: PairState }) {
  const { event, sample } = step
  return (
    <div className="jdInspector">
      {event && <p className="jdPath">{event.detail}</p>}
      <dl>
        <div>
          <dt>Run</dt>
          <dd>{state.run_id}</dd>
        </div>
        <div>
          <dt>Worker</dt>
          <dd>{step.target ? 'worker-0' : 'worker-1'}</dd>
        </div>
        {event && (
          <div>
            <dt>Observed</dt>
            <dd>{event.at}</dd>
          </div>
        )}
        {step.target && state.chosen && (
          <div>
            <dt>From Point</dt>
            <dd>{state.chosen}</dd>
          </div>
        )}
        {sample && (
          <>
            {'ready' in sample ? (
              <>
                <div>
                  <dt>Point</dt>
                  <dd>{sample.id}</dd>
                </div>
                <div>
                  <dt>At capture</dt>
                  <dd>{sample.ready ? 'Shared-ready' : 'Not ready'}</dd>
                </div>
                {sample.id === state.chosen && (
                  <div>
                    <dt>Recovery</dt>
                    <dd>Selected for restore</dd>
                  </div>
                )}
              </>
            ) : (
              <div>
                <dt>Machine</dt>
                <dd>{sample.machine_id}</dd>
              </div>
            )}
            <div>
              <dt>Revision</dt>
              <dd>
                {sample.progress} · {sample.strategy}
              </dd>
            </div>
            <div>
              <dt>Tests passed</dt>
              <dd>
                {sample.passed}/{sample.total}
              </dd>
            </div>
            <div>
              <dt>Memory marker</dt>
              <dd>{sample.marker}</dd>
            </div>
            <div>
              <dt>File SHA-256</dt>
              <dd>{sample.sha256}</dd>
            </div>
          </>
        )}
      </dl>
    </div>
  )
}

function PairGraph({ state }: { state: PairState }) {
  const [inspect, select] = useState('')
  const nodes = steps(state)
  const selected = nodes.find((s) => s.title === inspect)
  const chosen = nodes.find((s) => s.sample && 'id' in s.sample && s.sample.id === state.chosen)
  const last = nodes.findLast((s) => !s.target)
  const x = (column: number) => 5 + column * 18
  return (
    <section className="graph" aria-label="Run timeline">
      <div className="graphHead">
        <h2>
          <GitFork /> Execution graph
        </h2>
        <Button variant="plain" onClick={() => select('Job events')} aria-haspopup="dialog">
          <History /> Job events
        </Button>
      </div>
      <div className="lanes">
        <div className="prTracks">
          <svg viewBox="0 0 100 120" preserveAspectRatio="none" aria-hidden="true">
            {last && <path d={`M5 30 H${x(last.column)}`} />}
            {chosen && state.restored && (
              <path d={`M${x(chosen.column)} 30 C68 30,48 90,${x(4)} 90`} strokeDasharray="5 4" />
            )}
            {state.final && <path d={`M${x(4)} 90 H${x(5)}`} />}
          </svg>
          {nodes.map(({ title, icon: Icon, column, target, sample }, index) => (
            <Hint key={title} label={title}>
              <Button
                variant="plain"
                className={'node' + (Icon === Diamond ? ' checkpoint' : '')}
                style={{ left: x(column) + '%', top: target ? '75%' : '25%' }}
                aria-label={title}

                aria-haspopup="dialog"
                onKeyDown={(e) => {
                  const next = {
                    ArrowLeft: index - 1,
                    ArrowRight: index + 1,
                    Home: 0,
                    End: nodes.length - 1,
                  }[e.key]
                  if (next == null) return
                  e.preventDefault()
                  e.currentTarget.parentElement
                    ?.querySelectorAll<HTMLButtonElement>('button')
                    [next]?.focus()
                }}

                onClick={() => select(title)}
              >
                <Icon />
                {sample && 'id' in sample && <small>P{column}</small>}
              </Button>
            </Hint>
          ))}
        </div>
        {['worker-1', 'worker-0'].map((id) => {
          const node = state.nodes.find((n) => n.id === id)
          if (!node) return null
          const sample = node.id === 'worker-1' ? state.source : (state.final ?? state.restored)
          return (
            <div className="lane" key={node.id} data-selected={node.id === state.worker}>
              <span className="laneName">
                <Server />
                {node.id}
              </span>
              <span className="prScore">
                {sample && (
                  <span className="ticks">
                    {Array.from({ length: Math.min(8, sample.total) }, (_, i) => (
                      <i key={i} data-pass={i < sample.passed} />
                    ))}
                  </span>
                )}
                {sample ? sample.passed + '/' + sample.total : '—'}
              </span>
            </div>
          )
        })}
      </div>
      <div className="legend">
        <span>
          <CirclePlay />
          Start
        </span>
        <span>
          <Diamond />
          Point
        </span>
        <span>
          <CircleDot />
          Edit
        </span>
        <span>
          <ServerCrash />
          Loss
        </span>
        <span>
          <RotateCcw />
          Restore
        </span>
        <span>
          <CircleCheck />
          Replay
        </span>
        <span className="push">Tests passed</span>
      </div>
      {(selected || inspect === 'Job events') && (
        <Modal title={inspect} close={() => select('')}>
          {selected ? (
            <Inspector step={selected} state={state} />
          ) : (
            <EventList events={state.events} />
          )}
        </Modal>
      )}
    </section>
  )
}

function Samples({ state }: { state: PairState }) {
  const [tab, show] = useState('Tests')
  const current = state.final ?? state.restored ?? state.source
  const rows: [string, Sample][] = state.points.map((p, i) => ['Point ' + (i + 1), p])
  if (state.source) rows.push(['Last source', state.source])
  if (state.restored) rows.push(['Restored', state.restored])
  if (state.final) rows.push(['After replay', state.final])
  return (
    <section className="box flEvidence" aria-label="Recovery evidence">
      <div className="flRow flInspect">
        <h2>
          <GitBranch />
          main
        </h2>
        <Badge className="chip">Gen {state.generation}</Badge>
        <small>{state.worker ?? 'Awaiting placement'}</small>
        {current && <code>SHA-256 {current.sha256.slice(0, 12)}</code>}
      </div>
      <SectionTabs
        label="Recovery details"
        value={tab}
        onChange={show}
        items={['Tests', 'Files', 'Memory', 'History'].map((id) => ({ id, label: id }))}
      >
        {tab === 'History' ? (
          <div className="flHistory">
            <EventList events={state.events} />
          </div>
        ) : !rows.length ? (
          <p className="flHint">Waiting for the first guest observation.</p>
        ) : tab === 'Tests' ? (
          <>
            <Table aria-label="Test results by revision">
              <TableHeader>
                <TableRow>
                  <TableHead>Observation</TableHead>
                  <TableHead>Revision</TableHead>
                  <TableHead>Passed</TableHead>
                  <TableHead>File SHA-256</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map(([name, s]) => (
                  <TableRow key={name}>
                    <TableCell>{name}</TableCell>
                    <TableCell>{s.progress}</TableCell>
                    <TableCell className={s.passed === s.total ? 'pass' : ''}>
                      {s.passed}/{s.total}
                    </TableCell>
                    <TableCell>
                      <code>{s.sha256.slice(0, 12)}</code>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <p className="flHint">
              Compare the restore with the chosen Point and the replay with the last source edit.
            </p>
          </>
        ) : (
          <dl className="prValues" aria-label={tab === 'Files' ? 'File SHA-256' : 'Memory markers'}>
            {rows.map(([name, s]) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{tab === 'Files' ? s.sha256 : s.marker}</dd>
              </div>
            ))}
          </dl>
        )}
      </SectionTabs>
    </section>
  )
}

export function PairRun({
  state,
  recorded,
  onRelease,
  busy,
  stopRequestedAt,
}: {
  state: PairState
  recorded: boolean
  onRelease?: () => void
  busy: boolean
  stopRequestedAt?: string
}) {
  const { stage, events, chosen, points, source, restored, final } = state
  const { recovery, replay, gap, dead, verified, complete } = pairEvidence(state)
  const point = points.find((p) => p.id === chosen) ?? points.at(-1)
  const invalid = ((restored || verified) && !recovery) || ((final || complete) && !replay)
  const blocked = stage === 'blocked' || !!state.error || invalid
  const description = blocked ? 'Review required' : (labels[stage] ?? stage)
  const elapsed =
    stopRequestedAt && complete ? Date.parse(complete.at) - Date.parse(stopRequestedAt) : 0
  const ready = points.filter((p) => p.ready).length
  const recent = events.filter(
    (e) => !['inventory', 'linked', 'capturing', 'running'].includes(e.kind),
  )
  return (
    <section className="flWork prRun" aria-label="Recovery job">
      <div className="between flLead">
        <div>
          <div className="flRow">
            <h1>Recover the duration parser</h1>
            <Badge variant="info" className="imTag">
              <ShieldCheck />
              Auto-recovery
            </Badge>
            <Badge
              variant={blocked ? 'danger' : replay ? 'positive' : 'info'}
              className={'flStatus ' + (blocked ? 'blocked' : replay ? 'completed' : 'running')}
            >
              <i />
              {blocked ? 'Blocked' : replay ? 'Recovered' : 'Running'}
            </Badge>
          </div>
          <p>
            <code>duration.py</code> · Synthetic task ·{' '}
            {recorded ? 'Recorded AWS · Read only' : 'Native Virtax'}
          </p>
          <small className="flDeadline">
            <Server />
            worker-1 → worker-0 · Virtax {state.version}
          </small>
        </div>
        {!recorded && !blocked && replay && stage === 'rejoined' && onRelease && (
          <Button className="outline" disabled={busy} onClick={onRelease}>
            <Trash2 />
            Release resources
          </Button>
        )}
      </div>
      <section className="imProgress box" aria-label="Automatic recovery">
        <div role="status">
          <h2>
            <RotateCcw />
            Recovery <span>·</span> {description}
          </h2>
          <p>
            {blocked ? (
              'Inspect the controller ledger before taking further action.'
            ) : replay ? (
              <>
                <b>
                  Revision {source?.progress} → {restored?.progress} → {final?.progress}
                </b>{' '}
                · Memory marker and file matched. {gap} {gap === 1 ? 'edit' : 'edits'} replayed.
              </>
            ) : stage === 'armed' ? (
              'Monitoring worker-1. The latest edit will need replay after a failure.'
            ) : (
              events.at(-1)?.detail
            )}
          </p>
        </div>
        <div className="imMeter">
          <div>
            <b>{ready} / 2 Points shared-ready</b>
            <small>
              {stage === 'released'
                ? 'At capture'
                : point
                  ? 'Revision ' + point.progress
                  : 'Awaiting capture'}
            </small>
          </div>
          <div
            role="progressbar"
            aria-label="Verified shared Points"
            aria-valuemin={0}
            aria-valuemax={2}
            aria-valuenow={ready}
          >
            {[0, 1].map((i) => (
              <i key={i} data-done={!!points[i]?.ready} />
            ))}
          </div>
        </div>
      </section>
      <PairGraph state={state} />
      <div className="flSplit">
        <Samples state={state} />
        <section className="box flPanel imHistory" aria-label="Recovery history">
          <h2>
            <Clock3 />
            Recovery history
          </h2>
          <p>Last observed · {state.nodes.map((n) => n.id + ' ' + n.health).join(' · ')}</p>
          {dead && verified && recovery && (
            <div className="imWitness">
              <b>From failure detection</b>
              <p>Restore verified in {Math.round(verified.ms - dead.ms)} ms</p>
              {complete && replay && (
                <p>Including replay · {Math.round(complete.ms - dead.ms)} ms</p>
              )}
              {elapsed > 0 && <p>From stop request · ≈ {(elapsed / 1000).toFixed(1)} s</p>}
            </div>
          )}
          <EventList events={recent.slice(-6).reverse()} />
          {stage === 'released' && state.inventory && (
            <p>
              Final inventory · {state.inventory.machines} VMs · {state.inventory.points} Points ·{' '}
              {state.inventory.writable + state.inventory.frozen} disks
            </p>
          )}
          <p>
            The control plane and shared storage are on worker-0. Source drain safety is unverified.
          </p>
        </section>
      </div>
    </section>
  )
}
