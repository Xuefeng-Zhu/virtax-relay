import type { Profiles } from './AgentBinding'
import { orderImpact } from './orderEvidence'
import type { Version } from './Workstream'
import { Loading } from './components/ui/skeleton'
import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from './components/ui/dropdown-menu'
import './workIndex.css'
import { StatusTag } from './ui'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Columns3,
  List,
  Plus,
  GitBranch,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ClipboardList,
  FlaskConical,
  HelpCircle,
  Loader2,
  Rocket,
  Search,
  Server,
} from 'lucide-react'

import type { BriefFields, BriefOffer } from './BriefTask'
export interface EntryVersion extends BriefFields {
  guidance?: { answer: 'matching' | 'page' | null; question: string }
  scope?: 'matching' | 'page'
  brief?: string
  digest?: string
  number: number
  stage: string
  pool_id: string
  pool_generation: number
  run_id: string | null
  selection: { branch: string; sha256: string } | null
}

const lanes = ['backlog', 'planning', 'implementing', 'verifying', 'review', 'done'] as const
type Lane = (typeof lanes)[number]
export interface TaskProjection {
  id: string
  project: string
  revision: string
  environment: 'local-fork'
  blueprint: string
  blueprint_version: number
  state: string
  lane: Lane
  run_ids: string[]
  delivery: 'none' | 'draft_ready'
}

export interface Entry {
  task?: TaskProjection
  id: string
  title: string
  version: number
  versions: EntryVersion[]
}

export interface ReviewLink {
  id: string
  title: string
  subtitle: string
  href: string
  done: boolean
}

const groups = ['Answer a question', 'Review plan', 'Review result', 'Blocked'] as const
type Decision = (typeof groups)[number]
type Grants = WorkIndexProps['grants']

function needsGrant(v: EntryVersion, grants: Grants) {
  return (
    grants &&
    ['review', 'approved', 'tested'].includes(v.stage) &&
    !grants.some((g) => v.pool_id === g.id && v.pool_generation === g.generation)
  )
}

export function decisionFor(item: Entry, grants?: Grants): Decision | undefined {
  const v = latestVersion(item)
  if (!v) return
  if (
    item.task?.state === 'unknown' ||
    ['blocked', 'held'].includes(v.stage) ||
    needsGrant(v, grants)
  )
    return 'Blocked'
  if (v.plan_state==='pending') return
  if (v.stage === 'review') return (v.design?.plan.question && v.decision == null) || v.guidance?.answer === null ? 'Answer a question' : 'Review plan'
  if (v.stage === 'tested') return 'Review result'
}

function contextFor(v: EntryVersion, decision?: Decision) {
  if (decision === 'Blocked')
    return v.stage === 'held'
      ? 'Outcome unknown. Inspect the last operation before proceeding.'
      : v.stage === 'blocked'
        ? 'No passing result. Review the failures and revise the plan.'
        : 'Verify the current authorization and task history.'
  if (decision === 'Answer a question') return v.design?.plan.question?.ask || v.guidance?.question
  if(v.design && decision==='Review result') return 'Review the local PR draft · '+(v.effective_scope?.goal || v.design.plan.goal)
  if(v.design) return v.effective_scope?.goal || v.design.plan.goal
  if (decision === 'Review result' && v.scope && 'report' in v) return orderImpact(v as Version)
  if (v.brief) return v.brief
  if (v.scope)
    return v.scope === 'matching'
      ? 'Include all filtered orders, even those on other pages.'
      : 'Limit the CSV to the current page.'
}

export function latestVersion(entry: Entry): EntryVersion | undefined {
  if (entry.task) return entry.versions.find((v) => v.number === entry.version)
  let latest: EntryVersion | undefined
  for (const v of entry.versions) {
    if (!latest || v.number > latest.number) latest = v
  }
  return latest
}

function shortId(id: string): string {
  return id.slice(3, 11)
}

export function workTitle(item: Entry) {
  const latest = latestVersion(item)
  if (latest?.design?.plan.goal && latest.brief) return latest.effective_scope?.goal || latest.design.plan.goal
  return item.title === 'Parse fortnight durations' ? 'Support fortnight units' : item.title
}

export function taskHref(item: Entry) {
  return (item.task?.id === item.id ? '#/tasks/' : '#/projects/workstreams/') + item.id
}

function priority(item: Entry) {
  const order = [
    'unknown',
    'held',
    'blocked',
    'review',
    'tested',
    'approved',
    'queued',
    'running',
    'selected',
  ]
  return order.indexOf(item.task?.state ?? latestVersion(item)?.stage ?? 'unknown')
}

export function isReview(item: Entry, grants?: Grants) {
  const latest = latestVersion(item)
  return (
    !!latest &&
    (decisionFor(item, grants) || (latest.stage === 'selected' && latest.selection != null))
  )
}

export function reviewLinks(items: Entry[], grants?: Grants): ReviewLink[] {
  const titleCounts = new Map<string, number>()
  for (const item of items) {
    titleCounts.set(item.title, (titleCounts.get(item.title) ?? 0) + 1)
  }
  const links: ReviewLink[] = []
  for (const item of items) {
    const latest = latestVersion(item)
    if (!latest) continue
    if (!isReview(item, grants)) continue
    const hasSelection =
      latest.stage === 'selected' &&
      latest.selection != null &&
      (!item.task || item.task.delivery === 'draft_ready')
    const dup = (titleCounts.get(item.title) ?? 0) > 1
    links.push({
      id: item.id,
      title: workTitle(item),
      subtitle: [
        item.task?.project ?? 'vercel/ms',
        ...(dup ? ['v' + latest.number, shortId(item.id)] : []),
      ].join(' · '),
      href: taskHref(item),
      done: hasSelection,
    })
  }
  return links.sort((a, b) => Number(a.done) - Number(b.done))
}

function countDecisions(items: Entry[], grants?: Grants) {
  return items.filter((item) => decisionFor(item, grants)).length
}

export function useWorkIndex(profile: string | undefined, routeKey: string, grants?: Grants) {
  const [result, setResult] = useState<{
    profile: string | undefined
    items: Entry[]
    formAgent?: boolean | 'app' | 'journey' | 'pages'
    briefGate?: BriefOffer
    nextFlow?: import('./NextFlow').NextOffer
    shop?: import('./ShopRun').ShopOffer
    profiles?: Profiles
    error: boolean
    loading: boolean
  }>({ profile: undefined, items: [], error: false, loading: false })
  const [reloadKey, setReloadKey] = useState(0)
  const profileRef = useRef(profile)
  profileRef.current = profile

  useEffect(() => {
    if (profile === undefined) {
      setResult({ profile: undefined, items: [], error: false, loading: false })
      return
    }
    const controller = new AbortController()
    setResult((prev) => ({
      profile,
      items: prev.profile === profile ? prev.items : [],
      briefGate: prev.profile === profile ? prev.briefGate : undefined,
      nextFlow: prev.profile === profile ? prev.nextFlow : undefined,
      shop: prev.profile === profile ? prev.shop : undefined,
      profiles: prev.profile === profile ? prev.profiles : undefined,
      formAgent: prev.profile === profile && prev.formAgent,
      error: false,
      loading: true,
    }))
    fetch('/api/workstreams', {
      headers: { 'X-Relay-Profile': profile },
      signal: controller.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json() as Promise<{
          items: Entry[]
          brief_gate?: BriefOffer
          next_flow?: import('./NextFlow').NextOffer
          shop_auto?: import('./ShopRun').ShopOffer
          agent_profiles?: Profiles
          form_agent?: boolean
          journey_agent?: boolean
          app_agent?: boolean
          pages_agent?: boolean
        }>
      })
      .then((data) => {
        if (controller.signal.aborted || profileRef.current !== profile) return
        setResult({
          profile,
          items: data.items,
          profiles: data.agent_profiles,
          briefGate:data.brief_gate,
          nextFlow: data.next_flow,
          shop: data.shop_auto,
          formAgent: data.pages_agent
            ? 'pages'
            : data.journey_agent
              ? 'journey'
              : data.app_agent === true
                ? 'app'
                : data.form_agent === true,
          error: false,
          loading: false,
        })
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return
        if (controller.signal.aborted || profileRef.current !== profile) return
        setResult({ profile, items: [], error: true, loading: false })
      })
    return () => controller.abort()
  }, [profile, routeKey, reloadKey])

  useEffect(() => {
    if (profile === undefined) return
    const onFocus = () => setReloadKey((k) => k + 1)
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [profile])

  const reload = useCallback(() => setReloadKey((k) => k + 1), [])

  const match = result.profile === profile
  const items = match ? result.items : []
  const error = match ? result.error : false
  const loading = match ? result.loading : !!profile

  useEffect(() => {
    if (
      loading ||
      !items.some((item) => ['queued', 'running'].includes(latestVersion(item)?.stage ?? ''))
    )
      return
    const timer = window.setTimeout(reload, 1500)
    return () => window.clearTimeout(timer)
  }, [loading, items, reload])
  const pending = countDecisions(items, grants)

  return {
    items,
    error,
    loading,
    reload,
    pending,
    briefGate: match ? result.briefGate : undefined,
    nextFlow: match ? result.nextFlow : undefined,
    shop: match ? result.shop : undefined,
    profiles: match ? result.profiles : undefined,
    formAgent: match && result.formAgent,
  }
}

type Tone = 'default' | 'blocked' | 'held' | 'done' | 'active'
type IconKind = 'review' | 'tested' | 'held' | 'blocked' | 'selected' | 'ready' | 'running' | 'pool'

interface RowData {
  decision?: Decision
  context?: string
  project?: string
  id: string
  href: string
  title: string
  subtitle: string
  stageLabel: string
  tone: Tone
  icon: IconKind
  runId?: string | null
  lane?: Lane
  version?: number
  runIds?: string[]
  badge?: string
}

export function stageInfo(
  latest: EntryVersion,
  task?: TaskProjection,
  grants?: WorkIndexProps['grants'],
): { label: string; tone: Tone; icon: IconKind } {
  if (task?.state === 'unknown') return { label: 'Check record', tone: 'held', icon: 'held' }
  if (needsGrant(latest, grants)) return { label: 'Check grant', tone: 'held', icon: 'held' }
  if (task?.lane === 'verifying')
    return { label: 'Checking fixes', tone: 'active', icon: 'running' }
  if (latest.stage === 'selected' && latest.selection) {
    return { label: `Selected ${latest.selection.branch}`, tone: 'done', icon: 'selected' }
  }
  switch (latest.stage) {
    case 'review':
      if (latest.guidance?.answer === null)
        return { label: 'Answer question', tone: 'default', icon: 'held' }
      return { label: 'Review spec', tone: 'default', icon: 'review' }
    case 'tested':
      return { label: 'Choose result', tone: 'default', icon: 'tested' }
    case 'held':
      return { label: 'Needs investigation', tone: 'held', icon: 'held' }
    case 'blocked':
      return { label: 'Revision needed', tone: 'blocked', icon: 'blocked' }
    case 'approved':
      return { label: 'Approved · start run', tone: 'active', icon: 'ready' }
    case 'queued':
      return { label: 'Queued', tone: 'active', icon: 'running' }
    case 'running':
      return { label: 'Running', tone: 'active', icon: 'running' }
    default:
      return { label: latest.stage, tone: 'default', icon: 'review' }
  }
}

const ROW_ICONS: Record<IconKind, typeof ClipboardList> = {
  review: ClipboardList,
  tested: FlaskConical,
  held: HelpCircle,
  blocked: AlertTriangle,
  selected: CheckCircle2,
  ready: Rocket,
  running: Loader2,
  pool: Server,
}

export interface WorkIndexProps {
  grants?: { id: string; generation: number }[]
  computeAction?: string
  canCreate?: boolean
  profile?: string
  index: ReturnType<typeof useWorkIndex>
  view: 'fleet' | 'runs' | 'compute' | 'approvals'
}

function TaskBoard({ rows }: { rows: RowData[] }) {
  return (
    <div className="taskBoard" aria-label="Task board">
      {lanes.map((lane) => {
        const cards = rows.filter((r) => r.lane === lane)
        return (
          <section key={lane} data-lane={lane} aria-label={lane}>
            <h3>
              <i aria-hidden />
              {lane}
              <span>{cards.length}</span>
            </h3>
            {cards.map((r) => (
              <a className="taskTile" key={r.id} href={r.href} data-run-id={r.runId ?? undefined}>
                <span className="taskMeta">
                  <code>{shortId(r.id)}</code>v{r.version}
                </span>
                <strong>{r.title}</strong>
                <span className="taskRepo">
                  <GitBranch size={13} aria-hidden />
                  {r.project ?? 'vercel/ms'}
                </span>
                <span className={'taskHint taskHint--' + r.tone}>{r.stageLabel}</span>
                {!!r.runIds?.length && (
                  <span className="taskCount">
                    {r.runIds.length} {r.runIds.length === 1 ? 'run' : 'runs'} ·{' '}
                    {r.lane === 'done' ? 'Draft ready' : r.runId?.slice(3, 11)}
                  </span>
                )}
              </a>
            ))}
            {!cards.length && (
              <span className="taskVacant" aria-hidden>
                —
              </span>
            )}
          </section>
        )
      })}
    </div>
  )
}

export function WorkIndex({
  index,
  view,
  profile,
  canCreate,
  computeAction,
  grants,
}: WorkIndexProps) {
  const displayKey = 'relay.taskView.' + profile
  const [mode, setMode] = useState<'board' | 'list'>(() => {
    try {
      return sessionStorage.getItem(displayKey) === 'list' ? 'list' : 'board'
    } catch {
      return 'board'
    }
  })
  const taskView = view === 'runs'
  const choose = (mode: 'board' | 'list') => {
    setMode(mode)
    try {
      sessionStorage.setItem(displayKey, mode)
    } catch {
      /* Optional preference. */
    }
  }

  const [query, setQuery] = useState('')
  const { items, error, loading, reload } = index
  const pending = countDecisions(items, grants)

  const rows = useMemo<RowData[]>(() => {
    if (view === 'approvals') {
      const links = reviewLinks(items, grants)
      const entryMap = new Map(items.map((e) => [e.id, e]))
      const out: RowData[] = []
      for (const link of links) {
        const entry = entryMap.get(link.id)
        if (!entry) continue
        const latest = latestVersion(entry)
        if (!latest) continue
        const info = stageInfo(latest, entry.task, grants)
        out.push({
          id: link.id,
          href: link.href,
          title: link.title,
          subtitle: link.subtitle,
          version: latest.number,
          stageLabel: info.label,
          runId: latest.run_id,
          tone: info.tone,
          icon: info.icon,
        })
      }
      return out
    }
    if (view === 'compute') {
      const out: RowData[] = []
      for (const item of items) {
        const latest = latestVersion(item)
        if (!latest) continue
        out.push({
          id: item.id,
          href: taskHref(item),
          title: workTitle(item),
          subtitle: `${latest.pool_id} · gen ${latest.pool_generation} · v${latest.number}`,
          stageLabel: '',
          tone: 'default',
          icon: 'pool',
          badge: 'historical',
          runId: latest.run_id,
        })
      }
      return out
    }
    const list = view === 'fleet' ? [...items].sort((a, b) => priority(a) - priority(b)) : items
    const titleCounts = new Map<string, number>()
    for (const item of items) {
      titleCounts.set(item.title, (titleCounts.get(item.title) ?? 0) + 1)
    }
    const out: RowData[] = []
    for (const item of list) {
      const latest = latestVersion(item)
      if (!latest) continue
      const info = stageInfo(latest, item.task, grants)
      const dup = (titleCounts.get(item.title) ?? 0) > 1
      const task = item.task?.id === item.id ? item.task : undefined
      out.push({
        lane: task?.lane,
        project: task?.project,
        runIds: task?.run_ids,
        version: item.version,
        id: item.id,
        href: taskHref(item),
        title: workTitle(item),
        subtitle: task
          ? [
              task.project,
              shortId(item.id),
              'v' + item.version,
              task.run_ids.length + ' run' + (task.run_ids.length === 1 ? '' : 's'),
            ].join(' · ')
          : `${latest.pool_id} · v${latest.number}${dup ? ` · ${shortId(item.id)}` : ''}`,
        stageLabel: info.label,
        runId: latest.run_id,
        tone: info.tone,
        icon: info.icon,
      })
    }
    return out
  }, [items, view, grants])

  const grouped = view === 'fleet' || view === 'approvals'
  const boardAvailable = rows.every((r) => r.lane && lanes.includes(r.lane))
  const board = taskView && boardAvailable && mode === 'board'
  const showSearch = (view !== 'fleet' && rows.length >= 4) || (taskView && rows.length > 0)
  const trimmed = query.trim().toLowerCase()
  const filtered =
    showSearch && trimmed
      ? rows.filter(
          (r) =>
            r.title.toLowerCase().includes(trimmed) ||
            r.subtitle.toLowerCase().includes(trimmed) ||
            r.id.toLowerCase().includes(trimmed) ||
            r.runId?.toLowerCase().includes(trimmed) ||
            r.runIds?.some((id) => id.toLowerCase().includes(trimmed)) ||
            r.stageLabel.toLowerCase().includes(trimmed),
        )
      : rows

  const byId = new Map(items.map((item) => [item.id, item]))
  const decisions = grouped
    ? filtered.map((row) => {
        const item = byId.get(row.id)!
        const version = latestVersion(item)!
        const decision = decisionFor(item, grants)
        return {
          ...row,
          decision,
          context: contextFor(version, decision),
          href: decision && version.guidance ? row.href + '?v=' + version.number : row.href,
        }
      })
    : []
  const recent = decisions.filter((r) => !r.decision)
  const recentGroups = [
    { name: 'In progress', rows: recent.filter((r) => r.tone !== 'done') },
    {
      name: view === 'fleet' ? 'Recent results' : 'Completed reviews',
      rows: recent
        .filter((r) => r.tone === 'done')
        .slice(
          0,
          view === 'fleet'
            ? Math.max(0, 4 - pending - recent.filter((r) => r.tone !== 'done').length)
            : undefined,
        ),
    },
  ]
  const collections: { name: string; rows: RowData[] }[] = grouped
    ? [
        ...groups.map((name) => ({ name, rows: decisions.filter((r) => r.decision === name) })),
        ...recentGroups,
      ]
    : [{ name: '', rows: filtered }]

  if (!taskView && !loading && !error && rows.length === 0) return null

  const heading =
    view === 'approvals'
      ? 'Spec & result reviews'
      : view === 'compute'
        ? 'Task grants'
        : taskView
          ? 'Project tasks'
          : pending
            ? 'Needs you'
            : rows.every((row) => row.tone === 'done')
              ? 'Recent results'
              : 'Continue working'

  const showPending = pending > 0 && view !== 'compute'

  return (
    <section className="wi-section" aria-label={heading}>
      <div className="taskBar">
        <h2 className="wi-heading">
          <span>
            {view === 'approvals' && !pending && rows.length > 0 ? 'Completed reviews' : heading}
          </span>
          {showPending && (
            <span className="wi-count">
              {taskView ? (pending === 1 ? '1 needs review' : pending + ' need review') : pending}
            </span>
          )}
        </h2>
        {taskView && (
          <div className="taskControls">
            {boardAvailable && rows.length > 0 && (
              <div role="group" aria-label="Task view">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-pressed={board}
                  onClick={() => choose('board')}
                >
                  <Columns3 aria-hidden />
                  Board
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-pressed={!board}
                  onClick={() => choose('list')}
                >
                  <List aria-hidden />
                  List
                </Button>
              </div>
            )}
            {canCreate && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="default">
                    <Plus aria-hidden />
                    New task
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent
                  align="end"
                  sideOffset={8}
                  collisionPadding={12}
                  className="relayAccounts taskChooser"
                  aria-label="Choose a task"
                >
                  <DropdownMenuItem asChild>
                    <a href="#/tasks/new/orders" className="relayAccounts__item">
                      <FlaskConical aria-hidden size={16} />
                      <span>
                        Export filtered orders<small>Northwind Orders · Browser review</small>
                      </span>
                    </a>
                  </DropdownMenuItem>
                  <DropdownMenuItem asChild>
                    <a href="#/tasks/new" className="relayAccounts__item">
                      <GitBranch aria-hidden size={16} />
                      <span>
                        Support fortnight units<small>vercel/ms · Recorded repair</small>
                      </span>
                    </a>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        )}
      </div>
      {taskView && !loading && !error && !rows.length && (
        <div className="taskStart">
          <GitBranch size={18} aria-hidden />
          <div>
            <h3>No project tasks yet</h3>
            <p>
              {canCreate
                ? 'Choose a project to test a web app or compare two local library patches.'
                : 'A workspace owner or operator can create a task.'}
            </p>
          </div>
          {computeAction && (
            <a href="#/compute">
              {computeAction}
              <ArrowRight size={14} aria-hidden />
            </a>
          )}
          <a href="#/projects">
            View projects <ArrowRight size={14} aria-hidden />
          </a>
        </div>
      )}

      {error && (
        <div className="wi-error" role="alert">
          <AlertTriangle width={15} height={15} aria-hidden="true" />
          <span>Could not load project tasks.</span>
          <Button variant="plain" type="button" className="wi-retry" onClick={reload}>
            Retry
          </Button>
        </div>
      )}

      {loading && !items.length && <Loading rows={2}>Loading…</Loading>}

      {showSearch && !error && (
        <div className="wi-search">
          <Search className="wi-search-icon" width={14} height={14} aria-hidden="true" />
          <Input
            type="search"
            className="wi-search-input"
            placeholder="Filter by name, status or ID"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Filter tasks"
          />
        </div>
      )}

      {board && filtered.length > 0 && <TaskBoard rows={filtered} />}
      {!board && filtered.length > 0 && (
        <>
          {collections
            .filter((group) => group.rows.length)
            .map((group) => (
              <div key={group.name} className="wi-group">
                {group.name &&
                  (showPending || collections.filter((c) => c.rows.length).length > 1) && (
                    <h3>
                      {group.name} <span>{group.rows.length}</span>
                    </h3>
                  )}
                <div className="wi-list">
                  {group.rows.map((row) => {
                    const Icon = ROW_ICONS[row.icon]
                    return (
                      <a
                        key={row.id}
                        data-run-id={row.runId ?? undefined}
                        href={row.href}
                        className={`wi-row wi-row--${row.tone}`}
                      >
                        {(row.tone === 'blocked' || row.tone === 'held') && (
                          <span className="wi-accent" aria-hidden="true" />
                        )}
                        <span className="wi-row-icon">
                          <Icon
                            width={14}
                            height={14}
                            aria-hidden="true"
                            className={row.icon === 'running' ? 'wi-spin' : undefined}
                          />
                        </span>
                        <span className="wi-row-main">
                          <span className="wi-row-title">
                            {row.title}
                            {row.decision &&
                              view === 'approvals' &&
                              !row.subtitle.includes(' · v') && <small>v{row.version}</small>}
                          </span>
                          {row.decision && row.context && (
                            <span className="wi-context">{row.context}</span>
                          )}
                          <span className="wi-row-subtitle">
                            {row.subtitle}
                            {row.runId && ' · ' + row.runId.slice(0, 11)}
                          </span>
                        </span>
                        {row.badge && <Badge className="wi-badge">{row.badge}</Badge>}
                        {row.stageLabel && (
                          <StatusTag
                            tone={
                              row.tone === 'done'
                                ? 'positive'
                                : row.tone === 'blocked'
                                  ? 'danger'
                                  : row.tone === 'held'
                                    ? 'warning'
                                    : 'neutral'
                            }
                          >
                            {row.stageLabel}
                          </StatusTag>
                        )}
                        <ArrowRight
                          className="wi-row-arrow"
                          width={15}
                          height={15}
                          aria-hidden="true"
                        />
                      </a>
                    )
                  })}
                </div>
              </div>
            ))}
        </>
      )}

      {showSearch && trimmed && filtered.length === 0 && (
        <p className="wi-no-results">No matching tasks.</p>
      )}

      {view === 'fleet' && !error && items.length > 0 && (
        <a className="wi-more" href="#/tasks">
          <span>All tasks</span>
          <ArrowRight width={13} height={13} aria-hidden="true" />
        </a>
      )}
    </section>
  )
}
