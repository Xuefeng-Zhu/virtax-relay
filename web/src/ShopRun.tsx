import { useRef, useState, type ReactNode } from 'react'
import {
  ArrowRight,
  Check,
  Circle,
  CircleAlert,
  GitBranch,
  ScanLine,
  ShieldCheck,
} from 'lucide-react'
import { Button } from './components/ui/button'
import { Spinner } from './components/ui/spinner'
import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Trail } from './components/ui/breadcrumb'
import { AgentBinding, type AgentPair } from './AgentBinding'
import { ShopReview } from './ShopReview'
import type { ReviewProps } from './FormTask'
import type { Version } from './Workstream'
import './shopRun.css'

type Source = { repo: string; revision: string; request: string; path: string }
export type ShopOffer = { available: boolean; source_ref: string; snapshot: Source }
type CreateProps = {
  offer: ShopOffer
  currentPair?: AgentPair
  pools: readonly { id: string; generation: number; name: string; status: string }[]
  link: () => void
  onText: () => void
  busy: boolean
  api: <T>(url: string, method?: string, body?: unknown, key?: string) => Promise<T>
}
type RunProps = Pick<
  ReviewProps,
  'v' | 'owner' | 'grant' | 'busy' | 'ready' | 'error' | 'id' | 'history' | 'download'
> & { conflict: ReactNode; action: (op: string, extra?: object, permit?: string) => void }
const steps = [
  [
    'install',
    'Prepare workspace',
    'Check the public source files and install locked dependencies offline.',
  ],
  ['baseline', 'Build Shopfront', 'Compile the original app and run its published Jest tests.'],
  [
    'explore',
    'Explore in Chrome',
    'QA picks a product and quantities, checks the cart and reloads it.',
  ],
  ['repair', 'Write the repair', 'Send the observed issue to a separate coding session.'],
  [
    'guard',
    'Check the change',
    'Check syntax and all 110 quantity combinations. A rejected edit can be corrected once.',
  ],
  [
    'rebuild',
    'Rebuild in isolation',
    'Apply the checked edit to a fresh copy and run the project tests again.',
  ],
  [
    'retest',
    'Retest in Chrome',
    'Repeat the same actions in a clean browser and ask QA for a new verdict.',
  ],
  ['verify', 'Prepare your review', 'Match the source, build, screenshots, QA verdicts and patch.'],
]
const actorSteps: Record<string, string> = {
  pick: 'QA is choosing a product from the live catalog',
  quantities: 'QA is deciding how to split the order',
  inspect: 'QA is checking the visible cart feedback',
  diagnose: 'QA is comparing the feedback with the saved cart',
  code: 'The coding agent is writing TypeScript',
  correct: 'The first proposal failed validation. Asking the coding agent for one correction.',
  judge: 'QA is reviewing the rebuilt store',
}
type Event = Version['events'][number] & { tag?: string; reason?: string }
function Schedule({ v }: { v?: Version }) {
  const events = (v?.events ?? []) as Event[]
  const tags = events.filter((e) => e.kind === 'shop_phase')
  const last = events.at(-1)
  const held = v?.stage === 'held'
  const finished = !!v?.report
  const retried = events.some((e) => e.tag === 'correct')
  const timeline = steps.flatMap((s) =>
    s[0] === 'guard' && retried
      ? [
          s,
          [
            'recheck',
            'Check the correction',
            'Test the new proposal against the same constraints.',
          ],
        ]
      : [s],
  )
  const calls = events.filter((e) => e.kind === 'shop_result')
  return (
    <section className="srTrack">
      <header>
        <h2>{v?.run_id ? 'Run activity' : 'Execution plan'}</h2>
        <span>{calls.length} CLI responses</span>
      </header>
      <ol>
        {timeline.map(([tag, label, msg]) => {
          const event = tags.find((e) => e.tag === tag)
          const current = !!event && event === tags.at(-1) && !finished
          const live = current && last?.kind === 'shop_intent'
          return (
            <li
              key={tag}
              data-current={current || undefined}
              data-complete={(!!event && !current) || undefined}
            >
              {current ? (
                held ? (
                  <CircleAlert />
                ) : (
                  <Spinner />
                )
              ) : event && retried && tag === 'guard' ? (
                <CircleAlert style={{ color: 'var(--accent, #b84e1d)' }} />
              ) : event ? (
                <Check />
              ) : (
                <Circle />
              )}
              <div>
                <strong>{tag === 'guard' && retried ? 'First proposal rejected' : label}</strong>
                <p>
                  {live
                    ? actorSteps[last?.tag ?? '']
                    : tag === 'guard' && retried
                      ? 'The unchecked proposal never reached the app.'
                      : msg}
                </p>
              </div>
              {event && <time dateTime={event.at}>{new Date(event.at).toLocaleTimeString()}</time>}
            </li>
          )
        })}
      </ol>
    </section>
  )
}
function Context({ src, pair, pool }: { src: Source; pair?: AgentPair; pool: string }) {
  return (
    <aside className="srContext">
      <h2>Run scope</h2>
      <dl>
        <dt>Source</dt>
        <dd>
          <a
            href={'https://github.com/' + src.repo + '/tree/' + src.revision}
            target="_blank"
            rel="noreferrer"
          >
            {src.repo}
          </a>
        </dd>
        <dt>Revision</dt>
        <dd>
          <GitBranch size={14} /> <code>{src.revision.slice(0, 12)}</code>
        </dd>
        <dt>Workspace</dt>
        <dd>{pool}</dd>
        <dt>Allowed change</dt>
        <dd>
          <code>{src.path}</code>
        </dd>
        <dt>Limits</dt>
        <dd>1 patch · up to 7 CLI calls · 15 minutes</dd>
      </dl>
      <AgentBinding pair={pair} pinned />
      <p>
        Only public app code and synthetic browser observations go to the assigned CLIs. Builds run
        locally. No checkout submission or GitHub writes.
      </p>
    </aside>
  )
}
export function ShopCreate({ offer, currentPair, pools, link, busy, api, onText }: CreateProps) {
  const linked = pools.find((p) => p.id === 'linux' && p.status.toLowerCase() !== 'unlinked')
  const pool = linked?.status.toLowerCase() === 'ready' ? linked : undefined
  const [working, setWorking] = useState(false),
    [error, setError] = useState('')
  const keys = useRef(new Map<number, string>())
  const create = async () => {
    if (!pool || working || busy || !offer.available) return
    setWorking(true)
    setError('')
    try {
      const key =
        keys.current.get(pool.generation) ?? 'relay.ui1:atlas:owner:' + crypto.randomUUID()
      keys.current.set(pool.generation, key)
      const saved = await api<{ id: string }>(
        '/api/workstreams',
        'POST',
        {
          blueprint: 'github_app',
          field_id: 'shopAuto',
          brief: offer.snapshot.request,
          source_ref: offer.source_ref,
          pool_id: 'linux',
          pool_generation: pool.generation,
          examples: [],
          repair: false,
        },
        key,
      )
      location.hash = '/tasks/' + saved.id
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Task creation could not be confirmed.')
    } finally {
      setWorking(false)
    }
  }
  return (
    <section className="gfPage srPage">
      <Trail items={[{ label: 'Projects', href: '#/projects' }, { label: 'New GitHub task' }]} />
      <div className="gfHead">
        <div>
          <h1>Check repeated cart additions</h1>
          <Badge>Shopfront · Next.js</Badge>
          <p>{offer.snapshot.request}</p>
        </div>
      </div>
      <div className="srDecision">
        <div>
          <strong>
            {!offer.available
              ? 'One-use authorization unavailable'
              : pool
                ? 'Ready to review the plan'
                : linked
                  ? 'Reconnect Atlas Linux'
                  : 'Connect Atlas Linux'}
          </strong>
          <p>
            {!offer.available
              ? 'This launcher allows one run. Open Tasks to check an existing run.'
              : pool
                ? 'Creating this task makes no agent calls. Review the exact plan before starting.'
                : linked
                  ? 'Compute is ' +
                    linked.status +
                    '. Reconnect in Compute, then return here to review the new grant.'
                  : 'Choose Atlas Linux to reserve local scheduling capacity. The pool is simulated. Chrome and the agent sessions are real.'}
          </p>
        </div>
        {pool ? (
          <Button variant="default" disabled={working || busy || !offer.available} onClick={create}>
            Create task
            <ArrowRight />
          </Button>
        ) : linked ? (
          <Button variant="default" asChild>
            <a href="#/compute">Manage connection</a>
          </Button>
        ) : (
          <Button variant="default" disabled={busy || !offer.available} onClick={link}>
            Connect compute
          </Button>
        )}
      </div>
      {error && (
        <p role="alert" className="gfError">
          {error}
        </p>
      )}
      <div className="srLayout">
        <Schedule />
        <Context
          src={offer.snapshot}
          pair={currentPair}
          pool={pool ? pool.name + ' · generation ' + pool.generation : 'Local allocation required'}
        />
      </div>
      <Button variant="link" onClick={onText}>
        Open the standard catalog
      </Button>
    </section>
  )
}
export function ShopRun({
  v,
  owner,
  grant,
  ready,
  busy,
  error,
  conflict,
  id,
  history,
  action,
  download,
}: RunProps) {
  const permit = useRef<HTMLInputElement>(null)
  const [entered, setEntered] = useState(false)
  const src = v.snapshot as unknown as Source
  const waiting = v.stage === 'approved'
  const held = v.stage === 'held'
  const blocked = busy || !owner || !grant
  const log = (
    <>
      <Schedule v={v} />
      {history}
    </>
  )
  if (v.report)
    return (
      <>
        {conflict}
        <ShopReview
          {...{ v, owner, grant, ready, busy, error, id, action, download }}
          history={log}
          armed={false}
        />
      </>
    )
  const label = held
    ? 'Manual review'
    : v.stage === 'review'
      ? 'Plan review'
      : waiting
        ? 'Approved · Not started'
        : v.stage === 'queued'
          ? 'Queued'
          : v.stage === 'running'
            ? 'In progress'
            : 'Unavailable'
  return (
    <section className="gfPage srPage">
      <Trail
        items={[
          { label: 'Tasks', href: '#/tasks' },
          { label: 'Shopfront' },
          { label: 'Plan v' + v.number },
        ]}
      />
      <div className="gfHead">
        <div>
          <h1>Check repeated cart additions</h1>
          <Badge variant={held ? 'danger' : 'info'}>{label}</Badge>
          <p>{src.request}</p>
        </div>
      </div>
      {conflict}
      {error && (
        <p role="alert" className="gfError">
          {error}
        </p>
      )}
      <div className="srDecision" aria-live="polite">
        <div>
          <strong>
            {held
              ? 'Stopped before approval'
              : waiting
                ? 'Authorize one unattended run'
                : v.stage === 'review'
                  ? 'Review this plan'
                  : v.run_id
                    ? 'Relay is handling the run'
                    : 'Check this task'}
          </strong>
          <p>
            {held
              ? 'No automatic retry. Inspect the last recorded step before deciding what to do.'
              : !owner
                ? 'Only the workspace owner can decide.'
                : !grant
                  ? 'The original compute grant is unavailable.'
                  : waiting
                    ? 'Enter the one-time code from the private launcher. You can close this tab after starting.'
                    : v.stage === 'review'
                      ? 'The coding agent can edit only the quantity check and feedback. You decide whether to accept the final patch.'
                      : 'You can return from Tasks. No patch will be approved automatically.'}
          </p>
          {v.run_id && <code>{v.run_id}</code>}
        </div>
        {v.stage === 'review' && (
          <Button variant="default" disabled={blocked} onClick={() => action('approve')}>
            <ShieldCheck />
            Approve plan
          </Button>
        )}
        {waiting && owner && (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              if (blocked || !entered || !permit.current) return
              const code = permit.current.value.trim()
              permit.current.value = ''
              setEntered(false)
              action('run', {}, code)
            }}
          >
            <Input
              ref={permit}
              aria-label="One-time approval code"
              type="password"
              autoComplete="off"
              placeholder="One-time approval code"
              maxLength={96}
              onChange={(e) => setEntered(e.target.value.trim().length >= 32)}
            />
            <Button variant="default" type="submit" disabled={blocked || !entered}>
              <ScanLine />
              Start unattended run
            </Button>
          </form>
        )}
      </div>
      <div className="srLayout">
        <Schedule v={v} />
        <Context src={src} pair={v.agents} pool={'Atlas Linux · generation ' + v.pool_generation} />
      </div>
      <details>
        <summary>Execution history</summary>
        {history}
      </details>
    </section>
  )
}
