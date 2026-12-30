import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'
import type { Command, Run, Role, Task } from './model'
import type { InvoiceRun } from './Invoice'
import type { Change, CloudRole, Placement, Workspace } from './workspace'

export type FleetTask = Task | 'invoice'
export type Priority = 'batch' | 'urgent'
export type Schedule = {
  phase: 'waiting' | 'allocated' | 'suspending' | 'suspended' | 'resuming' | 'released' | 'blocked'
  completed: number
  total: number
  interruptions: number
  reason: string
  peer_id: string | null
  digest: string | null
  cpu: number
  mib: number
}

export type Job = {
  id: string
  manifest: {
    title: string
    task: FleetTask
    model: 'fixture' | 'recorded'
    workspace: string
    artifact: string
    oracle: string
    budget: number
    deadline_seconds: number
    priority?: Priority
    pool_id?: string
  }
  placement?: Placement
  intermission?: Schedule
  status:
    | 'queued'
    | 'running'
    | 'pausing'
    | 'paused'
    | 'review'
    | 'publishing'
    | 'published'
    | 'cleaning'
    | 'cancelled'
    | 'expired'
    | 'completed'
    | 'blocked'
  stage: string
  reason: string
  created_at: string
  deadline_at: string
  slot: number | null
  actions: string[]
  receipt_id: string | null
  unresolved: boolean
  queue_position: number | null
}

export type Queue = {
  capacity: {
    slots: number
    used: number
    tenant_slots: number
    tenant_used: number
    per_run: number
    queue_limit: number
    queued: number
    active: number
  }
  tenant: string
  role: Role | CloudRole
  workspace?: Workspace
  jobs: Job[]
}
export type Detail<R = Run> = {
  job: Job
  run: R
  events: { kind: string; detail: string; at: string }[]
}
export type JobResponse = Detail | Detail<InvoiceRun>
export function isInvoice(data: JobResponse): data is Detail<InvoiceRun> {
  return data.job.manifest.task === 'invoice'
}

export type Intent = { path: string; key: string } & ({ resource?: never; body: Command } | Change)
export type Send = (cmd: Command) => void
export type Controls = { busy: boolean; send: Send }
export const humanize = (value: string) => value.replaceAll('_', ' ')
export const taskName = {
  duration: 'Fix the duration parser',
  fee: 'Calculate parking fees',
  invoice: 'Reconcile purchase order',
}

export function Modal({
  title,
  close,
  children,
}: {
  title: string
  close: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    const trigger = document.activeElement
    dialog.showModal()
    return () => {
      dialog.close()
      if (trigger instanceof HTMLElement && trigger.isConnected)
        trigger.focus({ preventScroll: true })
    }
  }, [])
  return (
    <dialog ref={ref} aria-label={title} onCancel={close}>
      <div className="panelHead">
        <h2>{title}</h2>
        <button className="icon" aria-label="Close" onClick={close}>
          <X />
        </button>
      </div>
      <div className="body">{children}</div>
    </dialog>
  )
}
