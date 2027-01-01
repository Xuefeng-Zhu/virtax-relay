import { ErrorState } from './ui'
import { Loading } from './components/ui/skeleton'
import { Button } from './components/ui/button'
import { useEffect, useRef, useState } from 'react'
import { ArrowDownToLine, Check, CircleCheck, ShieldCheck } from 'lucide-react'
import type { Detail } from './jobs'
import { singleBase } from './links'
import { accessHeaders, removed, removing, time } from './model'

type Binding = {
  run_id: string
  branch_id: string
  generation: number
  artifact_sha256: string
  policy_version: number
  pool_generation: number
}
type Approval = { id: string; actor: 'atlas-owner'; approved_at: string }
type Action = 'check' | 'approve' | 'export'

// The inspected branch can change independently. Only the retained selection
// and the active owner grant may identify a handoff.
export function handoffBinding({ run, job }: Detail, poolGeneration: number): Binding | undefined {
  const selected = run.selected
  const branch = run.branches.find((b) => b.id === selected?.branch_id)
  if (
    run.provider !== 'virtax' ||
    run.single_server !== true ||
    run.task !== 'duration' ||
    job.manifest.task !== 'duration' ||
    job.manifest.artifact !== 'duration.py' ||
    job.manifest.model !== 'fixture' ||
    job.intermission ||
    job.id !== run.id ||
    !/^run_[a-f0-9]{32}$/.test(job.id) ||
    job.status !== 'review' ||
    job.unresolved !== false ||
    job.placement?.pool_id !== 'linux' ||
    job.placement.status !== 'ready' ||
    job.placement.generation !== poolGeneration ||
    job.placement.node_id !== 'worker-0' ||
    !Number.isSafeInteger(poolGeneration) ||
    poolGeneration < 1 ||
    run.policy.allowed !== true ||
    !selected ||
    !branch ||
    branch.name !== 'candidate-b' ||
    branch.worker_id !== 'worker-0' ||
    branch.phase !== 'running' ||
    removed(run, branch.machine_id) ||
    removing(run, branch.machine_id) ||
    branch.generation !== selected.generation ||
    branch.state.sha256 !== selected.sha256 ||
    !/^[a-f0-9]{64}$/.test(selected.sha256) ||
    branch.state.total !== 8 ||
    branch.state.passed !== 8
  )
    return
  return {
    run_id: run.id,
    branch_id: branch.id,
    generation: selected.generation,
    artifact_sha256: selected.sha256,
    policy_version: run.policy.version,
    pool_generation: poolGeneration,
  }
}

export function readApproval(
  binding: Binding,
  value: { binding: Binding; approval: Approval | null },
) {
  const approval = value?.approval
  if (
    !value?.binding ||
    !Object.entries(binding).every(([k, v]) => value.binding[k as keyof Binding] === v) ||
    (approval !== null &&
      (approval?.actor !== 'atlas-owner' ||
        typeof approval.id !== 'string' ||
        !/^handoff_[a-f0-9]{32}$/.test(approval.id) ||
        typeof approval.approved_at !== 'string' ||
        !Number.isFinite(Date.parse(approval.approved_at))))
  )
    throw new Error('Unverified handoff')
  return approval
}

export function LocalHandoff({
  data,
  poolGeneration,
  busy,
}: {
  data: Detail
  poolGeneration: number
  busy: boolean
}) {
  const binding = handoffBinding(data, poolGeneration)
  if (!binding || !singleBase()) return null
  return (
    <Review
      key={JSON.stringify(binding)}
      binding={binding}
      branch={data.run.branches.find((b) => b.id === binding.branch_id)!.name}
      busy={busy}
    />
  )
}

function Review({ binding, branch, busy }: { binding: Binding; branch: string; busy: boolean }) {
  const [approval, setApproval] = useState<Approval | null>()
  const [pending, setPending] = useState<Action>()
  const [error, setError] = useState('')
  const active = useRef<AbortController | null>(null)

  async function perform(action: Action) {
    const base = singleBase()
    if (!base || active.current || (action !== 'check' && busy)) return
    const request = new AbortController()
    active.current = request
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(14000)])
    setPending(action)
    setError('')
    const post = action === 'approve'
    const download = action === 'export'
    try {
      const headers = accessHeaders('', 'atlas-owner')
      if (post) {
        headers['Content-Type'] = 'application/json'
        headers['Idempotency-Key'] = 'relay.ui1:atlas:owner:' + crypto.randomUUID()
      }
      if (download && approval) headers['X-Relay-Approval'] = approval.id
      const path = base + '/api/jobs/' + binding.run_id + '/handoff'
      const response = await fetch(download ? path + '/export' : path, {
        headers,
        signal,
        method: post ? 'POST' : 'GET',
        body: post ? JSON.stringify(binding) : undefined,
        credentials: 'omit',
        mode: 'same-origin',
        redirect: 'error',
        referrerPolicy: 'same-origin',
        cache: 'no-store',
      })
      if (!response.ok) {
        if (response.status === 403 || response.status === 409) {
          setApproval(undefined)
          setError(
            response.status === 403
              ? 'Owner access required. Check the private link.'
              : 'Review unavailable. Check the selection and current worker grant.',
          )
          return
        }
        throw new Error('Handoff unavailable')
      }
      if (download) {
        const zip = await response.blob()
        signal.throwIfAborted()
        if (zip.type !== 'application/zip' || !zip.size) throw new Error('Invalid review ZIP')
        const link = document.createElement('a')
        link.href = URL.createObjectURL(zip)
        link.download = 'relay-handoff.zip'
        link.click()
        setTimeout(() => URL.revokeObjectURL(link.href), 1000)
      } else {
        const record = readApproval(binding, await response.json())
        signal.throwIfAborted()
        if (post && !record) throw new Error('Missing approval')
        setApproval(record)
      }
    } catch {
      if (request.signal.aborted) return
      setApproval(undefined)
      setError(
        post
          ? 'Approval not confirmed. Check its status before trying again.'
          : download
            ? 'ZIP unavailable. Check the approval again.'
            : 'Could not verify the handoff. Check the private link.',
      )
    } finally {
      active.current = null
      if (!request.signal.aborted) setPending(undefined)
    }
  }

  // A changed binding remounts this panel. A lost write response only offers
  // a fresh read, never an automatic second approval.
  useEffect(() => {
    void perform('check')
    return () => active.current?.abort()
  }, [])

  return (
    <section className="box flPanel jdDecision jdHandoff" aria-label="Local handoff">
      <h2 aria-live="polite">
        {approval ? <CircleCheck className="pass" /> : <ShieldCheck />}
        {approval ? 'Handoff approved' : 'Local handoff'}
      </h2>
      <p>
        Local ZIP with <b>duration.py</b> and <b>approval.json</b>. No CI or external publication.
      </p>
      <div className="jdBinding">
        <b>
          {branch} · Gen {binding.generation}
        </b>
        <small>
          Policy v{binding.policy_version} · Pool grant {binding.pool_generation}
        </small>
        <code>SHA-256 {binding.artifact_sha256}</code>
      </div>
      {approval && (
        <small>
          {approval.actor} · {time(approval.approved_at)}
        </small>
      )}
      {error ? (
        <ErrorState
          compact
          title={error}
          action={
            <Button disabled={busy || !!pending} onClick={() => perform('check')}>
              Check handoff status
            </Button>
          }
        />
      ) : approval === undefined ? (
        <Loading rows={0}>Checking approval…</Loading>
      ) : approval ? (
        <Button
          variant="default"
          className="dark"
          disabled={busy || !!pending}
          onClick={() => perform('export')}
        >
          <ArrowDownToLine /> {pending ? 'Preparing ZIP…' : 'Download review ZIP'}
        </Button>
      ) : (
        <Button
          variant="default"
          className="dark"
          disabled={busy || !!pending}
          onClick={() => perform('approve')}
        >
          <Check /> {pending ? 'Approving…' : 'Approve local handoff'}
        </Button>
      )}
    </section>
  )
}
