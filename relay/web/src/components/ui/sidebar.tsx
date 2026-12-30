'use client'

// Adapted from the shadcn/ui radix-nova sidebar example (MIT).
import * as React from 'react'
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react'

import { Button } from './button'

const SIDEBAR_STORAGE_KEY = 'relay.sidebar.v1'

type SidebarContextValue = {
  open: boolean
  toggleSidebar: () => void
}

const SidebarContext = React.createContext<SidebarContextValue | null>(null)

function readOpenPreference(): boolean {
  if (typeof window === 'undefined') {
    return true
  }

  try {
    const preference = window.localStorage.getItem(SIDEBAR_STORAGE_KEY)
    if (preference === 'false' || preference === 'collapsed') {
      return false
    }
    if (preference === 'true' || preference === 'expanded') {
      return true
    }
  } catch {
    // Storage can be unavailable because of browser privacy settings.
  }

  return true
}

function useSidebar(): SidebarContextValue {
  const context = React.useContext(SidebarContext)
  if (!context) {
    throw new Error('useSidebar must be used within a SidebarProvider.')
  }
  return context
}

function SidebarProvider({ children, ...props }: React.ComponentProps<'div'>) {
  const [open, setOpen] = React.useState(readOpenPreference)

  React.useEffect(() => {
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(open))
    } catch {
      // The sidebar remains functional when storage is unavailable.
    }
  }, [open])

  const toggleSidebar = React.useCallback(() => {
    setOpen((currentOpen) => !currentOpen)
  }, [])

  const contextValue = React.useMemo(() => ({ open, toggleSidebar }), [open, toggleSidebar])

  return (
    <SidebarContext.Provider value={contextValue}>
      <div {...props} data-slot="sidebar-wrapper" data-state={open ? 'expanded' : 'collapsed'}>
        {children}
      </div>
    </SidebarContext.Provider>
  )
}

function Sidebar({ children, ...props }: React.ComponentProps<'header'>) {
  const { open } = useSidebar()

  return (
    <header {...props} data-slot="sidebar" data-state={open ? 'expanded' : 'collapsed'}>
      {children}
    </header>
  )
}

function SidebarHeader({ children, ...props }: React.ComponentProps<'div'>) {
  return (
    <div {...props} data-slot="sidebar-header">
      {children}
    </div>
  )
}

function SidebarFooter({ children, ...props }: React.ComponentProps<'div'>) {
  return (
    <div {...props} data-slot="sidebar-footer">
      {children}
    </div>
  )
}

function SidebarMenu({ children, ...props }: React.ComponentProps<'div'>) {
  return (
    <div {...props} data-slot="sidebar-menu">
      {children}
    </div>
  )
}

function SidebarMenuButton({ children, ...props }: React.ComponentProps<'a'>) {
  return (
    <a {...props} data-slot="sidebar-menu-button">
      {children}
    </a>
  )
}

function SidebarTrigger({ onClick, ...props }: React.ComponentProps<typeof Button>) {
  const { open, toggleSidebar } = useSidebar()
  const label = open ? 'Collapse sidebar' : 'Expand sidebar'

  return (
    <Button
      {...props}
      data-sidebar="trigger"
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      aria-expanded={open}
      onClick={(event) => {
        onClick?.(event)
        if (!event.defaultPrevented) {
          toggleSidebar()
        }
      }}
    >
      {open ? <PanelLeftClose aria-hidden="true" /> : <PanelLeftOpen aria-hidden="true" />}
    </Button>
  )
}

export {
  Sidebar,
  SidebarFooter,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarProvider,
  SidebarTrigger,
  useSidebar,
}
