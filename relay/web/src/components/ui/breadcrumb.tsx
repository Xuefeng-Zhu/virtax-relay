// Adapted from the shadcn/ui radix-nova breadcrumb example (MIT).
import * as React from 'react'
import { Slot } from '@radix-ui/react-slot'
import { ChevronRight } from 'lucide-react'

function Breadcrumb({ children, ...props }: React.ComponentProps<'nav'>) {
  return (
    <nav {...props} aria-label="Breadcrumb" data-slot="breadcrumb">
      {children}
    </nav>
  )
}

function BreadcrumbList({ children, ...props }: React.ComponentProps<'ol'>) {
  return (
    <ol {...props} data-slot="breadcrumb-list">
      {children}
    </ol>
  )
}

function BreadcrumbItem({ children, ...props }: React.ComponentProps<'li'>) {
  return (
    <li {...props} data-slot="breadcrumb-item">
      {children}
    </li>
  )
}

function BreadcrumbLink({
  asChild = false,
  children,
  ...props
}: React.ComponentProps<'a'> & { asChild?: boolean }) {
  const Comp = asChild ? Slot : 'a'

  return (
    <Comp {...props} data-slot="breadcrumb-link">
      {children}
    </Comp>
  )
}

function BreadcrumbPage({ children, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      {...props}
      data-slot="breadcrumb-page"
      role="link"
      aria-disabled="true"
      aria-current="page"
    >
      {children}
    </span>
  )
}

function BreadcrumbSeparator({ children, ...props }: React.ComponentProps<'li'>) {
  return (
    <li {...props} data-slot="breadcrumb-separator" role="presentation" aria-hidden="true">
      {children ?? <ChevronRight aria-hidden="true" />}
    </li>
  )
}

function Trail({
  items,
  className,
}: {
  items: {
    label: React.ReactNode
    href?: string
    ariaLabel?: string
  }[]
  className?: string
}) {
  return (
    <Breadcrumb className={className}>
      <BreadcrumbList>
        {items.map((item, index) => {
          const isLast = index === items.length - 1

          return (
            <React.Fragment key={index}>
              <BreadcrumbItem>
                {isLast ? (
                  <BreadcrumbPage aria-label={item.ariaLabel}>{item.label}</BreadcrumbPage>
                ) : !item.href ? (
                  <span>{item.label}</span>
                ) : (
                  <BreadcrumbLink href={item.href} aria-label={item.ariaLabel}>
                    {item.label}
                  </BreadcrumbLink>
                )}
              </BreadcrumbItem>
              {!isLast && <BreadcrumbSeparator />}
            </React.Fragment>
          )
        })}
      </BreadcrumbList>
    </Breadcrumb>
  )
}

export {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
  Trail,
}
