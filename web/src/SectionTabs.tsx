import type { ReactNode } from 'react'
import { Tabs, TabsList, TabsTrigger, TabsContent } from './components/ui/tabs'

export interface SectionTabsItem<T extends string> {
  id: T
  label: ReactNode
  disabled?: boolean
}

export interface SectionTabsProps<T extends string> {
  label: string
  value: T
  onChange: (tab: T) => void
  items: readonly SectionTabsItem<T>[]
  children: ReactNode
  extra?: ReactNode
  listClass?: string
  triggerClass?: string
}

export function SectionTabs<T extends string>({
  label,
  value,
  onChange,
  items,
  children,
  extra,
  listClass = 'tabs',
  triggerClass,
}: SectionTabsProps<T>) {
  const handleValueChange = (next: string) => {
    const item = items.find((entry) => entry.id === next)
    if (!item || item.disabled) return
    onChange(item.id)
  }

  const list = (
    <TabsList variant="line" className={listClass} aria-label={label}>
      {items.map((item) => (
        <TabsTrigger
          key={item.id}
          value={item.id}
          disabled={item.disabled}
          className={triggerClass}
        >
          {item.label}
        </TabsTrigger>
      ))}
    </TabsList>
  )

  return (
    <Tabs value={value} onValueChange={handleValueChange} className="relaySections">
      {/* An explicitly empty tool slot must not remount the list on an arrow key. */}
      {extra !== undefined ? (
        <div className="relaySectionTools">
          {list}
          {extra}
        </div>
      ) : (
        list
      )}
      {items.map((item) => (
        <TabsContent key={item.id} value={item.id}>
          {item.id === value ? children : null}
        </TabsContent>
      ))}
    </Tabs>
  )
}
