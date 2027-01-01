import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { useState } from 'react'
import { CheckCircle2, GitPullRequest, RotateCcw, Server } from 'lucide-react'
import {
  ciPublication,
  owner,
  pointName,
  removed,
  short,
  type Branch,
  type Command,
  type Operation,
  type Role,
  type Run,
} from './model'

type Props = {
  run: Run
  active: Branch
  role?: Role
  busy: boolean
  send: (cmd: Command) => void
  open: (kind: 'operation', op: Operation) => void
}

type CIProps = Omit<Props, 'active' | 'role'> & {
  operator: boolean
  publication: ReturnType<typeof ciPublication>
}

function Publication({ run, operator, busy, send, open, publication }: CIProps) {
  const [failure, setFailure] = useState('lost_ack')
  const { receipt, original, proof, review, reconcile } = publication
  if (receipt)
    return (
      <div className="proofStatus good" role="status">
        <strong>
          <CheckCircle2 /> Accepted once
        </strong>
        <span>{proof?.result?.lookup ? 'Receipt recovered by lookup' : 'Receipt recorded'}</span>
        <code>Receipt {short(receipt.id)}</code>
        {original && (
          <details>
            <summary>
              {owner(run, original.params.branch_id) || original.params.branch_id} · Gen{' '}
              {original.params.generation} · Policy v{original.params.policy_version}
            </summary>
            <code>Base {original.params.base_revision}</code>
            <code>Artifact {original.params.artifact_sha256}</code>
            {proof?.result?.revision && <code>Committed {proof.result.revision}</code>}
            {proof?.result?.effect_id && <code>Effect {proof.result.effect_id}</code>}
            <code>Receipt {receipt.id}</code>
          </details>
        )}
        <div className="proofActions">
          {proof && (
            <Button variant="link" className="link" onClick={() => open('operation', proof)}>
              View receipt
            </Button>
          )}
          {original && original !== proof && (
            <Button variant="link" className="link" onClick={() => open('operation', original)}>
              Original request
            </Button>
          )}
        </div>
      </div>
    )
  if (review)
    return (
      <>
        <div className="proofStatus caution" role="status">
          {reconcile
            ? 'Unknown outcome · Budget held'
            : 'Unknown outcome · Check the original request'}
          <Button variant="link" className="link" onClick={() => open('operation', review)}>
            Manual review
          </Button>
        </div>
        {operator && reconcile && (
          <>
            <p>Check the original effect ID. The budget stays held until CI confirms acceptance.</p>
            <Button className="outline" disabled={busy} onClick={() => send(reconcile)}>
              Look up receipt
            </Button>
          </>
        )}
      </>
    )
  const base = run.ci?.base_revision
  if (!base)
    return (
      <p className="proofStatus caution" role="status">
        CI target unavailable. Approval and publishing are paused.
      </p>
    )
  const selected = run.selected
  const target = run.branches.find((b) => b.id === selected?.branch_id)
  const eligible =
    target &&
    selected &&
    target.generation === selected.generation &&
    target.state.sha256 === selected.sha256 &&
    target.phase === 'running' &&
    !removed(run, target.machine_id)
  const binding = selected && {
    branch_id: selected.branch_id,
    generation: selected.generation,
    policy_version: run.policy.version,
    base_revision: base,
    artifact_sha256: selected.sha256,
  }
  const approval = run.operations.findLast((o) => o.kind === 'approve' && o.status === 'succeeded')
  const approved =
    binding && approval && Object.entries(binding).every(([k, v]) => approval.params[k] === v)
  const changedBase = approval && base && approval.params.base_revision !== base
  const budget = run.budget
  const reason = !selected
    ? 'Select one passing result to begin.'
    : !eligible
      ? 'The selected revision is no longer active.'
      : !run.policy.allowed
        ? 'Reporting is revoked. Approval is blocked.'
        : budget.held + budget.spent >= budget.limit
          ? 'Shared budget exhausted.'
          : ''
  return (
    <>
      {changedBase && (
        <div className="proofStatus caution" role="status">
          CI base changed since approval. Review and approve the new revision.
        </div>
      )}
      {reason || !binding ? (
        <p>{reason}</p>
      ) : (
        <>
          <p>
            Publish <b>{target?.name}</b> · Gen {binding.generation} · Policy v
            {binding.policy_version}
          </p>
          <details>
            <summary>
              Base {binding.base_revision.slice(0, 10)} → Artifact{' '}
              {binding.artifact_sha256.slice(0, 10)}
            </summary>
            <code>Base {binding.base_revision}</code>
            <code>SHA-256 {binding.artifact_sha256}</code>
          </details>
          {operator &&
            (approved && approval ? (
              <div className="proofActions">
                <NativeSelect
                  aria-label="CI response"
                  value={failure}
                  onChange={(e) => setFailure(e.currentTarget.value)}
                >
                  <NativeSelectOption value="normal">Normal response</NativeSelectOption>
                  <NativeSelectOption value="lost_ack">Drop response · lookup</NativeSelectOption>
                  <NativeSelectOption value="unknown">Drop response · no lookup</NativeSelectOption>
                </NativeSelect>
                <Button
                  variant="default"
                  className="dark"
                  disabled={busy}
                  onClick={() =>
                    send({
                      kind: 'publish',
                      ...binding,
                      approval_id: approval.id,
                      simulate: failure,
                    })
                  }
                >
                  Publish to test CI
                </Button>
              </div>
            ) : (
              <Button
                className="outline"
                disabled={busy}
                onClick={() => send({ kind: 'approve', ...binding })}
              >
                {changedBase ? 'Approve new revision' : 'Approve exact revision'}
              </Button>
            ))}
        </>
      )}
    </>
  )
}

export function ProofLab({ run, active, role, busy, send, open }: Props) {
  const [armed, setArmed] = useState(false)
  const recovery = run.operations.findLast(
    (o) => o.kind === 'worker_loss' && o.params.branch_id === active.id,
  )
  const publication = ciPublication(run)
  if (!run.ci && !publication.receipt && !recovery) return null
  const operator = !role || role === 'operator'
  const result = recovery?.result
  return (
    <section className="box proof" aria-label="Failure experiments">
      {(run.ci || publication.receipt) && (
        <div className="experiment">
          <h2>
            <GitPullRequest />
            Synthetic CI <small>HTTP · separate database</small>
          </h2>
          <Publication
            run={run}
            operator={operator}
            busy={busy}
            send={send}
            open={open}
            publication={publication}
          />
        </div>
      )}
      <div className="experiment">
        <h2>
          <Server />
          Worker loss <small>Emulator · {active.name}</small>
        </h2>
        {recovery && (
          <div className="proofReport" role="status">
            {recovery.status === 'succeeded' &&
            result?.safe_to_drain === false &&
            result.checkpoint_id ? (
              <>
                <b>
                  Recovered {pointName(run, result.checkpoint_id)} · {recovery.elapsed_ms} ms
                </b>
                <p>
                  {result.previous_worker_id} → {result.worker_id} · Gen {result.generation}
                </p>
                <p>
                  Replay gap · {result.replay_gap} {result.replay_gap === 1 ? 'edit' : 'edits'} ·
                  Source drain unverified
                </p>
                {result.lost_work?.map((edit, i) => (
                  <small key={i}>
                    Lost revision {edit.progress} · {edit.strategy}
                  </small>
                ))}
              </>
            ) : (
              <>
                <b>
                  {recovery.status === 'review'
                    ? 'Blocked · manual review'
                    : 'Fenced · waiting for recovery'}
                </b>
                {recovery.error && <p>{recovery.error}</p>}
              </>
            )}
            <Button variant="link" className="link" onClick={() => open('operation', recovery)}>
              View recovery {short(recovery.id)}
            </Button>
          </div>
        )}
        {run.ci &&
          operator &&
          active.phase === 'running' &&
          !removed(run, active.machine_id) &&
          (armed ? (
            <>
              <p>
                The simulated worker will stop. Work after the latest verified shared Point is lost.
                Without one, the branch stays blocked.
              </p>
              <div className="proofActions">
                <Button className="outline" onClick={() => setArmed(false)}>
                  Cancel
                </Button>
                <Button
                  variant="default"
                  className="dark"
                  disabled={busy}
                  onClick={() => {
                    setArmed(false)
                    send({ kind: 'worker_loss' })
                  }}
                >
                  Stop simulated worker
                </Button>
              </div>
            </>
          ) : (
            <Button className="outline" disabled={busy} onClick={() => setArmed(true)}>
              <RotateCcw />
              Test recovery
            </Button>
          ))}
      </div>
    </section>
  )
}
