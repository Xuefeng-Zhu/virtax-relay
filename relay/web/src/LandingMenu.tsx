import { Button } from './components/ui/button'
import { useEffect, useRef, useState } from 'react'
import { Menu, X } from 'lucide-react'
import './workspaceMenu.css'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from './components/ui/dropdown-menu'

export function LandingMenu({ links }: { links: readonly { label: string; href: string }[] }) {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const restoreFocusRef = useRef(false)

  useEffect(() => {
    const closeOnDesktop = () => {
      if (window.innerWidth > 730) {
        restoreFocusRef.current = false
        setOpen(false)
      }
    }

    window.addEventListener('resize', closeOnDesktop)
    return () => window.removeEventListener('resize', closeOnDesktop)
  }, [])

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(nextOpen) => {
        if (nextOpen) restoreFocusRef.current = false
        setOpen(nextOpen)
      }}
    >
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          ref={triggerRef}
          type="button"
          className="lpMenu"
          aria-label="Open menu"
        >
          {open ? <X aria-hidden="true" /> : <Menu aria-hidden="true" />}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        collisionPadding={12}
        sideOffset={8}
        className="relayAccounts landingPopover"
        onEscapeKeyDown={() => {
          restoreFocusRef.current = true
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          if (restoreFocusRef.current) {
            triggerRef.current?.focus()
          }
          restoreFocusRef.current = false
        }}
      >
        <DropdownMenuGroup>
          {links.map((link) => (
            <DropdownMenuItem
              key={link.href}
              asChild
              onSelect={() => {
                restoreFocusRef.current = false
              }}
            >
              <a className="relayAccounts__item" href={link.href}>
                {link.label}
              </a>
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
