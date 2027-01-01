import { Hint } from './components/ui/tooltip'
import { Badge } from './components/ui/badge'
import { statusTone } from './status'
import './pathView.css'
export type PathVersion = {
  blueprint?: string
  field_id?: string
  tasks: Record<string, string[]>
  repair: boolean
  stage: string
  approved_by: string | null
  run_id: string | null
  spent: number
  budget: number
  selection: { branch: string; sha256: string } | null
  report: {
    branches: { name: string; attempts: { passed: boolean; checks: { passed: boolean }[] }[] }[]
  } | null
}

type Status = 'pass' | 'failed' | 'queued' | 'waiting' | 'skipped' | 'blocked'
export function PathView({ v }: { v: PathVersion }) {
  const live =
    v.blueprint === 'orders_live' || v.blueprint === 'github_form' || v.blueprint === 'github_app'
  const branches = v.report?.branches ?? []
  const attemptsOf = (n: string) => {
    const attempt = branches.find((b) => b.name === n[0])?.attempts[Number(n[1]) - 1]
    return attempt ? [attempt] : []
  }
  const checksOf = (n: string) => attemptsOf(n).reduce((m, a) => m + a.checks.length, 0)
  const passedOf = (n: string) =>
    attemptsOf(n).reduce((m, a) => m + a.checks.filter((c) => c.passed).length, 0)
  const statusOf = (n: string): Status => {
    const at = attemptsOf(n)
    if (at.length) return at.every((a) => a.passed) ? 'pass' : 'failed'
    if (
      (n === 'review' && v.approved_by) ||
      (n === 'prepare' && v.report) ||
      ((n === 'select' || n === 'draft') && v.selection)
    )
      return 'pass'
    if (n === 'B2' && v.report) return 'skipped'
    if (v.stage === 'held' || v.stage === 'blocked') return 'blocked'
    if (n === 'prepare' && v.stage === 'queued') return 'queued'
    return 'waiting'
  }
  const hasB2 = Array.isArray(v.tasks.B2)
  const skipped = !!v.report && v.repair && !attemptsOf('B2').length
  const node = (n: string, label: string) => {
    const st = statusOf(n),
      total = checksOf(n)
    const deps =
      live && n === 'B1'
        ? v.blueprint === 'github_form' || v.blueprint === 'github_app'
          ? v.field_id === 'completedPage'
            ? 'Original app inspected in Chrome'
            : 'baseline QA complete (examples withheld)'
          : 'browser findings from A1'
        : live && n === 'B2'
          ? 'a failed first patch'
          : live && n === 'select'
            ? 'a passing patch and independent QA verdict'
            : (v.tasks[n] ?? []).join(', ') || 'none'
    return (
      <Hint key={n} label={deps === 'none' ? 'First step' : `Requires ${deps}`}>
        <div
          className={`wsPath-node wsPath-${st}`}
          tabIndex={0}
          role="group"
          aria-label={label}
          aria-description={deps === 'none' ? 'First step' : 'Requires ' + deps}
        >
          <span className="wsPath-label">{label}</span>
          <Badge variant={st === 'pass' ? 'positive' : statusTone(st)} className="wsPath-status">
            {st === 'pass'
              ? n === 'draft'
                ? 'ready'
                : n === 'select'
                  ? 'selected'
                  : n === 'review'
                    ? 'approved'
                    : 'passed'
              : st === 'waiting' && n === 'select' && v.report
                ? 'pending'
                : st}
          </Badge>
          {total > 0 && (
            <span className="wsPath-checks">
              {passedOf(n)}/{total} checks
            </span>
          )}
        </div>
      </Hint>
    )
  }
  const link = <span className="wsPath-link" aria-hidden="true" />
  return (
    <section className="wsPath" aria-label="Execution path">
      <div className="wsPath-head">
        <h2>Execution path</h2>
        <span className="wsPath-count">
          {v.spent} / {v.budget} evaluations
        </span>
      </div>
      <div className="wsPath-meta">
        <span>{v.stage}</span>
        {v.run_id && <span>Run {v.run_id.slice(0, 11)}</span>}
        {v.approved_by && (
          <span>
            {live ? 'Plan approved by' : 'Approved by'} {v.approved_by}
          </span>
        )}
      </div>
      <div className="wsPath-dag">
        {node('review', 'Review')}
        {link}
        {node('prepare', 'Workspace')}
        {link}
        {live ? (
          <>
            {node('A1', 'A1 · Original')}
            {link}
            {node('B1', 'B1 · Patch')}
            {hasB2 && (
              <>
                {link}
                {node('B2', 'B2 · Repair')}
              </>
            )}
          </>
        ) : (
          <div className="wsPath-lanes">
            <div className="wsPath-lane">{node('A1', 'A1')}</div>
            <div className="wsPath-lane">
              {node('B1', 'B1')}
              {hasB2 && (
                <>
                  {link}
                  {node('B2', 'B2')}
                </>
              )}
            </div>
          </div>
        )}
        {link}
        {node('select', 'Selection')}
        {link}
        {node('draft', 'Draft')}
      </div>
      {skipped && (
        <p className="wsPath-note">
          {live
            ? 'The first patch passed browser and QA review. No second edit was needed.'
            : 'The failed cases differed from the recorded feedback. B2 was skipped.'}
        </p>
      )}
      {v.selection && (
        <p className="wsPath-sel">
          Selected <b>{v.selection.branch}</b> · sha256 {v.selection.sha256.slice(0, 12)}…
        </p>
      )}
    </section>
  )
}
