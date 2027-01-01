import { Loading } from './components/ui/skeleton'
import { ErrorState } from './ui'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import { SectionTabs } from './SectionTabs'
// The files below are an explicit Vite allowlist, never controller responses.
import { useEffect, useState } from 'react'
import { Activity, Clock3, Download, GitBranch, History, Timer } from 'lucide-react'
import { Graph } from './Graph'
import { Tests, OperationInspection } from './JobDetail'
import { Modal } from './jobs'
import type { Operation, Run } from './model'
import { PairRun, type PairState } from './PairRun'
import { Back } from './FleetLinks'
import { validate, proofFile, targetName, targets, type Target } from './links'

type Single = {
  selected: Run
  trail: { kind: string; ns: number; generation?: number; age_s?: number }[]
  catalog: { nodes: { id: string; cpu: number; memory_mib: number }[] }
  first: Run
  witness: { state: { marker: string }; machine_id: string }
}
type Timing = {
  arm: string
  urgent_result_ms: number
  total_including_standby_ms: number
  replayed_mib: number
  low_sha256: string
}
type RecordSet =
  | { kind: 'pair'; snapshots: PairState[]; request: string; clean: boolean }
  | { kind: 'single'; state: Single; outage: number }
  | { kind: 'priority'; trials: Timing[] }

const base = '/observations/'
async function get<T>(file: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(base + file, {
    signal,
    mode: 'same-origin',
    credentials: 'omit',
    redirect: 'error',
  })
  if (!response.ok) throw Error('Missing evidence')
  return response.json()
}
async function read(target: Target, signal: AbortSignal): Promise<RecordSet> {
  if (target === 'pair') {
    const snapshots = await Promise.all(
      ['armed', 'complete', 'report'].map((n) =>
        get<PairState>('byoc-pair/' + n + '.json', signal),
      ),
    )
    const events = await get<{ event: string; at: string }[]>('byoc-pair/interruption.json', signal)
    const teardown = await get<{
      states: string[]
      by_tag_and_id: Record<string, number>
      instance_address_detached: boolean
    }>('byoc-pair/recheck.json', signal)
    snapshots.forEach((s) => validate('pair', s))
    if (
      snapshots.some(
        (s, i) =>
          s.stage !== ['armed', 'complete', 'released'][i] ||
          !s.run_id ||
          s.run_id !== snapshots[0].run_id ||
          s.safe_to_drain !== false,
      ) ||
      events[0].event !== 'stop_requested_skip_os_shutdown'
    )
      throw Error()
    return {
      kind: target,
      snapshots,
      request: events[0].at,
      clean:
        teardown.states.length === 2 &&
        teardown.states.every((s) => s === 'terminated') &&
        teardown.instance_address_detached &&
        Object.values(teardown.by_tag_and_id).every((n) => n === 0),
    }
  }
  if (target === 'single') {
    const state = await get<Single>(proofFile.single, signal)
    const tunnel = await get<{ trail: { kind: string; ns: number }[] }>(
      'byoc-web/tunnel.json',
      signal,
    )
    const mark = (kind: string) => tunnel.trail.find((t) => t.kind === kind)!.ns
    if (
      state.selected.id !== state.first.id ||
      !state.selected.branches.some(
        (b) =>
          b.id === state.selected.selected?.branch_id &&
          b.state.sha256 === state.selected.selected.sha256,
      )
    )
      throw Error()
    return { kind: target, state, outage: (mark('rebuilt') - mark('dropped')) / 1e9 }
  }
  const series = await Promise.all(
    [1, 2, 3].map((n) =>
      get<{ arms: Timing[]; status: string }>(
        'intermission-window/batch' + n + '/summary.json',
        signal,
      ),
    ),
  )
  if (
    series.some(
      (s) =>
        s.status !== 'complete' ||
        s.arms.length !== 16 ||
        !s.arms.every(
          (a) =>
            a.low_sha256 &&
            Number.isFinite(a.urgent_result_ms) &&
            a.urgent_result_ms > 0 &&
            Number.isFinite(a.total_including_standby_ms),
        ) ||
        seriesKeys.some((k) => s.arms.filter((a) => a.arm.startsWith(k)).length !== 4),
    )
  )
    throw Error()
  return { kind: target, trials: series.flatMap((s) => s.arms) }
}

export function NativeRecords({ target }: { target: Target }) {
  const [data, show] = useState<RecordSet>()
  const [step, jump] = useState(1)
  const [error, fail] = useState(false)
  useEffect(() => {
    const req = new AbortController()
    read(target, req.signal)
      .then((r) => {
        if (!req.signal.aborted) show(r)
      })
      .catch(() => {
        if (!req.signal.aborted) fail(true)
      })
    return () => req.abort()
  }, [target])
  const id =
    data?.kind === 'pair'
      ? data.snapshots[0].run_id
      : data?.kind === 'single'
        ? data.state.selected.id
        : undefined
  return (
    <>
      <div className="lnBar">
        <Back href="#/compute" title="Back to compute" id={id ?? undefined} />
        <div className="lnChoices" role="group" aria-label="AWS records">
          {targets.map((t) => (
            <a key={t} aria-current={t === target ? 'page' : undefined} href={'#/evidence/' + t}>
              {targetName[t]}
            </a>
          ))}
        </div>
      </div>
      {error ? (
        <ErrorState
          page
          title="The recorded observations could not be loaded."
          description="Check the evidence bundle."
        />
      ) : !data ? (
        <Loading>Loading record…</Loading>
      ) : data.kind === 'single' ? (
        <SingleRecord state={data.state} outage={data.outage} />
      ) : data.kind === 'priority' ? (
        <Comparison trials={data.trials} />
      ) : (
        <>
          <div className="lnPhases" role="group" aria-label="Recorded snapshots">
            <History /> Recorded snapshots
            {['Before loss', 'Recovered', 'Released'].map((label, i) => (
              <Button variant="plain" key={i} aria-pressed={step === i} onClick={() => jump(i)}>
                {label}
              </Button>
            ))}
            {step === 2 && data.clean && <strong className="pass">Both hosts terminated</strong>}
          </div>
          <PairRun
            key={step}
            state={data.snapshots[step]}
            stopRequestedAt={data.request}
            recorded
            busy={false}
          />
        </>
      )}
      {data && (
        <div className="lnSources">
          <span>Recorded AWS · Read only · 29 Dec 2026 UTC</span>
          {(target === 'priority'
            ? [1, 2, 3].map((n) => 'intermission-window/batch' + n + '/summary.json')
            : [proofFile[target]]
          ).map((f, i) => (
            <a key={f} href={base + f} download>
              <Download /> {target === 'priority' ? 'Batch ' + (i + 1) : 'Raw record'}
            </a>
          ))}
          {target === 'pair' && (
            <a href={base + 'byoc-pair/interruption.json'} download>
              <Download /> Stop log
            </a>
          )}
        </div>
      )}
    </>
  )
}

function SingleRecord({ state: w, outage }: { state: Single; outage: number }) {
  const run = w.selected
  const [active, focus] = useState(run.branches.find((b) => b.id === run.selected?.branch_id)!)
  const [op, inspect] = useState<Operation>()
  const [tab, choose] = useState('Tests')
  const node = w.catalog.nodes[0]
  const first = w.first.branches[0]
  const same =
    w.witness.machine_id === first.machine_id && w.witness.state.marker === first.state.marker
  const closed = w.trail.find((e) => e.kind === 'stale')
  const renewed = w.trail.find((e) => e.kind === 'reconnected')
  return (
    <section className="flWork">
      <div className="flLead">
        <div className="flRow">
          <h1>Compare duration fixes</h1>
          <Badge variant="positive" className="flStatus completed">
            <i />
            Selected
          </Badge>
        </div>
        <p>
          Recorded AWS · Read only · {node.id} · {node.cpu} vCPU ·{' '}
          {node.memory_mib.toLocaleString('en-US')} MiB
        </p>
      </div>
      <section className="imProgress box">
        <div>
          <h2>
            <Activity /> Browser link restored
          </h2>
          <p>
            Private tunnel down for <b>{outage.toFixed(2)} s</b> · Grant {closed?.generation} →{' '}
            {renewed?.generation} · {same ? 'Same VM and memory marker' : 'Identity unverified'}
          </p>
        </div>
        <div>
          <strong>{run.branches.find((b) => b.id === run.selected?.branch_id)?.name}</strong>
          <p>Selected · SHA-256 {run.selected?.sha256.slice(0, 12)}</p>
        </div>
      </section>
      <Graph
        run={run}
        active={active}
        focus={focus}
        inspect={inspect}
        history={() => choose('History')}
      />
      <div className="flSplit">
        <section className="box flEvidence">
          <div className="flRow flInspect">
            <h2>
              <GitBranch />
              {active.name}
            </h2>
            <Badge className="chip">Gen {active.generation}</Badge>
            <small>
              {active.state.passed}/{active.state.total} passed
            </small>
            <code>SHA-256 {active.state.sha256.slice(0, 12)}</code>
          </div>
          <SectionTabs
            label="Recorded branch details"
            value={tab}
            onChange={choose}
            items={['Tests', 'Diff', 'Source', 'History'].map((id) => ({ id, label: id }))}
          >
            {tab === 'Tests' ? (
              <Tests run={run} active={active} focus={focus} />
            ) : tab === 'History' ? (
              <div className="lnOps">
                {run.operations.map((o, i) => (
                  <Button className="outline" key={o.id} onClick={() => inspect(o)}>
                    {i + 1} · {o.kind}
                  </Button>
                ))}
              </div>
            ) : (
              <div className="flCode">
                <pre>
                  {(tab === 'Diff' ? active.state.diff || 'Original file' : active.state.source)
                    .split('\n')
                    .map((l, i) => (
                      <span
                        key={i}
                        className={l.startsWith('+') ? 'pass' : l.startsWith('-') ? 'fail' : ''}
                      >
                        {l + '\n'}
                      </span>
                    ))}
                </pre>
              </div>
            )}
          </SectionTabs>
        </section>
        <aside className="box flPanel">
          <h2>
            <Clock3 /> Connection history
          </h2>
          {w.trail
            .filter((e) =>
              [
                'linked',
                'running',
                'silent',
                'stale',
                'reconnected',
                'selected',
                'unlinked',
              ].includes(e.kind),
            )
            .map((e) => (
              <div className="lnStep" key={e.kind}>
                <code>+{((e.ns - w.trail[0].ns) / 1e9).toFixed(1)}s</code>
                {
                  {
                    linked: 'Owner linked worker',
                    running: 'Guest running',
                    silent: 'New dispatch blocked',
                    stale: 'Grant expired',
                    reconnected: 'Owner renewed grant',
                    selected: 'Artifact selected',
                    unlinked: 'Worker unlinked',
                  }[e.kind]
                }
              </div>
            ))}
          <small>The host stayed up. Reopening transport alone could not renew access.</small>
        </aside>
      </div>
      {op && (
        <Modal title="Recorded operation" close={() => inspect(undefined)}>
          <OperationInspection op={op} run={run} inspect={inspect} />
        </Modal>
      )}
    </section>
  )
}

function median(values: number[]) {
  const sorted = values.slice().sort((a, b) => a - b)
  return (sorted[(sorted.length - 1) >> 1] + sorted[sorted.length >> 1]) / 2
}
const series = [
  ['meter', 'Earlier control'],
  ['plain', 'On demand'],
  ['near', 'Point at 82 MiB'],
  ['edge', 'Point at 84 MiB'],
]
const seriesKeys = series.map(([key]) => key)
export function Comparison({ trials }: { trials: Timing[] }) {
  const [selected, select] = useState('edge')
  const stats = series.map(([key, label]) => {
    const rows = trials.filter((r) => r.arm.startsWith(key))
    const values = rows.map((r) => r.urgent_result_ms)
    return {
      key,
      label,
      rows,
      result: median(values),
      worst: Math.max(...values),
      hits: values.filter((v) => v <= 500).length,
      total: median(rows.map((r) => r.total_including_standby_ms)),
    }
  })
  const current = stats.find((s) => s.key === selected)!
  const matches = new Set(trials.map((r) => r.low_sha256)).size === 1
  return (
    <section className="flWork">
      <div className="flLead">
        <h1>Intermission</h1>
        <p>Recorded AWS · 48 native runs · Prepared urgent guest · One policy slot</p>
      </div>
      <section className="ovSummary lnSummary">
        <div className="ovAttention">
          <Timer />
          <div>
            <h2>{current.result.toFixed(1)} ms to first result</h2>
            <p>
              {current.label} · Median · {current.hits}/{current.rows.length} within 500 ms
            </p>
          </div>
        </div>
        <div className="ovCapacity">
          <h2>{current.worst.toFixed(1)} ms slowest result</h2>
          <p>Both jobs including setup · {(current.total / 1000).toFixed(2)} s median</p>
        </div>
      </section>
      <div className="flSplit">
        <div className="flColumn">
          <div className="lnPanel box">
            <div className="lnHead">
              <h2>Time to first verified result</h2>
              <small>Median · 12 runs each</small>
            </div>
            {stats.map((s) => (
              <Button
                variant="plain"
                key={s.key}
                aria-pressed={selected === s.key}
                className="lnBarChart"
                onClick={() => select(s.key)}
              >
                <span>{s.label}</span>
                <span>
                  <i
                    style={{
                      width: (s.result / Math.max(...stats.map((v) => v.result))) * 100 + '%',
                    }}
                  />
                </span>
                <code>{s.result.toFixed(1)} ms</code>
              </Button>
            ))}
          </div>
          <div className="box flPanel">
            <h2>{current.label} · Individual results</h2>
            {[0, 1, 2].map((n) => (
              <div className="lnSamples" key={n}>
                <b>Batch {n + 1}</b>
                {current.rows.slice(n * 4, n * 4 + 4).map((r, i) => (
                  <code key={i}>{r.urgent_result_ms.toFixed(1)} ms</code>
                ))}
              </div>
            ))}
          </div>
        </div>
        <aside className="box flPanel">
          <h2>
            <Activity /> Measurement scope
          </h2>
          <p>
            Interrupt a compression job at 96 MiB. Start the urgent guest after the batch yields.
            Wake and finish the 384 MiB stream.
          </p>
          <p>
            {matches ? 'All 48 batch outputs matched.' : 'Output mismatch.'}{' '}
            {current.rows.reduce((n, r) => n + r.replayed_mib, 0)} MiB replayed in this group.
          </p>
          <p>
            These runs used a prepared guest. The live Fleet workload starts its urgent guest cold.
            The slot limits placement by policy.
          </p>
          <small>One AWS c7i.xlarge · Virtax 0.1.25 · No model calls</small>
        </aside>
      </div>
    </section>
  )
}
