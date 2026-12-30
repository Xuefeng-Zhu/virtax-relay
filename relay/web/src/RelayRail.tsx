import { Button } from './components/ui/button'
import { useEffect, useId, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Code,
  FolderOpen,
  House,
  Menu,
  Server,
  Settings as SettingsIcon,
  SquareCheck,
  X,
} from 'lucide-react'
import './relayRail.css'
import { CommandPalette, type CommandPaletteItem } from './CommandPalette'

type RelayRailProps = {
  active: string
  pages: { key: string; label: string }[]
  destinations: CommandPaletteItem[]
  scope: string
  workspace?: ReactNode
  mode: string
  role?: string
  pending?: number
  action?: ReactNode
  footer?: ReactNode
  settings?: boolean
  back?: ReactNode
}

const primaryPages = [
  { key: 'fleet', icon: House },
  { key: 'projects', icon: FolderOpen },
  { key: 'runs', icon: SquareCheck },
  { key: 'approvals', icon: Code },
  { key: 'compute', icon: Server },
] as const

const settingsPage = { key: 'settings', icon: SettingsIcon } as const
const secondaryPages = ['templates', 'evidence'] as const

export function RelayRail({
  active,
  pages,
  destinations,
  scope,
  workspace,
  mode,
  role,
  pending,
  action,
  footer,
  settings = false,
  back,
}: RelayRailProps) {
  const [open, setOpen] = useState(false)
  const navId = useId()
  const menuRef = useRef<HTMLButtonElement>(null)
  const modeLabel = mode.toLowerCase() === 'local' ? 'Local simulation' : mode
  const accountLabel = role || modeLabel
  const avatarLabel = accountLabel.trim().charAt(0).toUpperCase()
  const closeMenu = () => setOpen(false)

  const primary = (settings ? [...primaryPages, settingsPage] : primaryPages).flatMap(
    ({ key, icon }) => {
      const page = pages.find((item) => item.key === key)
      return page ? [{ ...page, icon }] : []
    },
  )
  const secondary = secondaryPages.flatMap((key) => {
    const page = pages.find((item) => item.key === key)
    return page ? [page] : []
  })

  useEffect(() => {
    const handleHashChange = () => setOpen(false)
    window.addEventListener('hashchange', handleHashChange)
    return () => window.removeEventListener('hashchange', handleHashChange)
  }, [])

  useEffect(() => {
    if (!open) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (
        event.key === 'Escape' &&
        !event.defaultPrevented &&
        !document.querySelector('[role="dialog"],[role="menu"],[role="alertdialog"]')
      ) {
        setOpen(false)
        menuRef.current?.focus()
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [open])

  return (
    <header className="wkHeader rxRail" data-open={open}>
      <div className="rxRailHead">
        <a className="brand" href="#/fleet" aria-label="Fleet" onClick={closeMenu}>
          <img src="/symbol.svg" alt="" width="33" height="33" />
          <span className="rxBrandWord">Relay</span>
        </a>
        {back ? (
          <div className="rxBack" onClick={closeMenu}>
            {back}
          </div>
        ) : null}
        <Button
          variant="ghost"
          size="icon-sm"
          ref={menuRef}
          type="button"
          className="rxMenu"
          aria-label={open ? 'Close workspace navigation' : 'Open workspace navigation'}
          aria-expanded={open}
          aria-controls={navId}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? <X size={20} aria-hidden="true" /> : <Menu size={20} aria-hidden="true" />}
        </Button>
      </div>

      {workspace ? <div className="rxWorkspaceSlot">{workspace}</div> : null}
      <CommandPalette
        scope={scope}
        onNavigate={closeMenu}
        items={[
          ...[...primary, ...secondary].map((p) => ({
            id: p.key,
            label: p.label,
            href: '#/' + p.key,
            keywords: [p.key],
            group: 'Go to' as const,
          })),
          ...destinations,
        ]}
      />

      <div className="rxMobileIdentity">
        <span className="rxAvatar" aria-hidden="true">
          {avatarLabel}
        </span>
        <span className="rxAccountCopy">
          <span className="rxAccountRole">{accountLabel}</span>
          {role ? <span className="rxAccountMode">{modeLabel}</span> : null}
        </span>
      </div>

      <nav id={navId} className="wkTabs rxNav" aria-label="Workspace">
        <div className="rxPrimary">
          {primary.map((page) => {
            const Icon = page.icon
            const current = active === page.key
            return (
              <a
                key={page.key}
                className="rxNavLink"
                href={`#/${page.key}`}
                aria-label={page.label}
                aria-current={current ? 'page' : undefined}
                onClick={closeMenu}
              >
                <Icon size={20} strokeWidth={1.8} aria-hidden="true" />
                <span className="rxNavLabel">{page.label}</span>
                {page.key === 'approvals' && pending ? (
                  <span className="rxCount" aria-label={`${pending} pending`}>
                    {pending}
                  </span>
                ) : null}
              </a>
            )
          })}
        </div>
      </nav>

      {action ? <div className="rxRailAction">{action}</div> : null}

      <div className="rxRailFooter" onClick={closeMenu}>
        {secondary.length ? (
          <div className="rxSecondary">
            {secondary.map((page) => (
              <a
                key={page.key}
                href={`#/${page.key}`}
                aria-label={page.label}
                aria-current={active === page.key ? 'page' : undefined}
              >
                {page.label}
              </a>
            ))}
          </div>
        ) : null}
        <div className="rxAccount">
          <span className="rxAvatar" aria-hidden="true">
            {avatarLabel}
          </span>
          <span className="rxAccountCopy">
            <span className="rxAccountRole">{accountLabel}</span>
            {role ? <span className="rxAccountMode">{modeLabel}</span> : null}
          </span>
          {footer ? <div className="rxAccountFooter">{footer}</div> : null}
        </div>
      </div>
    </header>
  )
}
