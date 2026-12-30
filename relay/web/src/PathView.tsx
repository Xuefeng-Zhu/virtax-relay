import { Badge } from './components/ui/badge'
import { statusTone } from './status'
export type PathVersion = {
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

type Status = 'pass' | 'failed' | 'queued' | 'skipped' | 'blocked'
const CSS = `
.wsPath{background:#0e1a2b;color:#e8eef7;border:1px solid #2b3c58;border-radius:10px;padding:10px 12px;font:12px/1.45 ui-sans-serif,system-ui,sans-serif;width:100%;margin:14px 0}
.wsPath *{box-sizing:border-box}
.wsPath-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}
.wsPath-head h2{margin:0;font-size:13px;font-weight:600;color:#f4f8fd}
.wsPath-count{color:#ffb454;font-weight:600;font-variant-numeric:tabular-nums}
.wsPath-meta{margin:2px 0 8px;color:#9fb0c9;font-size:11px;display:flex;gap:10px;flex-wrap:wrap}
.wsPath-dag{display:flex;align-items:center}
.wsPath-node{flex:1;border:1px solid #33465f;border-radius:7px;padding:4px 8px;background:#132238;display:flex;flex-direction:column;gap:1px}
.wsPath-label{font-weight:600;white-space:normal}
.wsPath-status{font-size:10px;text-transform:uppercase;letter-spacing:.05em}
.wsPath-checks{font-size:10px;color:#9fb0c9;font-variant-numeric:tabular-nums}
.wsPath-pass{border-color:#3fb950} .wsPath-pass .wsPath-status{color:#7ee2a8}
.wsPath-failed{border-color:#f0a58f} .wsPath-failed .wsPath-status{color:#ffc9b8}
.wsPath-queued .wsPath-status{color:#8fa3bf}
.wsPath-link{flex:0 0 14px;height:2px;background:#3d5178;align-self:center}
.wsPath-lanes{flex:2;display:flex;flex-direction:column;gap:4px;padding:0 8px;border-left:2px solid #3d5178;border-right:2px solid #3d5178}
.wsPath-lane{display:flex;align-items:center} .wsPath-lane .wsPath-link{flex:0 0 10px}
.wsPath-note,.wsPath-sel{margin:8px 0 0;font-size:11px;border-top:1px solid #2b3c58;padding-top:6px}
.wsPath-note{color:#ffc9b8} .wsPath-sel{color:#9fb0c9;word-break:break-all} .wsPath-sel b{color:#ffb454}
@media (max-width:820px){
.wsPath-dag{flex-direction:column;align-items:stretch}
.wsPath-link{flex:0 0 auto;width:2px;height:12px;align-self:center}
.wsPath-lanes{border:none;border-top:2px solid #3d5178;border-bottom:2px solid #3d5178;padding:6px 0}
.wsPath-lane{flex-direction:column;align-items:stretch} .wsPath-lane .wsPath-link{width:2px;height:10px;flex:0 0 auto}
.wsPath-node{width:100%} .wsPath-label{white-space:normal}
}`

export function PathView({ v }: { v: PathVersion }) {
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
    return 'queued'
  }
  const hasB2 = Array.isArray(v.tasks.B2)
  const skipped = !!v.report && v.repair && !attemptsOf('B2').length
  const node = (n: string, label: string) => {
    const st = statusOf(n),
      total = checksOf(n)
    const deps = (v.tasks[n] ?? []).join(', ') || 'none'
    return (
      <div key={n} className={`wsPath-node wsPath-${st}`} title={`${n} — depends on: ${deps}`}>
        <span className="wsPath-label">{label}</span>
        <Badge variant={st === 'pass' ? 'positive' : statusTone(st)} className="wsPath-status">
          {st === 'pass' ? 'passed' : st}
        </Badge>
        {total > 0 && (
          <span className="wsPath-checks">
            {passedOf(n)}/{total} checks
          </span>
        )}
      </div>
    )
  }
  const link = <span className="wsPath-link" aria-hidden="true" />
  return (
    <section className="wsPath" aria-label="Execution path">
      <style>{CSS}</style>
      <div className="wsPath-head">
        <h2>Execution path</h2>
        <span className="wsPath-count">
          {v.spent} / {v.budget} evaluations
        </span>
      </div>
      <div className="wsPath-meta">
        <span>{v.stage}</span>
        {v.run_id && <span>Run {v.run_id.slice(0, 11)}</span>}
        {v.approved_by && <span>Approved by {v.approved_by}</span>}
      </div>
      <div className="wsPath-dag">
        {node('review', 'Review')}
        {link}
        {node('prepare', 'Workspace')}
        {link}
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
        {link}
        {node('select', 'Selection')}
        {link}
        {node('draft', 'Draft')}
      </div>
      {skipped && (
        <p className="wsPath-note">
          The failed cases differed from the recorded feedback. B2 was skipped.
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
