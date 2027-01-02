import { useEffect, useRef, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { Button } from './components/ui/button'
import { Textarea } from './components/ui/textarea'
import { Submit } from './HubShared'
import {
  guestMode, accessLost, errorMessage, previewTicket, useCreate, useHub, version, type Candidate, type Detail, type Project,
} from './hubApi'

function Launch({ project, id, digest, title }: {
  project: Project; id: string; digest?: string; title: string
}) {
  const { online, token, signOut } = useHub()
  const [pending, setPending] = useState<'checking' | 'waking' | null>(null)
  const [error, setError] = useState('')
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [project.id, id, digest, token, online])

  async function launch() {
    if (running.current || !online) return
    const popup = window.open('', '_blank')
    if (!popup) return setError('Allow new tabs to open a preview.')
    popup.opener = null
    const doc = popup.document
    doc.title = 'Opening preview · Relay'
    doc.body.textContent = 'Checking project access…'
    const controller = new AbortController()
    let departed = false
    const cancel = () => { departed = true; controller.abort() }
    popup.addEventListener('pagehide', cancel, { once: true, signal: controller.signal })
    running.current = controller
    setPending('checking')
    setError('')
    try {
      const { origin, ticket } = await previewTicket(token, project.id, id, digest, controller.signal, () => {
        if (popup.closed) return cancel()
        setPending('waking')
        doc.body.textContent = 'Starting the shared preview… This tab will open it when ready.'
      })
      if (popup.closed) return
      const host = new URL(origin)
      if (controller.signal.aborted || host.protocol !== 'https:' || host.origin !== origin ||
        location.origin === origin || !/^[a-f0-9]{48}\./.test(host.hostname)) throw new Error()
      // Ticket exchange is a one-time POST. The member's bearer token never leaves this origin.
      const policy = doc.createElement('meta')
      policy.name = 'referrer'
      policy.content = 'origin'
      doc.head.append(policy)
      const form = doc.createElement('form')
      form.method = 'POST'
      form.action = origin + '/__relay/redeem'
      const field = doc.createElement('input')
      field.type = 'hidden'
      field.name = 'ticket'
      field.value = ticket
      form.append(field)
      doc.body.replaceChildren(form)
      form.submit()
    } catch (e) {
      if (!departed) popup.close()
      if (controller.signal.aborted) return
      if (accessLost(e)) return signOut('Your access changed. Sign in again.')
      setError(errorMessage(e))
    } finally {
      controller.abort()
      running.current = null
      setPending(null)
    }
  }
  return <>
    <Button aria-busy={!!pending} disabled={!!pending || !online} onClick={() => void launch()}>
      {title}<ExternalLink size={14} />
    </Button>
    {pending === 'waking' && <p role="status">Starting the shared preview…</p>}
    {error && <p role="alert">{error}</p>}
  </>
}

function Comments({ project, candidate, readOnly }: { project: Project; candidate: Candidate; readOnly: boolean }) {
  const submit = useCreate('/projects/' + project.id + '/preview/fixed/' + candidate.id + '/comments')
  const { refresh } = useHub()
  const [text, setText] = useState('')
  return <>
    <h3>Feedback · {version(candidate.version)}</h3>
    {candidate.comments?.map((message, i) => <div key={i} className="hubComment">
      <p><strong>{message.name}</strong> · <time>{message.timestamp}</time></p>
      <p>{message.message}</p>
    </div>)}
    {!readOnly && <form className="hubForm" onSubmit={(e) => {
      e.preventDefault()
      if (text.trim()) void submit.submit({
        version: candidate.version, digest: candidate.digest, message: text.trim(),
      }, refresh)
    }}>
      <label>Build feedback<Textarea required value={text} maxLength={2000} disabled={submit.disabled}
        onChange={(e) => setText(e.target.value)} /></label>
      <Submit {...submit} text="Post feedback" />
    </form>}
  </>
}

export function HubPreview({ project, record, candidate }: {
  project: Project; record: Detail; candidate?: Candidate
}) {
  const archived = !!record.expires_at || record.status === 'archived'
  const closed = archived || record.status === 'merged' || record.status === 'abandoned'
  const paused = ['suspended', 'suspending', 'syncing', 'resuming'].includes(record.status)
  return <>
    {guestMode() && candidate && !paused && <section className="hubTimeline" aria-label="Sample preview">
      <h3>Northwind Orders · Preview</h3>
      <p className="hubNote">GET /orders · 200 OK · replay</p>
      <pre>{candidate.diff?.includes('enqueue') ? '7101   Shipped    1 dispatch\n7102   Shipped    1 dispatch' :
        JSON.stringify({ orders: [[1121, 'shipped'], [1122, 'pending']], shipped_count: 1 }, null, 2)}</pre>
    </section>}
    {closed ? <p className="hubNote">{archived
      ? 'Archived build. Available copies appear in the Agent pane.'
      : 'Task closed. Waiting for the environment archive.'}</p> :
    <div className="hubTools">
      {guestMode() && candidate && !paused && <Button asChild><a href={'/app#/p/' + project.id + '/tasks/' + record.id + '?candidate=' + candidate.id}
        target="_blank" rel="noopener noreferrer">Open build <ExternalLink /></a></Button>}
      {!guestMode() && record.live_preview && !paused &&
        <Launch project={project} id={record.id} title="Live development" />}
      {!guestMode() && candidate?.preview &&
        <Launch key={candidate.id} project={project} id={candidate.id} digest={candidate.digest}
          title={'Review ' + version(candidate.version)} />}
    </div>}
    {!guestMode() && !closed && candidate?.preview && <p className="hubNote">
      Project reviewers share this build and can see each other’s data changes.
    </p>}
    {!closed && candidate?.shared && !candidate.preview && <p role="status">Preview gateway unavailable.</p>}
    {candidate?.shared && <Comments key={candidate.id} project={project} candidate={candidate} readOnly={closed} />}
  </>
}
