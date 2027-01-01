import { Button } from './components/ui/button'
import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import { pointName, type Operation, type Run } from './model'
import { compareRestore, policyObservation } from './evidence'

type Props = {
  run: Run
  branchId: string
  inspect: (operation: Operation) => void
}

export function RestoreEvidence({ run, branchId, inspect }: Props) {
  const restore = run.operations.findLast(
    (op) => op.kind === 'restore' && op.params.branch_id === branchId,
  )
  if (!restore) return null

  const point = run.checkpoints.find(({ id }) => id === restore.params.checkpoint_id)
  const { outcome, detail, verified } = compareRestore(restore, point?.state)
  const Icon = verified ? CheckCircle2 : AlertTriangle
  const title = [
    run.provider === 'virtax' ? 'Virtax restore' : 'Simulated restore',
    point ? pointName(run, point.id) : 'Missing checkpoint',
    outcome,
  ].join(' · ')

  return (
    <div className="evidence">
      <section className="rewind" data-matched={verified} aria-label="Latest restore evidence">
        <strong>
          <Icon aria-hidden="true" />
          {title}
        </strong>
        {restore.status === 'succeeded' && <span>{policyObservation(restore.result)}</span>}
        <Button variant="plain" type="button" onClick={() => inspect(restore)}>
          View evidence
        </Button>
      </section>
      <small>{detail}</small>
    </div>
  )
}
