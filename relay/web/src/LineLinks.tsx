import { useEffect, useState } from 'react'

type Version = {
  number: number
  stage: string
  run_id: string | null
  pool_id: string
  pool_generation: number
  selection: { branch: string; sha256: string } | null
}

type Stream = {
  id: string
  title: string
  version: number
  versions: Version[]
}

export function LineLinks({
  profile,
  view,
}: {
  profile: string
  view: 'runs' | 'approvals' | 'compute'
}) {
  const [streams, setStreams] = useState<Stream[]>([])

  useEffect(() => {
    let cancelled = false
    setStreams([])
    fetch('/api/workstreams', {
      headers: { 'X-Relay-Profile': profile },
    })
      .then((r) => (r.ok ? r.json() : { items: [] }))
      .then((data: { items: Stream[] }) => {
        if (!cancelled) setStreams(data.items ?? [])
      })
      .catch(() => {
        if (!cancelled) setStreams([])
      })
    return () => {
      cancelled = true
    }
  }, [profile])

  const relevant = streams.filter((s) => {
    const latest = s.versions.find((v) => v.number === s.version)
    if (!latest) return false
    if (view === 'runs') return latest.run_id != null
    if (view === 'approvals') {
      return (
        latest.stage === 'review' ||
        latest.stage === 'tested' ||
        latest.stage === 'approved' ||
        latest.stage === 'selected' ||
        latest.selection != null
      )
    }
    return latest.pool_id != null
  })

  if (relevant.length === 0) return null

  const label =
    view === 'runs'
      ? `Workstream runs (${relevant.length})`
      : view === 'approvals'
        ? `Spec & result reviews (${relevant.length})`
        : `Workstream grants (${relevant.length})`

  const shortId = (id: string) => id.slice(0, 8)

  return (
    <details
      style={{
        fontSize: 11,
        lineHeight: 1.5,
        color: '#555',
        borderTop: '1px solid #e5e5e5',
        padding: '4px 0',
      }}
    >
      <summary style={{ cursor: 'pointer', userSelect: 'none' }}>{label}</summary>
      <div style={{ padding: '4px 0 2px 12px' }}>
        {relevant.map((s) => {
          const latest = s.versions.find((v) => v.number === s.version)!
          const href = `#/projects/workstreams/${s.id}`
          let detail: string
          if (view === 'runs') {
            detail = `run ${latest.run_id} · ${latest.stage}`
          } else if (view === 'approvals') {
            if (latest.stage === 'review') detail = 'spec review'
            else if (latest.stage === 'tested') detail = 'tested → choose result'
            else detail = `${latest.stage} decision history`
          } else {
            detail = `pool ${shortId(latest.pool_id)} gen ${latest.pool_generation} (recorded only)`
          }
          return (
            <div key={s.id} style={{ marginBottom: 2 }}>
              <a href={href} style={{ color: '#0366d6', textDecoration: 'none' }}>
                {s.title} v{s.version}
              </a>
              <span style={{ color: '#999' }}>
                {' '}
                · {shortId(s.id)} · {detail}
              </span>
            </div>
          )
        })}
      </div>
    </details>
  )
}
