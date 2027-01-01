import { Hint } from './components/ui/tooltip'
import { useEffect, useState, type ReactElement } from 'react'
import { ArrowLeftRight, Check, Eye, ShieldCheck, UserRound } from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from './components/ui/dropdown-menu'
import './workspaceMenu.css'

export type WorkspaceMenuProps = {
  current: string
  disabled: boolean
  workspace: string
  profiles: { id: string; role: string; description: string; href: string }[]
  children: ReactElement
}

export function WorkspaceMenu({
  current,
  disabled,
  workspace,
  profiles,
  children,
}: WorkspaceMenuProps) {
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (disabled) setOpen(false)
  }, [disabled])

  return (
    <DropdownMenu
      open={disabled ? false : open}
      onOpenChange={(nextOpen) => setOpen(nextOpen && !disabled)}
    >
      <Hint label={workspace + ' · Switch role'} side="right" disabled={open}>
        <DropdownMenuTrigger asChild disabled={disabled}>
          {children}
        </DropdownMenuTrigger>
      </Hint>
      <DropdownMenuContent
        className="relayAccounts"
        align="start"
        sideOffset={8}
        collisionPadding={16}
      >
        <div className="relayAccounts__header">
          <h2 className="relayAccounts__heading">{workspace} roles</h2>
          <p className="relayAccounts__scope">Local simulation · Test roles only</p>
        </div>
        <DropdownMenuSeparator className="relayAccounts__separator" />
        <DropdownMenuGroup aria-label={workspace + ' roles'}>
          {profiles.map((profile) => {
            const isCurrent = profile.id === current
            const Icon =
              profile.role === 'owner' ? ShieldCheck : profile.role === 'viewer' ? Eye : UserRound
            return (
              <DropdownMenuItem key={profile.id} asChild>
                <a
                  href={profile.href}
                  className="relayAccounts__item"
                  aria-label={`${workspace} ${profile.role}`}
                  aria-current={isCurrent ? 'page' : undefined}
                  onClick={(event) => {
                    if (isCurrent) {
                      event.preventDefault()
                      window.location.reload()
                    }
                  }}
                >
                  <Icon className="relayAccounts__icon" size={16} aria-hidden="true" />
                  <span className="relayAccounts__copy">
                    <span className="relayAccounts__role">{profile.role}</span>
                    <span className="relayAccounts__description">{profile.description}</span>
                  </span>
                  <span className="relayAccounts__check" aria-hidden="true">
                    {isCurrent ? <Check size={14} strokeWidth={2} /> : null}
                  </span>
                </a>
              </DropdownMenuItem>
            )
          })}
        </DropdownMenuGroup>
        <DropdownMenuSeparator className="relayAccounts__separator" />
        <DropdownMenuGroup>
          <DropdownMenuItem asChild>
            <a href="/#profiles" className="relayAccounts__item relayAccounts__switch">
              <ArrowLeftRight className="relayAccounts__icon" aria-hidden="true" />
              Switch workspace
            </a>
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
