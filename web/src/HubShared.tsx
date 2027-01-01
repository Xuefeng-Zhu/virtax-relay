import type { ReactNode } from 'react'
import { ChevronRight, RefreshCw } from 'lucide-react'
import { Button } from './components/ui/button'
import { Badge } from './components/ui/badge'
import { Loading } from './components/ui/skeleton'
import { EmptyState, ErrorState } from './ui'
import { statusTone } from './status'
import { label, useHub, useRead, version, type Item } from './hubApi'

export function Status({ value }: { value: string }) {
  const variant = ['healthy', 'deployed', 'merged', 'accepted'].includes(value) ? 'positive' :
    ['P0', 'P1'].includes(value) ? 'danger' :
    ['queued', 'planning', 'executing', 'delivering'].includes(value) ? 'info' : statusTone(value)
  return <Badge variant={variant}>{label(value)}</Badge>
}

export function Head({ title, note, children }: { title: string; note?: ReactNode; children?: ReactNode }) {
  return <header className="hubHead">
    <div><h1>{title}</h1>{note && <p>{note}</p>}</div>
    {children && <div className="hubTools">{children}</div>}
  </header>
}

export function Refresh({ name, onClick }: { name: string; onClick: () => void }) {
  return <Button size="icon-sm" variant="ghost" aria-label={'Refresh ' + name} onClick={onClick}>
    <RefreshCw size={16} />
  </Button>
}

export function Read<T>({ name, result, children }: {
  name: string; result: ReturnType<typeof useRead<T>>; children: (data: T) => ReactNode
}) {
  if (result.error) return <ErrorState compact title={name + ' unavailable'} description={result.error}
    action={<Button onClick={result.refresh}>Retry</Button>} />
  if (!result.data) return <Loading rows={2}>Loading {name.toLowerCase()}</Loading>
  return children(result.data)
}

export function Rows({ items, href, empty, note, active }: {
  items: Item[]; href: (item: Item) => string; empty: string; note?: (item: Item) => ReactNode; active?: string
}) {
  if (!items.length) return <EmptyState compact title={empty} />
  return <div className="hubRows">{items.map((item) => (
    <a key={item.id} href={href(item)} aria-current={item.id === active ? 'true' : undefined}>
      <div><strong>{item.name}</strong><small>{note ? note(item) : item.reason || item.description || item.kind}</small></div>
      <code>{version(item.version)}</code>
      <Status value={item.health || item.status} />
      <ChevronRight size={15} aria-hidden />
    </a>
  ))}</div>
}

export function Facts({ data }: { data: [string, ReactNode][] }) {
  return <dl className="hubFacts">{data.map(([name, value]) => (
    <div key={name}><dt>{name}</dt><dd>{value || 'Not reported'}</dd></div>
  ))}</dl>
}

export function Submit({ pending, disabled, error, unknown, text }: {
  pending: boolean; disabled: boolean; error: string; unknown: boolean; text: string
}) {
  const { refresh } = useHub()
  return <>
    {error && <p role="alert">{error}</p>}
    {unknown ? <Button onClick={refresh}>Check list</Button> :
      <Button type="submit" variant="default" disabled={disabled}>{pending ? 'Saving…' : text}</Button>}
  </>
}
