import { Trail } from './components/ui/breadcrumb'
import { Loading } from './components/ui/skeleton'
import { ErrorState } from './ui'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronRight,
  Clock3,
  Database,
  History,
  Layers,
  Network,
  Server,
  ShieldCheck,
  Timer,
  Zap,
} from 'lucide-react'
import { Modal } from './jobs'
import { VMOnboarding } from './VMOnboarding'
import { PairRun } from './PairRun'
import { short } from './model'
import {
  allowed,
  connectors,
  descriptions,
  Denied,
  exchange,
  reconciled,
  targetName,
  targets,
  type Dedicated,
  type Intent,
  type PriorityState,
  type Snapshot,
  type Target,
  type Verb,
} from './links'
import './links.css'

const glyphs = { single: Server, pair: Network, priority: Timer }
const stages = { single: 'Branch comparison', pair: 'Point recovery', priority: 'Urgent handoff' }
const path = { single: 'byoc-web', pair: 'byoc-pair', priority: 'byoc-priority' }

export function extension(hash: string) {
  const m = /^#\/(compute|evidence|fleet)\/(single|pair|priority)(?:\/(run_[0-9a-f]{32}))?$/.exec(
    hash,
  )
  if (!m || (m[1] === 'fleet' && (!m[3] || m[2] === 'single')) || (m[1] !== 'fleet' && m[3])) return
  return { page: m[1], target: m[2] as Target, run: m[3] }
}

function usePeer(target: Dedicated, enabled: boolean) {
  const [snapshot, set] = useState<Snapshot>()
  const [offline, lose] = useState(false)
  const [busy, send] = useState(false)
  const [error, fail] = useState('')
  const [stamp, refresh] = useState(0)
  const pendingKey = 'relay.intent.' + target
  const [pending, hold] = useState<Intent | undefined>(() => {
    if (!enabled) return
    const raw = sessionStorage.getItem(pendingKey)
    if (!raw) return
    try {
      const saved = JSON.parse(raw)
      if (['run', 'release', 'link'].includes(saved?.command) && typeof saved.key === 'string')
        return saved
    } catch {
      /* Hold invalid intent data until the owner inspects the link. */
    }
    return { command: 'release', key: 'invalid', run: null }
  })
  const exchangeNo = useRef(0)
  const active = useRef(false)
  const known = useRef<string | null>(null)
  function observe(s: Snapshot) {
    if (known.current && s.run_id !== known.current) throw Error('Run changed')
    known.current = s.run_id
    set(s)
    lose(false)
    if (pending && reconciled(target, s, pending)) {
      sessionStorage.removeItem(pendingKey)
      hold(undefined)
    }
  }
  useEffect(() => {
    if (!enabled || busy) return
    const ctrl = new AbortController()
    const current = ++exchangeNo.current
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      let wait = 3000
      try {
        const s = await exchange(target, AbortSignal.any([ctrl.signal, AbortSignal.timeout(13000)]))
        if (ctrl.signal.aborted || current !== exchangeNo.current) return
        observe(s)
        if (s.run_id && !['released', 'blocked', 'complete'].includes(s.stage)) wait = 650
      } catch {
        if (!ctrl.signal.aborted && current === exchangeNo.current) lose(true)
      }
      if (!ctrl.signal.aborted && current === exchangeNo.current) timer = setTimeout(poll, wait)
    }
    void poll()
    return () => {
      ctrl.abort()
      clearTimeout(timer)
    }
  }, [target, enabled, busy, pending, stamp])
  async function act(command: Verb) {
    if (
      !enabled ||
      busy ||
      active.current ||
      offline ||
      pending ||
      !snapshot ||
      !allowed(target, snapshot, command)
    )
      return
    const intent = { command, key: crypto.randomUUID(), run: snapshot.run_id }
    active.current = true
    ++exchangeNo.current
    send(true)
    fail('')
    try {
      sessionStorage.setItem(pendingKey, JSON.stringify(intent))
      const s = await exchange(target, AbortSignal.timeout(14000), intent)
      if (!reconciled(target, s, intent)) throw Error('Unconfirmed outcome')
      observe(s)
      sessionStorage.removeItem(pendingKey)
      if (s.run_id && command === 'run') location.hash = '/fleet/' + target + '/' + s.run_id
    } catch (e) {
      if (e instanceof Denied) {
        sessionStorage.removeItem(pendingKey)
        fail('The controller refused this request. Check the current worker state.')
      } else hold(intent)
    } finally {
      active.current = false
      send(false)
      refresh((v) => v + 1)
    }
  }
  return {
    enabled,
    snapshot,
    offline,
    busy,
    error,
    pending,
    act,
    reload: () => refresh((v) => v + 1),
  }
}

type Peer = ReturnType<typeof usePeer>
export function usePrivateLinks(visible: boolean) {
  const enabled = visible ? connectors() : []
  const pair = usePeer('pair', enabled.includes('pair'))
  const priority = usePeer('priority', enabled.includes('priority'))
  return { enabled, pair, priority }
}
type Links = ReturnType<typeof usePrivateLinks>
function PeerState({ peer }: { peer?: Peer }) {
  if (!peer) return <Badge className="flStatus">Owner access</Badge>
  const state = peer.snapshot?.stage
  const bad = peer.offline || peer.pending || state === 'blocked'
  return (
    <Badge
      variant={bad ? 'danger' : state === 'released' || state === 'complete' ? 'positive' : 'info'}
      className={
        'flStatus ' +
        (bad ? 'blocked' : state === 'released' || state === 'complete' ? 'completed' : 'running')
      }
    >
      <i />
      {peer.offline ? 'Offline' : peer.pending ? 'Unconfirmed' : (state ?? 'Checking')}
    </Badge>
  )
}
export function Enrollment({ links, localBatch }: { links: Links; localBatch?: () => void }) {
  return (
    <>
      <div className="ovTitle">
        <h1>Compute</h1>
        <p>Choose where to run a job. Live workers require a private link and owner approval.</p>
      </div>
      <section className="ovSummary lnSummary">
        <div className="ovAttention">
          <Layers />
          <div>
            <h2>Local emulator</h2>
            <p>Run a batch, interrupt it with an urgent job and inspect the wake.</p>
          </div>
        </div>
        {localBatch && (
          <Button className="outline" onClick={localBatch}>
            New batch <ArrowRight />
          </Button>
        )}
      </section>
      <section className="lnPanel box">
        <div className="lnHead">
          <h2>
            <Server /> Bring your own compute
          </h2>
          <span>
            {links.enabled.length ? links.enabled.length + ' enabled locally' : 'Private links off'}
          </span>
        </div>
        {targets.map((t) => {
          const Glyph = glyphs[t]
          const enabled = links.enabled.includes(t)
          return (
            <div key={t} className="lnPool">
              <Glyph />
              <div>
                <h3>{targetName[t]}</h3>
                <p>
                  {descriptions[t]}
                  {enabled && t === 'single' && (
                    <>
                      {' '}
                      <a className="vmSetupLink" href="#/compute/single">
                        Setup &amp; diagnostics
                      </a>
                    </>
                  )}
                </p>
              </div>
              {enabled ? (
                <PeerState peer={t === 'single' ? undefined : links[t]} />
              ) : (
                <Badge className="flStatus">
                  <i />
                  Not enabled
                </Badge>
              )}
              <a
                href={'#/evidence/' + t}
                className="lnRecord"
                aria-label={'Inspect ' + targetName[t] + ' recording'}
              >
                <History /> AWS record
              </a>
              <Button asChild>
                <a
                  href={enabled && t === 'single' ? '/connect/single/#/compute' : '#/compute/' + t}
                  aria-label={(enabled ? 'Open ' : 'Set up ') + targetName[t]}
                  className="button outline"
                >
                  {enabled ? 'Open' : 'Set up'}
                  <ChevronRight />
                </a>
              </Button>
            </div>
          )
        })}
      </section>
      <p className="lnFoot">
        <ShieldCheck /> Only the fixed workloads above can use live workers. Relay accepts no host
        addresses or credentials in this page.
      </p>
    </>
  )
}

export function LinkedRuns({ links }: { links: Links }) {
  if (!links.enabled.length) return null
  return (
    <section aria-label="Private compute" className="lnLinked">
      {links.enabled.map((t) => {
        const peer = t === 'single' ? undefined : links[t]
        const rid = peer?.snapshot?.run_id
        return (
          <a
            className="box"
            key={t}
            href={
              t === 'single'
                ? '/connect/single/#/fleet'
                : rid
                  ? '#/fleet/' + t + '/' + rid
                  : '#/compute/' + t
            }
          >
            <Server /> {targetName[t]} {rid && <code>{short(rid)}</code>}
            <PeerState peer={peer} />
            <ChevronRight />
          </a>
        )
      })}
    </section>
  )
}

export function Highlights() {
  return (
    <div className="lnHighlights">
      <strong>Recorded AWS runs</strong>
      {targets.map((t) => (
        <a key={t} href={'#/evidence/' + t}>
          {stages[t]} <ArrowRight />
        </a>
      ))}
    </div>
  )
}

type Preflight = {
  version: string
  nodes: { id: string; cpu: number; memory_mib: number }[]
  checks: { label: string; ok: boolean; detail: string }[]
}
function Setup({ target }: { target: Target }) {
  const [sample, display] = useState<Preflight>()
  const [failed, fail] = useState(false)
  useEffect(() => {
    if (target === 'priority') return
    const ctrl = new AbortController()
    const file = target === 'pair' ? 'byoc-pair/armed.json' : 'byoc-web/web.json'
    fetch('/observations/' + file, {
      signal: ctrl.signal,
      credentials: 'omit',
      mode: 'same-origin',
      redirect: 'error',
    })
      .then((r) => r.json())
      .then((r) => {
        const data = target === 'pair' ? r : r.catalog
        if (!data?.checks?.length || !data.nodes?.length) throw Error()
        display(data)
      })
      .catch(() => {
        if (!ctrl.signal.aborted) fail(true)
      })
    return () => ctrl.abort()
  }, [target])
  return (
    <div className="flWork">
      <div className="flLead">
        <h1>{targetName[target]}</h1>
        <p>{descriptions[target]}</p>
      </div>
      <div className="lnGuide">
        <section className="box flPanel">
          <h2>
            <ShieldCheck /> Enable an owner link
          </h2>
          <ol>
            <li>
              <strong>Prepare dedicated compute</strong>
              <p>
                Use{' '}
                {target === 'pair'
                  ? 'a two-worker cluster with shared storage'
                  : 'an empty one-server installation'}{' '}
                running Virtax 0.1.25. Check Linux, KVM, the host module and storage.
              </p>
            </li>
            <li>
              <strong>Forward the private service socket</strong>
              <p>Use verified SSH to forward the owner service to this local path.</p>
              <code>.local/{path[target]}/link.sock</code>
            </li>
            <li>
              <strong>Restart Fleet with this link enabled</strong>
              <p>Stop the local demo first. In the installed Python environment run</p>
              <pre className="lnCommand">
                python -m scripts.fleet_links --enable {target} --port 8744
              </pre>
            </li>
          </ol>
          <small>
            See docs/fleet-links.md for host prerequisites. No cloud access from this session.
          </small>
        </section>
        <section className="box flPanel">
          <h2>
            <History /> Recorded AWS {target === 'priority' ? 'comparison' : 'checks'}
          </h2>
          {target === 'priority' ? (
            <p>
              Inspect 48 recorded runs with a prepared urgent guest. A new owner link runs one
              cold-start comparison arm, with an interruption at 96 MiB.
            </p>
          ) : failed ? (
            <ErrorState compact title="Archived checks unavailable." />
          ) : !sample ? (
            <Loading rows={0}>Reading host checks…</Loading>
          ) : (
            <>
              <p>
                Virtax {sample.version} · {sample.checks.filter((c) => c.ok).length}/
                {sample.checks.length} checks passed · Hosts terminated
              </p>
              {sample.nodes.map((n) => (
                <div key={n.id} className="lnMachine">
                  <Server />
                  <strong>{n.id}</strong>
                  <span>
                    {n.cpu} vCPU · {n.memory_mib.toLocaleString('en-US')} MiB
                  </span>
                </div>
              ))}
              <ul className="clChecks">
                {sample.checks.map((c) => (
                  <li data-ok={c.ok} key={c.label}>
                    {c.ok ? <Check /> : <span>×</span>}
                    <b>{c.label}</b>
                    <span>{c.detail}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
          <Button asChild>
            <a href={'#/evidence/' + target} className="button outline">
              Inspect recorded AWS run <ArrowRight />
            </a>
          </Button>
        </section>
      </div>
    </div>
  )
}
export function Back({ href, title, id }: { href: string; title: string; id?: string }) {
  return (
    <Trail
      className="ovBack"
      items={[
        {
          href,
          label: (
            <>
              <ArrowLeft /> {title}
            </>
          ),
        },
        { label: id ? <code>{short(id)}</code> : 'Private link' },
      ]}
    />
  )
}
function Consent({ target, peer }: { target: Dedicated; peer: Peer }) {
  const s = peer.snapshot!
  const [checked, check] = useState<string[]>([])
  const [confirm, consent] = useState(false)
  const pair = 'nodes' in s
  const command = pair && s.stage === 'inventory' ? 'link' : 'run'
  const nodes = pair ? s.nodes : s.worker ? [s.worker] : []
  const valid = allowed(target, s, command) && !peer.pending && !peer.offline && !peer.busy
  const pick = command === 'link'
  const ready = nodes.length > 0 && (!pick || nodes.every((n) => checked.includes(n.id)))
  return (
    <div className="flWork" key={s.stage}>
      <div className="flLead">
        <h1>{targetName[target]}</h1>
        <p>Virtax {s.version} · Private link · Owner</p>
      </div>
      <div className="flSplit">
        <section className="box lnConsent">
          <h2>
            <Server />
            {pick ? 'Select both workers' : pair ? 'Linked workers' : 'Dedicated worker'}
          </h2>
          {nodes.map((n, i) => (
            <label key={n.id}>
              {pick && (
                <Input
                  type="checkbox"
                  disabled={!valid}
                  checked={checked.includes(n.id)}
                  onChange={(e) => {
                    consent(false)
                    check(e.target.checked ? [...checked, n.id] : checked.filter((v) => v !== n.id))
                  }}
                />
              )}
              <span>
                <strong>{n.id}</strong> ·{' '}
                {pair ? (i === 0 ? 'Source' : 'Recovery target') : 'Batch and urgent work'}
                <small>
                  {n.cpu} vCPU · {n.memory_mib.toLocaleString('en-US')} MiB
                </small>
              </span>
              {'health' in n && (
                <Badge variant={statusTone(n.health)} className="flStatus">
                  {n.health}
                </Badge>
              )}
            </label>
          ))}
          {pair && (
            <details>
              <summary>
                {s.checks.filter((c) => c.ok).length}/{s.checks.length} checks passed ·{' '}
                {(s.pool_bytes / 2 ** 30).toFixed(1)} GiB available
              </summary>
              {s.checks.map((c) => (
                <p key={c.label}>
                  {c.ok ? '✓' : '×'} {c.label} · {c.detail}
                </p>
              ))}
            </details>
          )}
          <label className="lnAgree">
            <Input
              type="checkbox"
              key={s.stage}
              disabled={!valid || !ready}
              checked={confirm && ready}
              onChange={(e) => consent(e.target.checked)}
            />
            {pick
              ? 'Authorize this pair for one recovery job.'
              : pair
                ? 'Run the fixed duration task on this pair.'
                : 'Run one batch with a scheduled urgent interruption.'}{' '}
            Host charges may apply.
          </label>
          <Button
            variant="default"
            className="dark"
            disabled={!valid || !ready || !confirm}
            onClick={() => {
              consent(false)
              void peer.act(command)
            }}
          >
            {peer.busy
              ? 'Waiting for confirmation…'
              : pick
                ? 'Link workers'
                : pair
                  ? 'Run recovery job'
                  : 'Run Intermission'}
          </Button>
        </section>
        <aside className="box flPanel">
          <h2>
            <ShieldCheck /> Job scope
          </h2>
          <p>
            {pair
              ? 'Save two shared Points and advance one edit beyond them. A separate operator controls the source stop. Relay waits for confirmed worker loss before restoring on the survivor.'
              : 'The batch yields at 96 MiB. Relay checks the hibernated state, runs one urgent job and verifies continuity after wake. One policy slot, cold urgent start.'}
          </p>
          <p>
            {pair
              ? 'Control and storage must survive. No source drain guarantee.'
              : 'Uses a fixed compression fixture. The service cleans up the two test guests.'}{' '}
            No model calls or external writes.
          </p>
        </aside>
      </div>
    </div>
  )
}
export function Connection({ target, links, run }: { target: Target; links: Links; run?: string }) {
  const [release, show] = useState<string>()
  const peer = target === 'single' ? null : links[target]
  const s = peer?.snapshot
  const rid = s?.run_id
  const busy = !peer || peer.busy || !!peer.pending || peer.offline
  const retry = peer?.offline && (
    <Button className="outline" onClick={peer.reload}>
      Retry read
    </Button>
  )
  return (
    <>
      <Back
        href={run ? '#/fleet' : '#/compute'}
        title={run ? 'Back to fleet' : 'Back to compute'}
        id={run}
      />
      {target === 'single' ? (
        <VMOnboarding enabled={links.enabled.includes('single')} />
      ) : !peer?.enabled ? (
        <Setup target={target} />
      ) : (
        <>
          {peer.offline && s && (
            <div role="alert" className="banner fail">
              Private link offline. Actions paused. Showing the last observation.
              {retry}
            </div>
          )}
          {peer.pending && (
            <div role="alert" className="banner">
              Outcome unknown. The request will not be repeated. Checking the original controller
              for confirmation.
            </div>
          )}
          {peer.error && (
            <p role="alert" className="banner fail">
              {peer.error}
            </p>
          )}
          {!s ? (
            peer.offline ? (
              <ErrorState
                page
                title="Private link offline."
                description="Actions paused. Check the owner’s tunnel."
                action={retry}
              />
            ) : (
              <Loading>Checking private link…</Loading>
            )
          ) : run && run !== rid ? (
            <ErrorState page title="This run does not belong to the current link." />
          ) : s.stage === 'blocked' && !rid ? (
            <ErrorState
              page
              title="The host requires manual review."
              description="No new jobs can start."
            />
          ) : !rid ? (
            <Consent key={s.stage} target={target} peer={peer} />
          ) : 'nodes' in s ? (
            <PairRun
              state={s}
              recorded={false}
              busy={busy}
              onRelease={() => show(s.run_id ?? undefined)}
            />
          ) : (
            <PriorityRun state={s} />
          )}
          {release && release === rid && s?.stage === 'rejoined' && (
            <Modal title="Release test resources?" close={() => show(undefined)}>
              <p>
                Release this run’s two guest machines, Points and disks. The hosts remain under
                owner control.
              </p>
              <Button
                variant="default"
                className="dark"
                disabled={busy}
                onClick={() => {
                  show(undefined)
                  void peer.act('release')
                }}
              >
                Confirm release
              </Button>
            </Modal>
          )}
        </>
      )}
    </>
  )
}

function PriorityRun({ state: s }: { state: PriorityState }) {
  const done = s.stage === 'complete' && s.cleanup_verified && s.continuity_verified
  return (
    <div className="flWork">
      <div className="flLead">
        <div className="flRow">
          <h1>Intermission</h1>
          <Badge
            variant={done ? 'positive' : statusTone(s.stage)}
            className={'flStatus ' + (done ? 'completed' : s.stage)}
          >
            <i />
            {s.stage}
          </Badge>
        </div>
        <p>{s.worker?.id} · Native Virtax · Cold urgent start · 1 policy slot</p>
      </div>
      {s.stage === 'blocked' && (
        <p className="banner fail">
          Manual review required. Check the host ledger and owned resources before continuing.
        </p>
      )}
      <section className="ovSummary lnSummary">
        <div className="ovAttention">
          <Timer />
          <div>
            <h2>
              {s.progress_mib} / {s.total_mib} MiB
            </h2>
            <p>
              {s.continuity_verified
                ? 'Process continuity verified'
                : 'Waiting for continuity evidence'}
            </p>
          </div>
        </div>
        <div className="ovCapacity">
          <h2>
            <Zap /> Urgent result
          </h2>
          <p>
            {s.metrics
              ? s.metrics.urgent_result_ms.toFixed(1) + ' ms from request'
              : 'Scheduled at ' + s.cut_mib + ' MiB'}
          </p>
        </div>
      </section>
      <div className="flSplit">
        <div className="box flPanel">
          <h2>
            <Database /> Workload proof
          </h2>
          {s.metrics ? (
            <>
              <p>
                Wake {s.metrics.resume_ms.toFixed(1)} ms · {s.metrics.replayed_mib} MiB replayed ·
                Total {(s.metrics.total_ms / 1000).toFixed(2)} s
              </p>
              <strong>Batch SHA-256</strong>
              <code>{s.metrics.low_sha256}</code>
              <strong>Urgent SHA-256</strong>
              <code>{s.metrics.urgent_sha256}</code>
            </>
          ) : (
            <p>
              Fixed 384 MiB compression task and 1 MiB urgent input. Measurements appear after
              execution.
            </p>
          )}
          {s.cleanup_verified && (
            <p className="pass">
              <Check /> Guest cleanup verified
            </p>
          )}
        </div>
        <aside className="box flPanel">
          <h2>
            <Clock3 /> Scheduling history
          </h2>
          {s.events.map((e, i) => (
            <div key={i} className="lnStep">
              <code>+{(e.ms / 1000).toFixed(2)}s</code>
              {e.detail}
            </div>
          ))}
        </aside>
      </div>
    </div>
  )
}
