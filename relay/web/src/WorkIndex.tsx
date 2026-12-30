import { Loading } from './components/ui/skeleton'
import { Badge } from './components/ui/badge'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import './workIndex.css'
import { StatusTag } from './ui'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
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

export interface EntryVersion {
  number: number
  stage: string
  pool_id: string
  pool_generation: number
  run_id: string | null
  selection: { branch: string; sha256: string } | null
}

export interface Entry {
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

const PENDING_STAGES = new Set(['review', 'tested', 'held', 'blocked'])

export function latestVersion(entry: Entry): EntryVersion | undefined {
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
  return item.title === 'Parse fortnight durations' ? 'Support fortnight units' : item.title
}

export function isReview(item: Entry) {
  const latest = latestVersion(item)
  return (
    !!latest &&
    (PENDING_STAGES.has(latest.stage) || (latest.stage === 'selected' && latest.selection != null))
  )
}

export function reviewLinks(items: Entry[]): ReviewLink[] {
  const titleCounts = new Map<string, number>()
  for (const item of items) {
    titleCounts.set(item.title, (titleCounts.get(item.title) ?? 0) + 1)
  }
  const links: ReviewLink[] = []
  for (const item of items) {
    const latest = latestVersion(item)
    if (!latest) continue
    if (!isReview(item)) continue
    const hasSelection = latest.stage === 'selected' && latest.selection != null
    const dup = (titleCounts.get(item.title) ?? 0) > 1
    links.push({
      id: item.id,
      title: workTitle(item),
      subtitle: dup ? `vercel/ms · v${latest.number} · ${shortId(item.id)}` : 'vercel/ms',
      href: `#/projects/workstreams/${item.id}`,
      done: hasSelection,
    })
  }
  return links.sort((a, b) => Number(a.done) - Number(b.done))
}

export function useWorkIndex(profile: string | undefined, routeKey: string) {
  const [result, setResult] = useState<{
    profile: string | undefined
    items: Entry[]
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
      error: false,
      loading: true,
    }))
    fetch('/api/workstreams', {
      headers: { 'X-Relay-Profile': profile },
      signal: controller.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json() as Promise<{ items: Entry[] }>
      })
      .then((data) => {
        if (controller.signal.aborted || profileRef.current !== profile) return
        setResult({ profile, items: data.items, error: false, loading: false })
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
  const pending = useMemo(() => {
    let count = 0
    for (const item of items) {
      const latest = latestVersion(item)
      if (latest && PENDING_STAGES.has(latest.stage)) count++
    }
    return count
  }, [items])

  return { items, error, loading, reload, pending }
}

type Tone = 'default' | 'blocked' | 'held' | 'done' | 'active'
type IconKind = 'review' | 'tested' | 'held' | 'blocked' | 'selected' | 'ready' | 'running' | 'pool'

interface RowData {
  id: string
  href: string
  title: string
  subtitle: string
  stageLabel: string
  tone: Tone
  icon: IconKind
  runId?: string | null
  badge?: string
}

export function stageInfo(latest: EntryVersion): { label: string; tone: Tone; icon: IconKind } {
  if (latest.selection) {
    return { label: `Selected ${latest.selection.branch}`, tone: 'done', icon: 'selected' }
  }
  switch (latest.stage) {
    case 'review':
      return { label: 'Review spec', tone: 'default', icon: 'review' }
    case 'tested':
      return { label: 'Choose result', tone: 'default', icon: 'tested' }
    case 'held':
      return { label: 'Needs investigation', tone: 'held', icon: 'held' }
    case 'blocked':
      return { label: 'Revision needed', tone: 'blocked', icon: 'blocked' }
    case 'approved':
      return { label: 'Spec approved', tone: 'active', icon: 'ready' }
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
  index: ReturnType<typeof useWorkIndex>
  view: 'fleet' | 'runs' | 'compute' | 'approvals'
}

export function WorkIndex({ index, view }: WorkIndexProps) {
  const [query, setQuery] = useState('')
  const { items, error, loading, reload, pending } = index

  const rows = useMemo<RowData[]>(() => {
    if (view === 'approvals') {
      const links = reviewLinks(items)
      const entryMap = new Map(items.map((e) => [e.id, e]))
      const out: RowData[] = []
      for (const link of links) {
        const entry = entryMap.get(link.id)
        if (!entry) continue
        const latest = latestVersion(entry)
        if (!latest) continue
        const info = stageInfo(latest)
        out.push({
          id: link.id,
          href: link.href,
          title: link.title,
          subtitle: link.subtitle,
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
          href: `#/projects/workstreams/${item.id}`,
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
    const list = view === 'fleet' ? items.slice(0, 4) : items
    const titleCounts = new Map<string, number>()
    for (const item of items) {
      titleCounts.set(item.title, (titleCounts.get(item.title) ?? 0) + 1)
    }
    const out: RowData[] = []
    for (const item of list) {
      const latest = latestVersion(item)
      if (!latest) continue
      const info = stageInfo(latest)
      const dup = (titleCounts.get(item.title) ?? 0) > 1
      out.push({
        id: item.id,
        href: `#/projects/workstreams/${item.id}`,
        title: workTitle(item),
        subtitle: `${latest.pool_id} · v${latest.number}${dup ? ` · ${shortId(item.id)}` : ''}`,
        stageLabel: info.label,
        runId: latest.run_id,
        tone: info.tone,
        icon: info.icon,
      })
    }
    return out
  }, [items, view])

  const showSearch = rows.length >= 4
  const trimmed = query.trim().toLowerCase()
  const filtered =
    showSearch && trimmed
      ? rows.filter(
          (r) =>
            r.title.toLowerCase().includes(trimmed) ||
            r.subtitle.toLowerCase().includes(trimmed) ||
            r.id.toLowerCase().includes(trimmed) ||
            r.runId?.toLowerCase().includes(trimmed) ||
            r.stageLabel.toLowerCase().includes(trimmed),
        )
      : rows

  if (!loading && !error && rows.length === 0) return null

  const heading =
    view === 'approvals'
      ? 'Spec & result reviews'
      : view === 'compute'
        ? 'Workstream grants'
        : 'Workstreams'

  const showPending = pending > 0 && view !== 'compute'

  return (
    <section className="wi-section" aria-label={heading}>
      <h2 className="wi-heading">
        <span>
          {view === 'approvals' && !pending && rows.length > 0 ? 'Completed reviews' : heading}
        </span>
        {showPending && <span className="wi-count">{pending}</span>}
      </h2>

      {error && (
        <div className="wi-error" role="alert">
          <AlertTriangle width={15} height={15} aria-hidden="true" />
          <span>Could not load workstreams.</span>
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
            aria-label="Filter workstreams"
          />
        </div>
      )}

      {filtered.length > 0 && (
        <div className="wi-list">
          {filtered.map((row) => {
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
                  <span className="wi-row-title">{row.title}</span>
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
                <ArrowRight className="wi-row-arrow" width={15} height={15} aria-hidden="true" />
              </a>
            )
          })}
        </div>
      )}

      {showSearch && trimmed && filtered.length === 0 && (
        <p className="wi-no-results">No matching workstreams.</p>
      )}

      {view === 'fleet' && !error && items.length > 0 && (
        <a className="wi-more" href="#/runs">
          <span>All workstreams</span>
          <ArrowRight width={13} height={13} aria-hidden="true" />
        </a>
      )}
    </section>
  )
}
