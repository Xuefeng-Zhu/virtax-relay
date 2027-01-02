import { useState } from 'react'
import { AddCompute, Compute } from '../src/Cloud'
import { useCreate, useRead } from '../src/hubApi'
import { Read } from '../src/HubShared'
import type { Change, Workspace } from '../src/workspace'

export default function GuestCompute() {
  const [adding, setAdding] = useState(false)
  const [readAt, read] = useState(Date.now)
  const result = useRead<Workspace>('/compute')
  const save = useCreate('/compute')
  function change(request: Change) {
    void save.submit(request.body, () => { setAdding(false); result.refresh() })
  }
  return <Read name="Compute" result={result}>{ws => <>
    {!adding && save.error && <p role="alert">{save.error}</p>}
    <Compute ws={ws} busy={save.disabled} add={() => setAdding(true)} change={change} />
    {adding && <AddCompute ws={ws} busy={save.disabled} error={save.error} close={() => setAdding(false)}
      refresh={() => read(Date.now())} readAt={readAt} change={change} />}
  </>}</Read>
}
