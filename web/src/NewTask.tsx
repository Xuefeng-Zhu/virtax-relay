import { useRef, useState, type FormEvent } from 'react'
import { ArrowRight } from 'lucide-react'
import { ErrorState } from './ui'
import { Loading } from './components/ui/skeleton'
import { Trail } from './components/ui/breadcrumb'
import { Button } from './components/ui/button'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { Textarea } from './components/ui/textarea'
import './newTask.css'

export type TaskProject = 'ms' | 'orders' | 'orders_live'

type Props = {
  initialProject: 'ms' | 'orders'
  blueprint?: { name: string; version: number; pool: string }
  agent?: string
  environments: Record<'ms' | 'orders', { ready: boolean; reason: string } | null>
  owner: boolean
  canEdit: boolean
  compute?: string
  sample?: string
  busy: boolean
  error: string
  reload: () => Promise<void>
  create: (project: TaskProject, requirement: string) => Promise<void>
}

export function NewTask({
  initialProject, blueprint, agent, environments, owner, canEdit,
  compute, sample, busy, error, reload, create,
}: Props) {
  const [project, setProject] = useState<TaskProject>(initialProject)
  const [text, setText] = useState('')
  const [saving, setSaving] = useState(false)
  const submitting = useRef(false)
  const live = project === 'orders_live'
  const environment = environments[project === 'ms' ? 'ms' : 'orders']
  const requirement = text.trim()
  const length = Array.from(requirement).length
  const limit = live ? 260 : 500
  const minimum = live ? 12 : 1
  const multiline = live && /[\n\r\t]/.test(requirement)
  const invalid = length < minimum || length > limit || multiline
  const disabled =
    busy || saving || !canEdit || !environment?.ready || (!compute && !sample) ||
    (live && !agent) || invalid

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (disabled || submitting.current) return
    submitting.current = true
    setSaving(true)
    try {
      await create(project, requirement)
    } finally {
      setSaving(false)
      submitting.current = false
    }
  }

  function status() {
    if (environment && !environment.ready) return environment.reason
    if (compute) return `${compute} · Review the plan before running.`
    if (sample) return `Creating this task links ${sample} for simulation. Runs need approval.`
    if (blueprint)
      return <>This blueprint requires the {blueprint.pool} pool. <a href="#/compute">Check compute</a></>
    if (owner) return <>Choose a ready default in <a href="#/compute">Compute</a> to continue.</>
    return <>Check your default in <a href="#/compute">Compute</a> or ask the owner to connect a computer.</>
  }

  return (
    <div className="taskCreate">
      <Trail items={[{ label: 'Tasks', href: '#/tasks' }, { label: 'New task' }]} />
      <h1>New task</h1>
      {!canEdit ? (
        <p>Only workspace owners and operators can create tasks.</p>
      ) : (
        <form onSubmit={submit} aria-busy={saving}>
          <div className="taskCreateField">
            <label htmlFor="task-project">Project</label>
            <NativeSelect
              id="task-project"
              value={project}
              disabled={saving || !!blueprint}
              aria-describedby="task-project-hint"
              onChange={(e) => setProject(e.target.value as TaskProject)}
            >
              <NativeSelectOption value="ms">
                {blueprint ? `vercel/ms · ${blueprint.name} v${blueprint.version}` : 'vercel/ms'}
              </NativeSelectOption>
              {!blueprint && <NativeSelectOption value="orders">Northwind Orders</NativeSelectOption>}
              {!blueprint && agent && (
                <NativeSelectOption value="orders_live">Northwind Orders · {agent}</NativeSelectOption>
              )}
            </NativeSelect>
            <p id="task-project-hint">
              {project === 'ms'
                ? 'Local replay · Compares two fixes for parsing fortnight units.'
                : live
                  ? 'Describe the CSV export in one line. Both agents see this text. Use sample data only.'
                  : 'Local example · Compares two CSV exports for filtered orders.'}
            </p>
          </div>
          <div className="taskCreateField">
            <div className="taskCreateLabel">
              <label htmlFor="task-requirement">Requirement</label>
              <span id="task-limit" data-invalid={length > limit}>
                {live && length < minimum ? 'At least 12 characters' : `${length} / ${limit}`}
              </span>
            </div>
            <Textarea
              id="task-requirement"
              aria-describedby="task-limit"
              aria-invalid={length > limit || multiline}
              required
              disabled={saving}
              rows={6}
              placeholder={project === 'ms'
                ? 'For example, treat “2ftn” as 28 days and keep existing units working.'
                : 'For example, include all filtered orders in the CSV, even across pages.'}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            {multiline && <p role="alert">Use one line for an agent request.</p>}
            {length > limit && <p role="alert">Shorten the requirement to {limit} characters.</p>}
          </div>
          {!environment && error ? (
            <ErrorState compact title={error} action={<Button onClick={reload}>Retry</Button>} />
          ) : error ? (
            <p role="alert">{error}</p>
          ) : !environment && busy ? (
            <Loading rows={0}>Checking project…</Loading>
          ) : null}
          <div className="taskCreateActions">
            <p>{status()}</p>
            <Button type="submit" variant="default" disabled={disabled}>
              {saving ? 'Creating…' : 'Create task'} <ArrowRight aria-hidden />
            </Button>
          </div>
        </form>
      )}
    </div>
  )
}
