// Adapted from shadcn/ui (MIT), radix-nova.
import { Slot } from '@radix-ui/react-slot'
import type { ComponentProps } from 'react'

export type ButtonVariant =
  'default' | 'outline' | 'secondary' | 'ghost' | 'destructive' | 'link' | 'plain'

export type ButtonSize = 'default' | 'xs' | 'sm' | 'lg' | 'icon' | 'icon-sm'

export type ButtonProps = ComponentProps<'button'> & {
  variant?: ButtonVariant
  size?: ButtonSize
  asChild?: boolean
}

function Button({ variant = 'outline', size = 'default', asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : 'button'
  const defaultTypeProps = !asChild && props.type === undefined ? { type: 'button' as const } : {}

  return (
    <Comp
      data-slot="button"
      data-variant={variant}
      data-size={size}
      {...props}
      {...defaultTypeProps}
    />
  )
}

export { Button }
