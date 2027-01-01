// Adapted from shadcn/ui (MIT), radix-nova.

import * as TabsPrimitive from '@radix-ui/react-tabs'
import type { ComponentProps } from 'react'

function Tabs({ orientation = 'horizontal', ...props }: ComponentProps<typeof TabsPrimitive.Root>) {
  return (
    <TabsPrimitive.Root
      data-slot="tabs"
      data-orientation={orientation}
      orientation={orientation}
      {...props}
    />
  )
}

function TabsList({
  variant = 'line',
  ...props
}: ComponentProps<typeof TabsPrimitive.List> & {
  variant?: 'default' | 'line'
}) {
  return <TabsPrimitive.List data-slot="tabs-list" data-variant={variant} {...props} />
}

function TabsTrigger(props: ComponentProps<typeof TabsPrimitive.Trigger>) {
  return <TabsPrimitive.Trigger data-slot="tabs-trigger" {...props} />
}

function TabsContent(props: ComponentProps<typeof TabsPrimitive.Content>) {
  return <TabsPrimitive.Content data-slot="tabs-content" {...props} />
}

export { Tabs, TabsList, TabsTrigger, TabsContent }
