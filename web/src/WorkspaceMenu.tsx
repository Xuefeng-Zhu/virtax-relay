import { Hint } from './components/ui/tooltip'
import { useEffect, useState, type ReactElement } from 'react'
import { ArrowLeft, Check, Eye, ShieldCheck, UserRound } from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from './components/ui/dropdown-menu'
import './workspaceMenu.css'

export type WorkspaceMenuProps = {
  current: string
  disabled: boolean
  groups: {
    label: string
    profiles: { id: string; role: string; description: string; href: string }[]
  }[]
  children: ReactElement
}

export function WorkspaceMenu({ current, disabled, groups, children }: WorkspaceMenuProps) {
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (disabled) setOpen(false)
  }, [disabled])

  return (
    <DropdownMenu
      open={disabled ? false : open}
      onOpenChange={(nextOpen) => setOpen(nextOpen && !disabled)}
    >
      <Hint label={current + ' · Switch workspace'} side="right" disabled={open}>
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
          <h2 className="relayAccounts__heading">Sample workspaces</h2>
          <p className="relayAccounts__scope">Local simulation · Test roles only</p>
        </div>
        <DropdownMenuSeparator className="relayAccounts__separator" />
        {groups.map((group) => (
          <DropdownMenuGroup key={group.label}>
            <DropdownMenuLabel className="relayAccounts__label">{group.label}</DropdownMenuLabel>
            {group.profiles.map((profile) => {
              const isCurrent = profile.id === current
              const Icon =
                profile.role === 'owner' ? ShieldCheck : profile.role === 'viewer' ? Eye : UserRound
              return (
                <DropdownMenuItem key={profile.id} asChild>
                  <a
                    href={profile.href}
                    className="relayAccounts__item"
                    aria-label={`${group.label} ${profile.role}`}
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
        ))}
        <DropdownMenuSeparator className="relayAccounts__separator" />
        <DropdownMenuGroup>
          <DropdownMenuItem asChild>
            <a href="/" className="relayAccounts__item relayAccounts__back">
              <ArrowLeft size={15} aria-hidden="true" />
              Back to setup
            </a>
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
