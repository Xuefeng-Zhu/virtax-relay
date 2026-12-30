import { Hint } from './components/ui/tooltip'
import { statusTone } from './status'
import { ChevronDown, Workflow } from 'lucide-react'
import { Badge } from './components/ui/badge'
import './executionDetails.css'

export type Execution = {
  spec_digest?: string | null
  revision?: string | null
  run_id: string
  source: 'workstream' | 'live' | 'fleet'
  workflow_version: number
  stage: string
  status: string
  runtime: string
  capabilities: string[]
  checkpoints: {
    id: string
    kind: string
    readiness: string
    restored_verified?: boolean
    generation: number | null
    branch_id: string | null
  }[]
  branches: {
    name: string
    generation: number | null
    attempts: {
      number: number
      sha256: string
      passed: boolean
      checks_passed: number
      checks_total: number
    }[]
  }[]
  events: { kind: string; seq: number; at: string | number | null }[]
  selected?: { branch?: string; sha256: string } | null
}

const runtimes: Record<string, string> = {
  'local-fork': 'Local process fork',
  'private-handoff': 'Private worker handoff',
  'local-python': 'Local Python',
  emulator: 'Local emulator',
  virtax: 'Virtax',
}
function Digest({ value }: { value: string }) {
  return (
    <Hint label={value}>
      <code tabIndex={0}>{value.slice(0, 12)}</code>
    </Hint>
  )
}

export function ExecutionDetails({ execution: run }: { execution?: Execution }) {
  if (!run) return null
  const runtime = runtimes[run.runtime] || run.runtime
  const evaluated =
    run.source === 'workstream' && run.status === 'completed' && run.stage !== 'selected'
  return (
    <details className="exDetails" data-run-id={run.run_id}>
      <summary>
        <Workflow aria-hidden />
        <span>
          Run <code>{run.run_id.slice(0, 11)}</code>
        </span>
        <span className="exRuntime">{runtime}</span>
        <Badge variant={evaluated ? 'neutral' : statusTone(run.status)}>
          {evaluated ? 'Evaluated' : run.status}
        </Badge>
        <ChevronDown aria-hidden />
      </summary>
      <div className="exBody">
        <dl>
          <dt>Run ID</dt>
          <dd>
            <code>{run.run_id}</code>
          </dd>
          <dt>Execution</dt>
          <dd>
            {runtime} · Workflow v{run.workflow_version}
          </dd>
          {evaluated && (
            <>
              <dt>Execution status</dt>
              <dd>{run.status} · evaluation only</dd>
            </>
          )}
          <dt>Phase</dt>
          <dd>{run.stage.replaceAll('_', ' ')}</dd>
          {run.revision && (
            <>
              <dt>Revision</dt>
              <dd>
                <Digest value={run.revision} />
              </dd>
            </>
          )}
          {run.spec_digest && (
            <>
              <dt>Specification</dt>
              <dd>
                <Digest value={run.spec_digest} />
              </dd>
            </>
          )}
          {!!run.capabilities.length && (
            <>
              <dt>Available actions</dt>
              <dd>{run.capabilities.map((item) => item.replaceAll('_', ' ')).join(' · ')}</dd>
            </>
          )}
        </dl>
        {run.branches.map((branch) => (
          <section key={branch.name}>
            <h4>
              Branch {branch.name}
              {branch.generation != null && <span> · Gen {branch.generation}</span>}
            </h4>
            {branch.attempts.map((attempt) => {
              const selected =
                run.selected?.branch === branch.name &&
                run.selected.sha256 === attempt.sha256 &&
                attempt.passed &&
                attempt.number === branch.attempts.length
              return (
                <div className="exRow" key={attempt.number}>
                  <span>
                    {run.source === 'fleet' ? 'Current tests' : branch.name + attempt.number}
                  </span>
                  <Badge variant={attempt.passed ? 'positive' : 'danger'}>
                    {attempt.checks_passed}/{attempt.checks_total} passed
                  </Badge>
                  <Digest value={attempt.sha256} />
                  {selected && <Badge variant="positive">Selected</Badge>}
                </div>
              )
            })}
          </section>
        ))}
        {!!run.checkpoints.length && (
          <section>
            <h4>Checkpoint history</h4>
            {run.checkpoints.map((point) => (
              <div key={point.id} className="exRow">
                <Digest value={point.id} />
                {point.kind === 'local-fork'
                  ? 'Process fork · ended, no VM snapshot'
                  : point.kind.replaceAll('-', ' ') + ' · ' + point.readiness}
                {point.generation !== null && <span>Gen {point.generation}</span>}
                {point.restored_verified && <Badge variant="positive">Restore verified</Badge>}
              </div>
            ))}
          </section>
        )}
        {!!run.events.length && (
          <section>
            <h4>Recent events</h4>
            <ol>
              {run.events.slice(-6).map((event) => (
                <li key={event.seq}>
                  <code>{event.seq}</code>
                  {event.kind.replaceAll('_', ' ')}
                </li>
              ))}
            </ol>
          </section>
        )}
      </div>
    </details>
  )
}
