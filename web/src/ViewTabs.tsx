import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Tabs, TabsList, TabsTrigger, TabsContent } from './components/ui/tabs'

type ViewTabsProps = {
  label: string
  tabs: { id: string; label: string; content: ReactNode }[]
  listClass: string
  tabClass: string
  activeClass: string
  common?: ReactNode
  panelClass?: string
}

export function ViewTabs({
  label,
  tabs,
  listClass,
  tabClass,
  activeClass,
  common,
  panelClass,
}: ViewTabsProps) {
  const [selected, setSelected] = useState(tabs[0]?.id ?? '')
  const activeId = tabs.some((tab) => tab.id === selected) ? selected : (tabs[0]?.id ?? '')

  useEffect(() => {
    if (selected !== activeId) setSelected(activeId)
  }, [activeId, selected])

  return (
    <Tabs className="ruiTabs" value={activeId} onValueChange={setSelected}>
      <TabsList className={listClass} aria-label={label}>
        {tabs.map((tab) => (
          <TabsTrigger
            key={tab.id}
            type="button"
            value={tab.id}
            className={activeId === tab.id ? `${tabClass} ${activeClass}` : tabClass}
          >
            {tab.label}
          </TabsTrigger>
        ))}
      </TabsList>
      {common}
      {tabs.map((tab) => (
        <TabsContent key={tab.id} value={tab.id} className={panelClass}>
          {activeId === tab.id ? tab.content : null}
        </TabsContent>
      ))}
    </Tabs>
  )
}
