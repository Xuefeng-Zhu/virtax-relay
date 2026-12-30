import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { CheckCircle2, XCircle } from 'lucide-react'
import './ui.css'

type ButtonVariant = 'primary' | 'secondary' | 'quiet'
type ButtonSize = 'sm' | 'md' | 'lg'

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant
  size?: ButtonSize
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = 'primary', size = 'md', className, type = 'button', ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={['ruiButton', `ruiButton--${variant}`, `ruiButton--${size}`, className]
        .filter(Boolean)
        .join(' ')}
      {...rest}
    />
  )
})

export interface StatusTagProps {
  tone?: 'neutral' | 'positive' | 'warning' | 'danger'
  icon?: ReactNode
  children: ReactNode
  className?: string
}

export function StatusTag({ tone = 'neutral', icon, children, className }: StatusTagProps) {
  return (
    <span
      className={['ruiStatusTag', `ruiStatusTag--${tone}`, className].filter(Boolean).join(' ')}
    >
      {icon}
      {children}
    </span>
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
      <table>
        <thead>
          <tr>
            {headers.map((h, i) => (
              <th key={i} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              {row.cells.map((cell, i) =>
                i === 0 ? (
                  <th
                    key={i}
                    scope="row"
                    className={highlight.includes(i) ? 'ruiTable__hl' : undefined}
                  >
                    {cell}
                  </th>
                ) : (
                  <td key={i} className={highlight.includes(i) ? 'ruiTable__hl' : undefined}>
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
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
  title: string
  description?: ReactNode
  icon?: ReactNode
  action?: ReactNode
}

export function EmptyState({ title, description, icon, action }: EmptyStateProps) {
  return (
    <section className="ruiEmpty">
      {icon ? <div className="ruiEmpty__icon">{icon}</div> : null}
      <h2>{title}</h2>
      {description ? <p>{description}</p> : null}
      {action ? <div className="ruiEmpty__action">{action}</div> : null}
    </section>
  )
}
