import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  TableBody,
} from './components/ui/table'
import { Textarea } from './components/ui/textarea'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { EmptyState } from './ui'
import { Clock3 } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import './factory.css'
import type { useWorkIndex } from './WorkIndex'
import { ProjectStudio } from './ProjectStudio'
import { preferredPool } from './defaultCompute'
import type { BookmarkRow } from './GitHubPicker'
import type { Queue, FactoryRequest, Detail } from './jobs'
import type { Pool, Profile } from './workspace'

type ProjectId = 'synthetic/timers' | 'synthetic/parking'
type Task = 'duration' | 'fee'

interface Example {
  input: string
  expected: string
}

interface Draft {
  title: string
  goal: string
  examples: Example[]
}

interface ProjectsProps {
  index: ReturnType<typeof useWorkIndex>
  queue: Queue
  profile: Profile
  busy: boolean
  link: () => void
  send: (request: FactoryRequest) => void
}

interface Preset {
  id: ProjectId
  label: string
  task: Task
  file: string
  goal: string
  units: string
  examples: Example[]
}

const PRESETS: Preset[] = [
  {
    id: 'synthetic/timers',
    label: 'Timers',
    task: 'duration',
    file: 'duration.py',
    goal: 'Convert a duration string such as 2m15s into milliseconds.',
    units:
      'Takes a duration string such as 2m15s and returns milliseconds, or raises ValueError for an invalid duration.',
    examples: [
      { input: '2m15s', expected: '135000' },
      { input: '250ms', expected: '250' },
    ],
  },
  {
    id: 'synthetic/parking',
    label: 'Parking',
    task: 'fee',
    file: 'fee.py',
    goal: 'Compute the parking fee in cents from whole minutes parked.',
    units: 'Takes whole minutes parked from 0 to 1440 and returns the fee in cents.',
    examples: [
      { input: '46', expected: '250' },
      { input: '226', expected: '1000' },
    ],
  },
]

const MAX_EXAMPLES = 5
const INPUT_RE = /^[A-Za-z0-9]{1,32}$/
const CANONICAL_RE = /^(0|[1-9][0-9]{0,39})$/

function presetFor(id: ProjectId): Preset {
  return PRESETS.find((p) => p.id === id)!
}

function freshDraft(id: ProjectId): Draft {
  const preset = presetFor(id)
  return {
    title:
      preset.id === 'synthetic/timers' ? 'Support compound durations' : 'Cap the daily parking fee',
    goal: preset.goal,
    examples: preset.examples.map((e) => ({ ...e })),
  }
}

function storageKey(profile: Profile, id: ProjectId): string {
  return `factory-draft:${profile}:${id}`
}

function loadDraft(profile: Profile, id: ProjectId): Draft {
  const fallback = freshDraft(id)
  try {
    const raw = sessionStorage.getItem(storageKey(profile, id))
    if (!raw) return fallback
    const parsed = JSON.parse(raw) as Partial<Draft>
    if (
      typeof parsed.title !== 'string' ||
      typeof parsed.goal !== 'string' ||
      !Array.isArray(parsed.examples)
    ) {
      return fallback
    }
    const examples = parsed.examples
      .filter(
        (e): e is Example => !!e && typeof e.input === 'string' && typeof e.expected === 'string',
      )
      .slice(0, MAX_EXAMPLES)
    if (examples.length === 0) return fallback
    return { title: parsed.title.slice(0, 64), goal: parsed.goal.slice(0, 240), examples }
  } catch {
    return fallback
  }
}

function saveDraft(profile: Profile, id: ProjectId, draft: Draft): void {
  try {
    sessionStorage.setItem(storageKey(profile, id), JSON.stringify(draft))
  } catch {
    // sessionStorage unavailable; the draft stays in memory for this tab only.
  }
}

function validateDraft(preset: Preset, draft: Draft): string[] {
  const errors: string[] = []
  const singleLineRe = /[\p{C}\p{Zl}\p{Zp}]/u
  if (draft.title.trim().length === 0) errors.push('Title is required.')
  if (draft.title.length > 64) errors.push('Title must be at most 64 characters.')
  if (singleLineRe.test(draft.title)) errors.push('Use a single line of plain text for the title.')
  const goal = draft.goal.trim()
  if (goal.length < 1 || goal.length > 240) errors.push('Goal must be 1 to 240 characters.')
  if (singleLineRe.test(draft.goal)) errors.push('Use a single line of plain text for the goal.')
  const seen = new Set<string>()
  draft.examples.forEach((example, index) => {
    const n = index + 1
    const input = example.input.trim()
    const expected = example.expected.trim()
    if (!INPUT_RE.test(input)) {
      errors.push(`Input ${n} must be 1-32 alphanumeric characters.`)
    } else if (seen.has(input)) {
      errors.push(`Input ${n} duplicates an earlier input; inputs must be distinct.`)
    }
    seen.add(input)
    if (
      preset.task === 'fee' &&
      INPUT_RE.test(input) &&
      (!CANONICAL_RE.test(input) || BigInt(input) > 1440n)
    ) {
      errors.push(`Input ${n} must be canonical minutes between 0 and 1440.`)
    }
    if (preset.task === 'duration' && expected === 'ValueError') return
    if (!CANONICAL_RE.test(expected)) {
      errors.push(
        preset.task === 'duration'
          ? `Expected ${n} must be a canonical integer (up to 40 digits) or ValueError.`
          : `Expected ${n} must be a canonical integer (up to 40 digits).`,
      )
    }
  })
  return errors
}

export function Projects({ index, queue, profile, busy, link, send }: ProjectsProps) {
  const workspace = queue.workspace!
  const role = workspace.role
  const [pins, setPins] = useState<BookmarkRow[]>([])
  const [imports, setImports] = useState<boolean>()
  const [pinsUnavailable, failed] = useState(false)
  useEffect(() => {
    const request = new AbortController()
    fetch('/api/repository/imports', {
      headers: { 'X-Relay-Profile': profile },
      signal: request.signal,
    })
      .then(async (r) => {
        if (!r.ok) throw Error()
        return await r.json()
      })
      .then((data) => {
        if (!request.signal.aborted) {
          setPins(data.pins ?? [])
          setImports(data.enabled === true)
        }
      })
      .catch(() => {
        if (!request.signal.aborted) failed(true)
      })
    return () => request.abort()
  }, [profile])
  const canWrite = role !== 'viewer'
  const [projectId, setProjectId] = useState<ProjectId>(() => {
    try {
      const raw = sessionStorage.getItem(`factory-project:${profile}`)
      return raw === 'synthetic/timers' || raw === 'synthetic/parking' ? raw : 'synthetic/timers'
    } catch {
      return 'synthetic/timers'
    }
  })
  const [drafts, setDrafts] = useState<Record<ProjectId, Draft>>(() => ({
    'synthetic/timers': loadDraft(profile, 'synthetic/timers'),
    'synthetic/parking': loadDraft(profile, 'synthetic/parking'),
  }))
  const sampleKey = 'relay-samples:' + profile
  const [samplesOpen, setSamplesOpen] = useState(() => {
    try {
      return sessionStorage.getItem(sampleKey) === 'open'
    } catch {
      return false
    }
  })
  const [poolChoice, setPoolChoice] = useState<{ id: string; generation: number } | null>(() => {
    try {
      const raw = sessionStorage.getItem(`factory-pool:${profile}`)
      if (raw === null) return null
      const parsed = JSON.parse(raw) as { id?: unknown; generation?: unknown }
      if (
        (parsed.id === 'linux' || parsed.id === 'cluster') &&
        typeof parsed.generation === 'number' &&
        Number.isSafeInteger(parsed.generation) &&
        parsed.generation > 0
      ) {
        return { id: parsed.id, generation: parsed.generation }
      }
      return null
    } catch {
      return null
    }
  })

  // Keep the draft tied to its original grant, even across a reload.
  useEffect(() => {
    if (poolChoice === null) return
    try {
      sessionStorage.setItem(`factory-pool:${profile}`, JSON.stringify(poolChoice))
    } catch {
      // storage unavailable; remain functional without persistence
    }
  }, [poolChoice, profile])

  const preset = presetFor(projectId)
  const draft = drafts[projectId]

  const readyPools = useMemo(
    () => workspace.pools.filter((pool) => pool.status === 'ready'),
    [workspace.pools],
  )

  useEffect(() => {
    if (!samplesOpen || poolChoice !== null) return
    const initialPool = preferredPool(profile, readyPools)
    if (initialPool) setPoolChoice({ id: initialPool.id, generation: initialPool.generation })
  }, [profile, readyPools, poolChoice, samplesOpen])

  const chosenPool = poolChoice
    ? workspace.pools.find((pool) => pool.id === poolChoice.id)
    : undefined
  const activePool: Pool | undefined =
    chosenPool &&
    poolChoice &&
    chosenPool.status === 'ready' &&
    chosenPool.generation === poolChoice.generation
      ? chosenPool
      : undefined
  const poolStale = poolChoice !== null && activePool === undefined

  const errors = validateDraft(preset, draft)
  const canStart = canWrite && !busy && errors.length === 0 && activePool !== undefined

  const recent = queue.jobs
    .filter((job) => job.manifest?.brief?.project === projectId)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, 5)

  function updateDraft(next: Draft) {
    setDrafts((prev) => ({ ...prev, [projectId]: next }))
    saveDraft(profile, projectId, next)
  }

  function setExample(index: number, field: keyof Example, value: string) {
    updateDraft({
      ...draft,
      examples: draft.examples.map((e, i) => (i === index ? { ...e, [field]: value } : e)),
    })
  }

  function addExample() {
    if (draft.examples.length >= MAX_EXAMPLES) return
    updateDraft({ ...draft, examples: [...draft.examples, { input: '', expected: '' }] })
  }

  function removeExample(index: number) {
    updateDraft({ ...draft, examples: draft.examples.filter((_, i) => i !== index) })
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canStart || !activePool) return
    const request: FactoryRequest = {
      title: draft.title.trim(),
      task: preset.task,
      model: 'fixture',
      budget: 1,
      deadline_seconds: 600,
      pool_id: activePool.id,
      pool_generation: activePool.generation,
      brief: {
        project: preset.id,
        goal: draft.goal.trim(),
        examples: draft.examples.map((e) => ({
          input: e.input.trim(),
          expected: e.expected.trim(),
        })),
      },
    }
    send(request)
  }

  return (
    <ProjectStudio
      grants={readyPools}
      samplesOpen={samplesOpen}
      toggleSamples={(open) => {
        setSamplesOpen(open)
        try {
          sessionStorage.setItem(sampleKey, open ? 'open' : 'closed')
        } catch {
          /* optional preference */
        }
      }}
      pins={pins}
      pinsUnavailable={pinsUnavailable}
      imports={imports}
      owner={role === 'owner'}
      readOnly={!canWrite}
      profile={profile}
      index={index}
      presets={PRESETS}
      current={projectId}
      choose={(id) => {
        const project = PRESETS.find((p) => p.id === id)
        if (!project) return
        setProjectId(project.id)
        try {
          sessionStorage.setItem(`factory-project:${profile}`, project.id)
        } catch {}
      }}
    >
      <div className="fxGrid">
        <form id="fx-form" className="fxEditor" onSubmit={onSubmit}>
          <div>
            <label htmlFor="fx-title">Change title</label>
            <Input
              id="fx-title"
              value={draft.title}
              maxLength={64}
              disabled={!canWrite}
              onChange={(e) => updateDraft({ ...draft, title: e.target.value })}
            />
          </div>
          <div>
            <label htmlFor="fx-goal">Goal</label>
            <Textarea
              rows={2}
              id="fx-goal"
              value={draft.goal}
              maxLength={240}
              disabled={!canWrite}
              onChange={(e) => updateDraft({ ...draft, goal: e.target.value })}
            />
          </div>
          <div>
            <h2>Acceptance examples</h2>
            <p>{preset.units}</p>
          </div>
          <div className="fxExamples">
            {draft.examples.map((example, index) => (
              <div className="fxRow" key={index}>
                <div>
                  <label htmlFor={`fx-input-${index}`}>Input {index + 1}</label>
                  <Input
                    id={`fx-input-${index}`}
                    value={example.input}
                    maxLength={32}
                    disabled={!canWrite}
                    onChange={(e) => setExample(index, 'input', e.target.value)}
                  />
                </div>
                <div>
                  <label htmlFor={`fx-expected-${index}`}>Expected {index + 1}</label>
                  <Input
                    id={`fx-expected-${index}`}
                    value={example.expected}
                    maxLength={40}
                    disabled={!canWrite}
                    onChange={(e) => setExample(index, 'expected', e.target.value)}
                  />
                </div>
                <Button
                  variant="outline"
                  type="button"
                  aria-label={`Remove example ${index + 1}`}
                  disabled={!canWrite || draft.examples.length <= 1}
                  onClick={() => removeExample(index)}
                >
                  Remove
                </Button>
              </div>
            ))}
          </div>
          <Button
            variant="outline"
            type="button"
            onClick={addExample}
            disabled={!canWrite || draft.examples.length >= MAX_EXAMPLES}
          >
            Add example
          </Button>

          {!canWrite && <p>Viewer role: read-only.</p>}
          {errors.length > 0 && (
            <div className="fxError" role="alert">
              <ul>
                {errors.map((error) => (
                  <li key={error}>{error}</li>
                ))}
              </ul>
            </div>
          )}
        </form>

        <aside className="fxPlan">
          <h2>Run plan</h2>
          <ol>
            <li>
              Start from <code>{preset.file}</code>
            </li>
            <li>Compare two preset fixes against regression tests and your examples</li>
            <li>Choose a passing file to download</li>
            <li>Approve a test CI report separately, if needed</li>
          </ol>
          <p>10 min deadline · 1 simulated CI unit</p>
          <fieldset>
            <legend>Compute pool</legend>
            {readyPools.length === 0 && !poolStale && <EmptyState compact title="No ready pool." />}
            {readyPools.map((pool) => (
              <label key={pool.id}>
                <Input
                  type="radio"
                  name="fx-pool"
                  checked={activePool?.id === pool.id}
                  disabled={!canWrite}
                  onChange={() => setPoolChoice({ id: pool.id, generation: pool.generation })}
                />
                {pool.name} (used {pool.used}/{pool.capacity}, generation {pool.generation})
              </label>
            ))}
          </fieldset>
          {poolStale && (
            <p className="fxError" role="alert">
              The selected pool changed or is no longer ready. Re-select it to confirm.
            </p>
          )}

          <div className="fxActions">
            <Button
              variant="default"
              type="submit"
              form="fx-form"
              className="fxPrimary"
              disabled={!canStart}
            >
              Start run
            </Button>
            {readyPools.length === 0 && role === 'owner' && (
              <Button variant="outline" type="button" onClick={link} disabled={busy}>
                Link sample compute
              </Button>
            )}
          </div>
          {readyPools.length === 0 && role !== 'owner' && (
            <p>Ask an owner to link sample compute.</p>
          )}

          <div className="fxRecent">
            <h2>Recent runs</h2>
            {recent.length === 0 ? (
              <EmptyState compact title="No runs for this project yet." />
            ) : (
              <ul>
                {recent.map((job) => (
                  <li key={job.id}>
                    <a href={`#/runs/${job.id}`}>{job.manifest.title}</a> — {job.status} (
                    {job.stage})
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>
      </div>
    </ProjectStudio>
  )
}

export function projectPasses(data: Detail, branchId: string): boolean {
  const manifest = data.job?.manifest
  const brief = manifest?.brief
  if (!manifest || !brief) return true
  const acceptance = data.acceptance
  if (!acceptance) return false
  if (
    !acceptance.spec_sha256 ||
    !acceptance.base_sha256 ||
    acceptance.spec_sha256 !== manifest.spec_sha256 ||
    acceptance.base_sha256 !== manifest.base_sha256
  ) {
    return false
  }
  const branch = acceptance.branches.find((b) => b.branch_id === branchId)
  if (!branch) return false
  const examples = brief.examples
  if (examples.length === 0) return false
  if (branch.checks.length !== examples.length) return false
  if (branch.total !== examples.length || branch.passed !== branch.total) return false
  return examples.every((ex) =>
    branch.checks.some(
      (c) =>
        c.input === ex.input &&
        c.expected === ex.expected &&
        c.actual === c.expected &&
        c.ok === true,
    ),
  )
}

export function AcceptanceReview({ data }: { data: Detail }) {
  const manifest = data.job?.manifest
  const brief = manifest?.brief
  if (!manifest || !brief) return null
  const acceptance = data.acceptance
  const branches = data.run?.branches ?? []
  const digestsMatch =
    acceptance !== undefined &&
    acceptance.spec_sha256 === manifest.spec_sha256 &&
    acceptance.base_sha256 === manifest.base_sha256
  const allBranchesFailed = ['candidate-a', 'candidate-b'].every((name) => {
    const branch = branches.find((b) => b.name === name)
    if (branch === undefined) return false
    const ab = acceptance?.branches.find((x) => x.branch_id === branch.id)
    if (ab === undefined || ab.total <= 0) return false
    const failedRegression = branch.state.passed < branch.state.total
    const failedExamples = ab.passed < ab.total
    return failedRegression || failedExamples
  })
  const showRejectionGuidance =
    !data.run?.selected && data.job?.status === 'review' && digestsMatch && allBranchesFailed

  return (
    <section className="fxReview" aria-label="Acceptance review">
      <h2>Acceptance examples</h2>
      <p>{brief.goal}</p>
      <details>
        <summary>Requirement and starting file</summary>
        <p>{brief.project}</p>
        <p>{manifest.artifact}</p>
        <div>
          Requirement SHA-256 <code className="fxHash">{manifest.spec_sha256}</code>
        </div>
        <div>
          Starting file SHA-256 <code className="fxHash">{manifest.base_sha256}</code>
        </div>
      </details>
      {acceptance && !digestsMatch ? (
        <p role="alert">Acceptance digests do not match the job manifest; results may be stale.</p>
      ) : null}
      {showRejectionGuidance ? (
        <p role="alert">
          No candidate passes both the original tests and your examples. Review your requirements or
          cancel this run.
        </p>
      ) : null}
      {!acceptance ? (
        <EmptyState compact icon={<Clock3 />} title="Acceptance results pending." />
      ) : brief.examples.length === 0 ? (
        <EmptyState compact title="No examples defined." />
      ) : (
        <>
          <small className="fxPan">Scroll across to compare branches →</small>
          <div
            className="fxScroll"
            tabIndex={0}
            role="region"
            aria-label="Acceptance example comparison"
          >
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">Input</TableHead>
                  <TableHead scope="col">Expected</TableHead>
                  {branches.map((b) => {
                    const ab = acceptance.branches.find((x) => x.branch_id === b.id)
                    return (
                      <TableHead key={b.id} scope="col">
                        {b.name}
                        {ab ? ` (${ab.passed}/${ab.total})` : ' (pending)'}
                      </TableHead>
                    )
                  })}
                </TableRow>
              </TableHeader>
              <TableBody>
                {brief.examples.map((ex, i) => (
                  <TableRow key={i}>
                    <TableCell>{ex.input}</TableCell>
                    <TableCell>{ex.expected}</TableCell>
                    {branches.map((b) => {
                      const ab = acceptance.branches.find((x) => x.branch_id === b.id)
                      const check = ab?.checks.find(
                        (c) => c.input === ex.input && c.expected === ex.expected,
                      )
                      if (!check) {
                        return (
                          <TableCell key={b.id} className="fxMiss">
                            pending
                          </TableCell>
                        )
                      }
                      const ok =
                        check.ok === true &&
                        check.actual === ex.expected &&
                        check.expected === ex.expected
                      return (
                        <TableCell key={b.id} className={ok ? 'fxOk' : 'fxMiss'}>
                          {check.actual} ({ok ? 'pass' : 'fail'})
                        </TableCell>
                      )
                    })}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </>
      )}
    </section>
  )
}
