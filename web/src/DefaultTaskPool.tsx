import { useState } from 'react'
import { NativeSelect, NativeSelectOption } from './components/ui/native-select'
import { grantKey, preferredPool, savedCompute, saveCompute } from './defaultCompute'
import type { Pool } from './workspace'
import './defaultTaskPool.css'

export function DefaultTaskPool({ profile, ready, busy }: {
  profile: string
  ready: readonly Pool[]
  busy: boolean
}) {
  const [saved, setSaved] = useState(() => savedCompute(profile))
  const [error, setError] = useState(false)
  const current = preferredPool(profile, ready)
  const stale = !!saved && !ready.some((pool) => grantKey(pool) === saved)
  if (!ready.length && !saved) return null
  return (
    <section className="defaultTaskPool">
      <div>
        <label htmlFor="task-default">Default compute for new tasks</label>
        <p role="status">
          {error ? 'Browser storage is unavailable. New tasks use automatic selection.'
            : stale ? 'The saved grant changed. Choose a current pool or reset to automatic.'
              : 'Saved for this profile in this browser. A required blueprint pool takes priority.'}
        </p>
      </div>
      <NativeSelect id="task-default" value={saved} disabled={busy} onChange={(event) => {
        const value = event.target.value
        const choice = ready.find((pool) => grantKey(pool) === value)
        if (value && !choice) return
        const ok = saveCompute(profile, choice)
        setError(!ok)
        if (ok) setSaved(value)
      }}>
        {stale && <NativeSelectOption value={saved} disabled>Previous grant unavailable</NativeSelectOption>}
        <NativeSelectOption value="">Automatic{!saved && current ? ' · ' + current.name : ''}</NativeSelectOption>
        {ready.map((p) => <NativeSelectOption key={p.id} value={grantKey(p)}>{p.name}</NativeSelectOption>)}
      </NativeSelect>
    </section>
  )
}
