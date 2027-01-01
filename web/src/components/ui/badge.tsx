// Adapted from shadcn/ui (MIT), radix-nova.
import { Slot } from '@radix-ui/react-slot'
import type { ComponentProps } from 'react'

export type BadgeVariant = 'neutral' | 'positive' | 'warning' | 'danger' | 'info' | 'outline'

type BadgeProps = ComponentProps<'span'> & {
  variant?: BadgeVariant
  asChild?: boolean
}

function Badge({ variant = 'neutral', asChild = false, ...props }: BadgeProps) {
  const Comp = asChild ? Slot : 'span'

  return <Comp data-slot="badge" data-variant={variant} {...props} />
}

export { Badge }
