import {
  Table,
  TableCell,
  TableHead,
  TableHeader,
  TableRowHeader,
  TableRow,
  TableBody,
} from './components/ui/table'
import type { ReactNode } from 'react'
import { Badge } from './components/ui/badge'
import { CheckCircle2, CircleAlert, Inbox, XCircle } from 'lucide-react'
import './ui.css'

export interface StatusTagProps {
  tone?: 'neutral' | 'positive' | 'warning' | 'danger'
  icon?: ReactNode
  children: ReactNode
  className?: string
}

export function StatusTag({ tone = 'neutral', icon, children, className }: StatusTagProps) {
  return (
    <Badge variant={tone} className={className}>
      {icon}
      {children}
    </Badge>
  )
}

export interface PageHeadingProps {
  title: string
  description?: ReactNode
  actions?: ReactNode
  className?: string
  children?: ReactNode
}

export function PageHeading({
  title,
  description,
  actions,
  className,
  children,
}: PageHeadingProps) {
  return (
    <div className={['ruiHeading', className].filter(Boolean).join(' ')}>
      <div className="ruiHeading__text">
        <h1>{title}</h1>
        {description ? <p>{description}</p> : null}
      </div>
      {actions ? <div className="ruiHeading__actions">{actions}</div> : null}
      {children}
    </div>
  )
}

export interface CheckTableProps {
  headers: ReactNode[]
  rows: { key: string; cells: ReactNode[] }[]
  label: string
  className?: string
  highlight?: number[]
}

export function CheckTable({ headers, rows, label, className, highlight = [] }: CheckTableProps) {
  return (
    <div
      className={['ruiTable', className].filter(Boolean).join(' ')}
      tabIndex={0}
      role="region"
      aria-label={label}
    >
      <Table>
        <TableHeader>
          <TableRow>
            {headers.map((h, i) => (
              <TableHead key={i} scope="col">
                {h}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.key}>
              {row.cells.map((cell, i) =>
                i === 0 ? (
                  <TableRowHeader
                    key={i}
                    scope="row"
                    className={highlight.includes(i) ? 'ruiTable__hl' : undefined}
                  >
                    {cell}
                  </TableRowHeader>
                ) : (
                  <TableCell key={i} className={highlight.includes(i) ? 'ruiTable__hl' : undefined}>
                    {cell}
                  </TableCell>
                ),
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

export interface CheckMarkProps {
  passed: boolean
  failure?: ReactNode
  label?: string
}

export function CheckMark({ passed, failure, label }: CheckMarkProps) {
  return (
    <span className={`ruiCheckMark ruiCheckMark--${passed ? 'pass' : 'fail'}`}>
      {passed ? (
        <CheckCircle2 size={21} aria-hidden="true" />
      ) : (
        <XCircle size={21} aria-hidden="true" />
      )}
      <span className="ruiSrOnly">
        {passed ? 'Passed' : 'Failed'}
        {label ? `: ${label}` : ''}
      </span>
      {label ? <span aria-hidden="true">{label}</span> : null}
      {!passed && failure ? <span className="ruiCheckMark__failure">{failure}</span> : null}
    </span>
  )
}

export interface EmptyStateProps {
  title: ReactNode
  description?: ReactNode
  icon?: ReactNode
  action?: ReactNode
  className?: string
  compact?: boolean
  page?: boolean
}

function StateMessage({
  title,
  description,
  icon,
  action,
  className = '',
  compact,
  page,
  error,
}: EmptyStateProps & { error?: boolean }) {
  const Container = compact ? 'div' : 'section'
  const Title = compact ? 'strong' : page ? 'h1' : 'h2'
  return (
    <Container
      className={('ruiState ' + className).trim()}
      data-slot={error ? 'error-state' : 'empty-state'}
      data-compact={compact || undefined}
      role={error ? 'alert' : undefined}
    >
      <span className="ruiState__icon" aria-hidden="true">
        {icon ?? (error ? <CircleAlert /> : <Inbox />)}
      </span>
      <div className="ruiState__body">
        <Title className="ruiState__title">{title}</Title>
        {description && <p className="ruiState__description">{description}</p>}
      </div>
      {action && <div className="ruiState__action">{action}</div>}
    </Container>
  )
}

export function EmptyState(props: EmptyStateProps) {
  return <StateMessage {...props} />
}

export function ErrorState(props: EmptyStateProps) {
  return <StateMessage {...props} error />
}
