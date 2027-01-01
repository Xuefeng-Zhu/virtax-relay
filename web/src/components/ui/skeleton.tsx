// Adapted from the shadcn/ui radix-nova skeleton example (MIT).
import * as React from 'react'

import { Spinner } from './spinner'

function Skeleton(props: React.ComponentProps<'div'>) {
  return <div {...props} data-slot="skeleton" aria-hidden="true" />
}

function Loading({
  children,
  className,
  rows = 3,
}: {
  children: React.ReactNode
  className?: string
  rows?: number
}) {
  const rowCount = Number.isFinite(rows) ? Math.min(4, Math.max(0, Math.floor(rows))) : 0

  return (
    <div
      className={className}
      data-slot="loading"
      data-compact={!rowCount || undefined}
      role="status"
    >
      <span data-slot="loading-label">
        <Spinner />
        {children}
      </span>
      {Array.from({ length: rowCount }, (_, index) => (
        <Skeleton key={index} />
      ))}
    </div>
  )
}

export { Loading, Skeleton }
