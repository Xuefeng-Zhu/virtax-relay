import { useState } from 'react'
import {
  ArrowDown,
  ArrowUp,
  Check,
  Copy,
  FlaskConical,
  Terminal,
  Bot,
  ChevronRight,
} from 'lucide-react'
import { Button } from './components/ui/button'
import { Badge } from './components/ui/badge'
import type { Version } from './Workstream'
import { readCSV as amount } from './orderEvidence'
import './agentOrders.css'

const names: Record<string, string> = {
  id: 'Order ID',
  customer: 'Customer',
  city: 'City',
  status: 'Status',
  total: 'Total',
  items: 'Items',
}
const columnsText = (columns: string[]) => columns.map((k) => names[k]).join(', ')
export const initialFields = ['id', 'total', 'customer', 'city']
export const exampleBrief =
  'For shipment reconciliation, export every matching order from any page. Put the order ID and total first, followed by the customer and city.'
export const probes: Record<string, string> = {
  'pending-2': 'Pending · Page 2',
  'all-2': 'All orders · Page 2',
  'all-3': 'All orders · Page 3',
}

type PlanProps = {
  brief: string
  columns: string[]
  onBrief?: (s: string) => void
  onColumns?: (s: string[]) => void
}
export function AgentPlan({ brief, columns, onBrief, onColumns }: PlanProps) {
  const move = (at: number, by: number) => {
    const ordered = [...columns]
    ordered.splice(at + by, 0, ...ordered.splice(at, 1))
    onColumns?.(ordered)
  }
  return (
    <div className="ordPlan aoPlan">
      {onBrief ? (
        <>
          <h2>
            <label htmlFor="agent-request">What needs to change?</label>
          </h2>
          <p>
            Describe the export in one line. Both agents see this text. Use synthetic data only.
          </p>
          <textarea
            id="agent-request"
            required
            minLength={12}
            maxLength={260}
            rows={4}
            value={brief}
            onChange={(e) => onBrief(e.target.value)}
          />
          <h2>Required CSV columns</h2>
          <p>Choose at least three. Order ID stays first and Total is required.</p>
          <div className="aoOptions">
            {Object.entries(names).map(([key, label]) => {
              const selected = columns.includes(key)
              return (
                <Button
                  key={key}
                  size="sm"
                  aria-pressed={selected}
                  disabled={['id', 'total'].includes(key)}
                  onClick={() =>
                    onColumns?.(selected ? columns.filter((c) => c !== key) : [...columns, key])
                  }
                >
                  {selected && <Check size={13} />} {label}
                </Button>
              )
            })}
          </div>
          <ol className="aoSequence" aria-label="Column order">
            {columns.map((key, i) => (
              <li key={key}>
                <span>{i + 1}</span>
                <strong>{names[key]}</strong>
                {i > 0 && (
                  <>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label={'Move ' + names[key] + ' up'}
                      disabled={i === 1}
                      onClick={() => move(i, -1)}
                    >
                      <ArrowUp size={14} />
                    </Button>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label={'Move ' + names[key] + ' down'}
                      disabled={i === columns.length - 1}
                      onClick={() => move(i, 1)}
                    >
                      <ArrowDown size={14} />
                    </Button>
                  </>
                )}
              </li>
            ))}
          </ol>
        </>
      ) : (
        <>
          <h2>Request</h2>
          <p>{brief}</p>
        </>
      )}
      <div className="aoContract">
        <strong>All matching rows · Any page</strong>
        <code>{columnsText(columns)}</code>
      </div>
      <h2>Acceptance plan</h2>
      <p>
        Check all three shipments from either page. Verify totals
        {columns.includes('customer') ? ' and quoted customer names' : ''}, headers for empty
        exports and viewer restrictions.
      </p>
      <p className="ordFine">
        QA chooses one extra scenario and reviews the CSVs downloaded by Chrome. Relay checks each
        row independently. Only the export rules and column order shown here are tested.
      </p>
    </div>
  )
}
export function TerminalGate({ id, v, armed }: { id: string; v: Version; armed: boolean }) {
  const [copied, setCopied] = useState(false)
  const command = 'authorize ' + id + ' ' + v.digest
  return (
    <div className="aoGate">
      <div>
        <Terminal size={16} />
        <strong>
          {armed ? 'Terminal approval received' : 'Authorize this plan in your Relay terminal'}
        </strong>
      </div>
      {armed ? (
        <p>Ready for one run. Up to six agent sessions. Approval expires after five minutes.</p>
      ) : (
        <>
          <p>
            {v.blueprint === 'github_app'
              ? 'Paste this line into the app broker. Verify the commit, requirement and acceptance rules, then type CONFIRM APP.'
              : v.blueprint === 'github_form'
                ? 'Paste this line into the form broker. Check the public field, request and examples, then type CONFIRM PUBLIC.'
                : 'Paste this line into the running order broker. Review the request and confirm synthetic inputs there. Restart the broker before authorizing another run.'}
          </p>
          <div>
            <code>{command}</code>
            <Button
              size="sm"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(command)
                  setCopied(true)
                } catch {
                  setCopied(false)
                }
              }}
            >
              {copied ? <Check /> : <Copy />}
              {copied ? 'Copied' : 'Copy'}
            </Button>
          </div>
        </>
      )}
    </div>
  )
}

export function AgentTrail({ v }: { v: Version }) {
  const steps = v.events.filter(
    (e) =>
      e.step &&
      ['agent_intent', 'agent_result', 'browser_result', 'qa_intent', 'qa_result'].includes(e.kind),
  )
  const qa = steps.find((e) => e.kind === 'agent_result' && e.step === 'QA')
  const final = v.stage === 'tested' || v.stage === 'selected' || v.stage === 'blocked'
  const arm = v.stage === 'running'
  const callCount = steps.filter((e) => e.kind === 'agent_result' || e.kind === 'qa_result').length
  return (
    <section className="aoTrail" aria-label="Agent activity">
      <div className="ordTop">
        <h2>Agent activity</h2>
        <Badge>
          {callCount} {callCount === 1 ? 'session' : 'sessions'} returned · 6 max
        </Badge>
      </div>
      <ol>
        {steps.length === 0 && <li>Waiting for execution</li>}
        {steps.map((event, i) => {
          const key = event.step!
          const intent = event.kind === 'agent_intent'
          const browser = event.kind === 'browser_result'
          const observed = typeof event.attempt === 'object' ? event.attempt : undefined
          const totals = amount(observed?.samples?.shipped)
          const reviewer = event.kind === 'qa_intent' || event.kind === 'qa_result'
          const returned = steps.some((e) => e.step === key && e.kind === 'agent_result')
          const verdict = event.verdict
          const title = reviewer
            ? 'QA review · ' + key
            : browser
              ? key === 'A1'
                ? 'Browser · Existing exporter'
                : 'Browser · ' + key
              : key === 'QA'
                ? 'QA agent'
                : key === 'B1'
                  ? 'Coding agent'
                  : 'Repair agent'
          const text = reviewer
            ? verdict
              ? verdict.decision === 'pass'
                ? 'Passed · All shipments accounted for'
                : 'Repair requested' +
                  (verdict.missing_ids.length
                    ? ' · Missing ' + verdict.missing_ids.map((i) => '#' + i).join(', ')
                    : '') +
                  ' · $' +
                  (verdict.shortfall_cents / 100).toFixed(2) +
                  ' short'
              : 'Reconcile downloaded CSVs with the order ledger'
            : browser && observed
              ? observed.checks.filter((r) => r.passed).length +
                '/' +
                observed.checks.length +
                ' checks passed' +
                (totals ? ' · ' + totals.n + ' shipped orders · ' + totals.total : '')
              : intent
                ? key === 'QA'
                  ? 'Plan an extra journey'
                  : (returned ? 'Received ' : 'Prepared ') +
                    (event.feedback?.length ?? 0) +
                    ' QA findings'
                : key === 'QA'
                  ? probes[qa?.probe ?? ''] || 'Browser plan ready'
                  : 'Exporter written'
          return (
            <li key={i}>
              {browser ? (
                <FlaskConical size={15} />
              ) : intent ? (
                <ChevronRight size={15} />
              ) : (
                <Bot size={15} />
              )}
              <div>
                <strong>{title}</strong>
                <span className={browser && !observed?.passed ? 'ordBad' : ''}>{text}</span>
                {!!event.feedback?.length && (
                  <details>
                    <summary>
                      {returned
                        ? 'View feedback sent to the coding agent'
                        : 'View prepared feedback'}
                    </summary>
                    {event.feedback.map((f, j) => (
                      <p key={j}>
                        <b>{f.input}</b> · Expected {String(f.expected)} · Received{' '}
                        {String(f.after)}
                      </p>
                    ))}
                  </details>
                )}
                {event.meta && (
                  <small>
                    {event.meta.model} · {(event.meta.elapsed_ms / 1000).toFixed(1)} s ·{' '}
                    {event.meta.usage.total_tokens?.toLocaleString()} tokens · {'$'}
                    {event.meta.cost_usd} reported
                  </small>
                )}
              </div>
              <time>{new Date(event.at).toLocaleTimeString()}</time>
            </li>
          )
        })}
      </ol>
      {!final && arm && <p role="status">In progress · The next observation will appear here.</p>}
    </section>
  )
}

export function ShipmentImpact({ v }: { v: Version }) {
  const first = v.report?.reviews?.[0]?.verdict
  const last = v.report?.reviews?.at(-1)?.verdict
  return (
    <section className="aoImpact" aria-label="Shipment comparison">
      {first && last && (
        <div>
          <span>QA · Shipment shortfall</span>
          <b>
            {'$' + (first.shortfall_cents / 100).toFixed(2)} →{' '}
            {'$' + (last.shortfall_cents / 100).toFixed(2)}
          </b>
        </div>
      )}
      <div>
        <span>Approved columns</span>
        <strong>{columnsText(v.columns ?? [])}</strong>
      </div>
    </section>
  )
}
