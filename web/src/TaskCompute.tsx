import { ArrowRight, Cpu, RefreshCw } from 'lucide-react'
import { Badge } from './components/ui/badge'
import { Button } from './components/ui/button'
import type { BriefOffer } from './BriefTask'
import type { Version } from './Workstream'
import './taskCompute.css'

export type TargetPin =
  | { kind: 'local' }
  | {
      kind: 'virtax'
      pool: string
      generation: number
      worker: string
      grant: string
      image: string
      allocation: string
    }

const blocked = {
  'owner-required': [
    'Owner required',
    'Ask the Atlas owner to authorize a worker in a private task session.',
  ],
  unconfigured: [
    'Setup required',
    'Connect an existing Virtax worker to build a public Next.js project and run browser checks.',
  ],
  unsupported: [
    'Incompatible',
    'Check the SDK version, offline image, slot labels, placement and isolated boot disks.',
  ],
  revoked: [
    'Permission revoked',
    'Ask the owner for a new grant. The previous approval cannot be reused.',
  ],
  disconnected: [
    'Disconnected',
    'Reconnect the private controller and check the same allocation again.',
  ],
  busy: [
    'Capacity unavailable',
    'Wait for all assigned guests to be available. This check does not queue a run.',
  ],
  error: ['Status unavailable', 'Refresh the connection before continuing.'],
} as const
export type TargetOffer = { state: keyof typeof blocked | 'ready' | 'local'; pin: TargetPin | null }

export function sameTarget(a?: TargetPin, offer?: TargetOffer) {
  const b = offer?.pin
  if (!a || !b) return false
  if (a.kind === 'local') return b.kind === 'local' && offer?.state === 'local'
  return (
    offer?.state === 'ready' &&
    b.kind === 'virtax' &&
    a.pool === b.pool &&
    a.generation === b.generation &&
    a.worker === b.worker &&
    a.grant === b.grant &&
    a.allocation === b.allocation &&
    a.image === b.image
  )
}

export function placement(pin?: TargetPin) {
  return pin?.kind === 'virtax'
    ? pin.pool + ' / ' + pin.worker + ' · generation ' + pin.generation
    : 'Local development'
}

export function TaskCompute({
  session,
  owner,
  detail = false,
  retry,
  error,
}: {
  session?: BriefOffer
  owner: boolean
  detail?: boolean
  retry?: () => void
  error?: boolean
}) {
  const offer = session?.target
  const state = !owner ? 'owner-required' : error ? 'error' : (offer?.state ?? 'unconfigured')
  const pin = offer?.pin
  const available = !!pin && sameTarget(pin, offer) && owner && !error
  const local = available && pin?.kind === 'local'
  const bound = session?.started && owner
  const canCreate = available && session?.available && !bound
  const [label, reason] =
    state === 'ready' || state === 'local' ? blocked.error : (blocked[state] ?? blocked.error)
  return (
    <section
      className="tcPanel"
      aria-label="GitHub task compute"
      id={detail ? 'task-compute' : undefined}
    >
      <div className="tcTop">
        <div className="tcLead">
          <Cpu size={16} aria-hidden /> {local ? 'Local development' : 'Virtax'} <span>/</span>{' '}
          GitHub tasks
        </div>
        <Badge variant={!available ? 'warning' : canCreate && !local ? 'positive' : 'neutral'}>
          {!available
            ? label
            : bound
              ? 'Session assigned'
              : !session?.available
                ? 'Session expired'
                : local
                  ? 'Local only'
                  : 'Pool ready'}
        </Badge>
      </div>
      <div className="tcBody">
        <div>
          <h2>
            {detail
              ? 'Static Next.js worker'
              : bound
                ? 'Continue your GitHub task'
                : available
                  ? 'Start a GitHub task'
                  : 'Set up GitHub tasks'}
          </h2>
          <p>
            {!available
              ? reason
              : bound
                ? 'Your one-run session is bound to a task. Open Tasks to check its progress.'
                : !session?.available
                  ? 'Start a fresh private session to review another repository.'
                  : local
                    ? 'Builds and Chrome checks run on this computer. This session cannot use a GitHub App grant.'
                    : 'The original and each proposed change run in separate Virtax guests. Review the plan before any build.'}
          </p>
          {available && pin?.kind === 'virtax' && (
            <p className="tcPin">
              {placement(pin)} · image <code>{pin.image.slice(0, 12)}</code>
            </p>
          )}
        </div>
        <div className="tcButtons">
          {detail && retry && (
            <Button size="sm" variant="outline" onClick={retry}>
              <RefreshCw size={14} />
              Check again
            </Button>
          )}
          {bound || canCreate ? (
            <Button variant="default" asChild>
              <a href={bound ? '#/tasks' : '#/projects/catalog'}>
                {bound ? 'Review tasks' : 'New GitHub task'}
                <ArrowRight size={15} />
              </a>
            </Button>
          ) : (
            !detail &&
            owner && (
              <Button variant="outline" asChild>
                <a href="#/compute/virtax">
                  Set up Virtax
                  <ArrowRight size={15} />
                </a>
              </Button>
            )
          )}
        </div>
      </div>
      {detail && owner && !local && (
        <ol className="tcGuide">
          <li>
            <b>Prepare the worker</b>Use Virtax 0.1.25 and three disposable guests with the offline
            build kit and Chrome. No guest network access.
          </li>
          <li>
            <b>Authorize one pool</b>Have your operator bind the worker and current grant to a
            private session. Relay never provisions machines.
          </li>
          <li>
            <b>Choose a workflow</b>Save a Next.js version in <a href="#/blueprints">Blueprints</a>.
            Use Atlas Linux for the simulated scheduling slot.
          </li>
        </ol>
      )}
      <div className="tcFoot">
        {local ? 'Explicit development session' : 'No local fallback'} ·{' '}
        {detail
          ? 'Sample pools and archived runs grant no access to these guests.'
          : 'Agent CLIs and approvals stay on the controller.'}
      </div>
    </section>
  )
}

export function TargetHistory({ v, current }: { v: Version; current?: TargetOffer }) {
  const pin = v.target
  if (!pin) return null
  const receipts = v.events.filter((e) => e.kind === 'guest_verified')
  return (
    <section className="tcRecord" aria-label="Pinned compute">
      <div>
        <strong>
          {pin.kind === 'virtax' ? 'Virtax · ' : ''}
          {placement(pin)}
        </strong>
        {pin.kind === 'virtax' && (
          <span>Build and Chrome in guest · Agent CLIs and file isolation check on controller</span>
        )}
      </div>
      {!v.selection && !sameTarget(pin, current) && (
        <p role="status">
          The approved compute binding is unavailable or has changed.{' '}
          <a href="#/compute">Check compute</a> before continuing.
        </p>
      )}
      {pin.kind === 'virtax' && (
        <details>
          <summary>
            Guest evidence · {receipts.length} verified {receipts.length === 1 ? 'stage' : 'stages'}
          </summary>
          <p>
            Image <code>{pin.image}</code> · Allocation <code>{pin.allocation}</code>
          </p>
          {v.events
            .filter((e) => e.kind === 'guest_intent')
            .map((e) => {
              const done = receipts.find((r) => r.step === e.step && r.nonce === e.nonce)
              return (
                <p key={e.nonce}>
                  <b>{e.step}</b> ·{' '}
                  {done
                    ? (done.screens?.length ?? 0) + ' browser frames · clean exit'
                    : 'Requested · no verified reply'}
                </p>
              )
            })}
          <p>Each stage uses a separate guest. No Point restore or migration is implied.</p>
        </details>
      )}
    </section>
  )
}
