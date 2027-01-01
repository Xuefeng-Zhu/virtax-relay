import { Hint } from './components/ui/tooltip'
import { Button } from './components/ui/button'
import { useEffect, useRef, useState } from 'react'
import {
  GitBranch,
  GitFork,
  Diamond,
  History,
  CircleDot,
  CirclePlay,
  Moon,
  Sun,
  RotateCcw,
  Server,
  ArrowLeft,
  ArrowRight,
} from 'lucide-react'
import { color, pointName, removed, type Run, type Branch, type Operation } from './model'

const row = 62
const symbols: Record<string, typeof CircleDot> = {
  start: CirclePlay,
  checkpoint: Diamond,
  fork: GitBranch,
  restore: RotateCcw,
  worker_loss: RotateCcw,
  mutate: CircleDot,
  move: Server,
  hibernate: Moon,
  wake: Sun,
}
type Props = {
  run: Run
  active: Branch
  focus: (b: Branch) => void
  history: () => void
  inspect: (op: Operation) => void
  schedule?: boolean
}

// Columns encode causal dependencies. Siblings begin at their own Point,
// even if other branches have progressed by the time they are created.
export function graphLayout(run: Run) {
  const nodes: {
    track: number
    column: number
    op: Operation
    from?: { track: number; column: number }
  }[] = []
  const points = new Map<string, { track: number; column: number }>()
  const heads = run.branches.map(() => 0)
  for (const op of run.operations) {
    if (op.status !== 'succeeded' || !Object.hasOwn(symbols, op.kind)) continue
    const track = run.branches.findIndex(
      (b) => b.id === (op.result?.branch_id || op.params.branch_id),
    )
    if (track < 0) continue
    // The worker-loss request has no Point until the controller fences the
    // old generation and chooses a verified source.
    const from = points.get(
      String(op.kind === 'worker_loss' ? op.result?.checkpoint_id : op.params.checkpoint_id),
    )
    const column = op.kind === 'start' ? 0 : Math.max(heads[track], from?.column ?? 0) + 1
    if (op.kind === 'checkpoint' && op.result?.checkpoint_id)
      points.set(op.result.checkpoint_id, { track, column })
    nodes.push({ track, column, op, from })
    heads[track] = column
  }
  return { nodes, heads }
}

export function Graph({ run, active, focus, history, inspect, schedule }: Props) {
  const canvas = useRef<HTMLDivElement>(null)
  const [width, resize] = useState(320)
  useEffect(() => {
    const observer = new ResizeObserver(([e]) => resize(e.contentRect.width))
    observer.observe(canvas.current!)
    return () => observer.disconnect()
  }, [])
  const { nodes, heads } = graphLayout(run)
  const cols = Math.max(...heads, 3)
  const compact = width < 330
  const w = Math.max(width, cols * (compact ? 28 : 68) + (compact ? 40 : 68))
  const height = run.branches.length * row
  const x = (c: number) => 16 + ((w - (compact ? 40 : 68)) * c) / cols
  const y = (t: number) => row * (t + 0.5)
  function jump(index: number) {
    const button = canvas.current?.querySelectorAll<HTMLButtonElement>('.node')[index]
    button?.focus()
  }
  function scroll(direction: number) {
    canvas.current?.scrollBy({ left: direction * (width - 28) })
  }
  return (
    <section className="graph" aria-label="Run timeline">
      <div className="graphHead">
        <h2>
          <GitFork size={18} />
          Execution graph
        </h2>
        <Button variant="plain" onClick={history}>
          <History />
          {schedule
            ? 'Job events'
            : run.checkpoints.length +
              (run.checkpoints.length === 1 ? ' checkpoint' : ' checkpoints')}
        </Button>
      </div>
      <div className="lanes">
        <div className={w > width ? 'tracks overflow' : 'tracks'} ref={canvas}>
          <div style={{ width: w, height }}>
            <svg width={w} height={height} aria-hidden="true">
              {run.branches.map((b, i) => (
                <g key={b.id} stroke={color(run, b)} fill="none">
                  <path
                    d={`M${x(heads[i])} ${y(i)} H${w - 9}`}
                    strokeWidth="1.7"
                    strokeDasharray="4 5"
                    opacity=".7"
                  />
                  <circle cx={w - 8} cy={y(i)} r="4" strokeWidth="2" />
                </g>
              ))}
              {nodes.map(({ track: t, column: c, from, op }) => {
                if (c === 0) return null
                const a = from?.column ?? c - 1,
                  b = from?.track ?? t
                const span = (x(c) - x(a)) * 0.53
                const rewind = op.kind === 'restore' || op.kind === 'worker_loss'
                // Draw the rewind around discarded edits in the same lane.
                const lift = rewind && b === t && c - a > 1 ? 28 : 0
                return (
                  <path
                    key={op.id}
                    d={`M${x(a)} ${y(b)} C${x(a) + span} ${y(b) - lift},${x(c) - span} ${y(t) - lift},${x(c)} ${y(t)}`}
                    fill="none"
                    stroke={color(run, run.branches[t])}
                    strokeWidth="2.5"
                    strokeDasharray={rewind ? '5 3' : undefined}
                  />
                )
              })}
            </svg>
            {nodes.map(({ track, column, op }, index) => {
              const cp = op.kind === 'checkpoint' && op.result?.checkpoint_id
              const Icon = symbols[op.kind]
              const title =
                op.kind === 'worker_loss' && op.result?.checkpoint_id
                  ? 'Simulated recovery from ' + pointName(run, op.result.checkpoint_id)
                  : cp
                    ? pointName(run, cp)
                    : op.kind
              return (
                <Hint key={op.id} label={title + ' · ' + run.branches[track].name}>
                  <Button
                    variant="plain"

                    className={'node ' + op.kind}

                    aria-label={title + ' on ' + run.branches[track].name}
                    aria-haspopup="dialog"
                    onKeyDown={(event) => {
                      const next = {
                        ArrowLeft: index - 1,
                        ArrowRight: index + 1,
                        Home: 0,
                        End: nodes.length - 1,
                      }[event.key]
                      if (next == null) return
                      event.preventDefault()
                      jump(next)
                    }}
                    style={{
                      left: x(column),
                      top: y(track),
                      color: color(run, run.branches[track]),
                    }}
                    onClick={() => inspect(op)}
                  >
                    <Icon />
                    {cp && <small>{title}</small>}
                  </Button>
                </Hint>
              )
            })}
          </div>
        </div>
        {run.branches.map((b) => (
          <Hint key={b.id} label={'Inspect ' + b.name}>
            <Button
              variant="plain"
              className="lane"

              aria-pressed={b.id === active.id}
              onClick={() => focus(b)}

              style={{ height: row }}
            >
              <span className="laneName">
                <GitBranch style={{ color: color(run, b) }} />
                <span>{b.name}</span>
              </span>
              <span className="score" data-phase={b.phase}>
                <span className="ticks">
                  {b.state.tests.map((t) => (
                    <i key={t.name} style={{ background: t.passed ? color(run, b) : undefined }} />
                  ))}
                </span>
                <strong>
                  {removed(run, b.machine_id)
                    ? 'off'
                    : b.phase === 'hibernated'
                      ? 'asleep'
                      : b.phase === 'uncertain'
                        ? 'check'
                        : b.state.passed + '/' + b.state.total}
                </strong>
              </span>
            </Button>
          </Hint>
        ))}
      </div>
      <div className="legend">
        <span>
          <CirclePlay />
          Start
        </span>
        {!schedule && (
          <>
            <span>
              <Diamond />
              Checkpoint
            </span>
            <span>
              <GitBranch />
              Fork
            </span>
          </>
        )}
        <span>
          <CircleDot />
          Patch
        </span>
        {nodes.some((n) => ['restore', 'worker_loss'].includes(n.op.kind)) && (
          <span>
            <RotateCcw />
            Restore
          </span>
        )}
        {nodes.some((n) => n.op.kind === 'move') && (
          <span>
            <Server />
            Move
          </span>
        )}
        {nodes.some((n) => n.op.kind === 'hibernate') && (
          <span>
            <Moon /> Hibernate
          </span>
        )}
        {nodes.some((n) => n.op.kind === 'wake') && (
          <span>
            <Sun /> Wake
          </span>
        )}
        {w > width ? (
          <span className="graphScroll" style={{ marginLeft: 'auto' }}>
            <Button variant="plain" aria-label="Earlier steps" onClick={() => scroll(-1)}>
              <ArrowLeft />
            </Button>
            <Button variant="plain" aria-label="Later steps" onClick={() => scroll(1)}>
              <ArrowRight />
            </Button>
          </span>
        ) : (
          <span className="push">Tests passed</span>
        )}
      </div>
    </section>
  )
}
