import { Check, CornerDownRight, MessageCircleQuestion } from 'lucide-react'
import type { Version } from './Workstream'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import './taskPlan.css'

export type Scope = 'matching' | 'page'
export type Answer = { answer: Scope | null; note: string; consistent: boolean }
export type Guidance = Answer & {
  question: string
  author: string
  criteria: Record<string, string[]>
}

export function TaskProgress({
  v,
  editing,
  compact,
}: {
  v?: Version
  editing?: boolean
  compact?: boolean
}) {
  const reviewing = !!v?.report || v?.stage === 'tested' || v?.stage === 'selected'
  const phase =
    !v || editing
      ? 0
      : reviewing || (v.stage === 'running' && v.spent > 0) || v.execution?.stage === 'verifying'
        ? 2
        : ['running', 'queued', 'held'].includes(v.stage)
          ? 1
          : 0
  const note =
    !v || editing
      ? 'Draft'
      : v.guidance?.answer === null
        ? 'Question'
        : (
            {
              review: 'Approval',
              approved: 'Run when ready',
              queued: 'Queued',
              running: 'Running',
              tested: 'Compare',
              blocked: 'Revise',
              held: 'Held',
              selected: 'Export',
              superseded: 'Archived',
            } as const
          )[v.stage]
  return (
    <ol className={'taskPhases' + (compact ? ' short' : '')} aria-label="Task progress">
      {['Plan', 'Implement', 'Verify'].map((name, i) => (
        <li key={name} aria-current={phase === i ? 'step' : undefined} data-complete={i < phase}>
          <span>{i < phase ? <Check size={12} aria-label="Complete" /> : i + 1}</span>
          {name}
          {phase === i && <small>{note}</small>}
        </li>
      ))}
    </ol>
  )
}

export const scopeText = (scope?: Scope | null) =>
  scope === 'page'
    ? 'Current page only'
    : scope === 'matching'
      ? 'All matching orders'
      : 'Awaiting answer'
export const consistentText = 'Require byte-identical downloads from both pages'
const question = 'Which shipped orders should the CSV include?'

export function Clarify({
  answer,
  change,
  revision,
}: {
  answer: Answer
  change: (a: Answer) => void
  revision: boolean
}) {
  return (
    <div className="taskQuestion">
      <label className="taskChoice">
        <input
          type="radio"
          name="scope"
          checked={answer.answer === null}
          onChange={() => change({ ...answer, answer: null, consistent: false })}
        />
        <span>
          <strong>Decide later</strong>
          <small>Keep this question open. Approval and execution stay locked.</small>
        </span>
      </label>
      {answer.answer === 'matching' && (
        <label className="taskChoice">
          <input
            type="checkbox"
            checked={answer.consistent}
            onChange={(e) => change({ ...answer, consistent: e.target.checked })}
          />
          <span>
            {consistentText}
            <small>
              Adds one file comparison to the 6 browser checks. Column order and formatting must
              match.
            </small>
          </span>
        </label>
      )}
      {revision && (
        <label className="taskReason">
          Reason for the change
          <Input
            maxLength={200}
            value={answer.note}
            placeholder="What should this version address?"
            onChange={(e) => change({ ...answer, note: e.target.value })}
          />
        </label>
      )}
    </div>
  )
}

export function PlanChanges({
  v,
  previous,
  inspect,
}: {
  v: Version
  previous?: Version
  inspect?: (key: string) => void
}) {
  const g = v.guidance
  const changes: { label: string; text: string }[] = []
  if (previous) {
    function compare(label: string, before?: string, after?: string) {
      if (before === after) return
      changes.push({
        label: !before ? 'Added' : !after ? 'Removed' : 'Changed',
        text: label + ' · ' + [before, after].filter(Boolean).join(' → '),
      })
    }
    const scope = (ver: Version) => scopeText(ver.guidance ? ver.guidance.answer : ver.scope)
    if (v.scope) compare('CSV scope', scope(previous), scope(v))
    const bytes = (ver: Version) => (ver.guidance?.consistent ? consistentText : undefined)
    compare('Check', bytes(previous), bytes(v))
    compare('Requirement', previous.requirement ?? previous.request, v.requirement ?? v.request)
    compare('Request', previous.brief, v.brief)
    compare('Columns', previous.columns?.join(', '), v.columns?.join(', '))
    compare(
      'Pool',
      previous.pool_id + ' · gen ' + previous.pool_generation,
      v.pool_id + ' · gen ' + v.pool_generation,
    )
    compare(
      'Repair',
      previous.repair ? 'One attempt' : 'Disabled',
      v.repair ? 'One attempt' : 'Disabled',
    )
    for (const key of new Set([...previous.examples, ...v.examples].map((ex) => ex.input))) {
      const value = (ver: Version) =>
        ver.examples.find((ex) => ex.input === key)?.expected?.toString()
      compare(key, value(previous), value(v))
    }
  }
  if (!g && !previous) return null
  return (
    <section className="taskTrace" aria-label="Plan decisions">
      {g && (
        <>
          <h3>
            <MessageCircleQuestion size={16} />
            {g.question || question}
          </h3>
          <p>
            <CornerDownRight size={15} />
            <strong>{scopeText(g.answer)}</strong> · {g.author} · v{v.number}
          </p>
          {g.note && <blockquote>{g.note}</blockquote>}
          {g.consistent && (!previous || previous.guidance?.consistent) && (
            <p>{consistentText} · 6 browser checks + 1 derived file comparison.</p>
          )}
          {inspect && (
            <div className="traceLinks">
              {Object.keys(g.criteria ?? {}).map((k) => (
                <Button
                  key={k}
                  size="sm"
                  variant="link"
                  onClick={() => inspect(k === 'consistency' ? k : g.criteria[k]?.[0])}
                >
                  {
                    {
                      export: 'Export scope',
                      format: 'CSV format',
                      empty: 'Empty result',
                      access: 'Access',
                      list: 'Order list',
                      consistency: 'File equality',
                    }[k]
                  }{' '}
                  ↗
                </Button>
              ))}
              <Button variant="link" size="sm" onClick={() => inspect('pagination')}>
                Page 2 ↗
              </Button>
            </div>
          )}
        </>
      )}
      {previous && (
        <div className="taskDelta">
          <h3>
            Changes from v{previous.number} to v{v.number}
          </h3>
          {changes.length ? (
            changes.map(({ label, text }, i) => (
              <p key={i}>
                <b data-kind={label}>{label}</b>
                {text}
              </p>
            ))
          ) : (
            <p>Checks and grant unchanged. Approval is specific to this version.</p>
          )}
        </div>
      )}
    </section>
  )
}
