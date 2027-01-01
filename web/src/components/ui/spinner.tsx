// Adapted from the shadcn/ui radix-nova spinner example (MIT).
import * as React from 'react'
import { Loader2 } from 'lucide-react'

function Spinner(props: React.ComponentProps<'svg'>) {
  return <Loader2 {...props} data-slot="spinner" aria-hidden="true" />
}

export { Spinner }
