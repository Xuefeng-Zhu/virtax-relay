import { EmptyState } from './ui'
import { Hint } from './components/ui/tooltip'
import { Button } from './components/ui/button'
import { defaultFilter, useCommandState } from 'cmdk'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Blocks,
  FileText,
  FolderOpen,
  House,
  Code,
  SquareCheck,
  Search,
  Server,
  Settings,
  BookOpen,
  Files,
  X,
  type LucideIcon,
} from 'lucide-react'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from './components/ui/dialog'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from './components/ui/command'
import './commandPalette.css'

export interface CommandPaletteItem {
  id: string
  label: string
  hint?: string
  group: 'Go to' | 'Tasks' | 'Other runs'
  href: string
  keywords?: string[]
  searchOnly?: boolean
}

export interface CommandPaletteProps {
  items: CommandPaletteItem[]
  scope: string
  disabled?: boolean
  onNavigate?: () => void
}

const GROUPS = ['Tasks', 'Other runs', 'Go to'] as const

const HREF_PATTERN = /^#\/[a-z0-9/_-]+$/i

const OPEN_OVERLAY_SELECTOR = [
  '[role="dialog"]:not([hidden])',
  '[role="alertdialog"]:not([hidden])',
  '[role="menu"]:not([hidden])',
  '[role="listbox"]:not([hidden])',
].join(',')

const HREF_ICONS: Record<string, LucideIcon> = {
  fleet: House,
  projects: FolderOpen,
  blueprints: Blocks,
  runs: SquareCheck,
  tasks: SquareCheck,
  approvals: Code,
  compute: Server,
  templates: Files,
  evidence: BookOpen,
  settings: Settings,
}

function iconForHref(href: string): LucideIcon {
  const segment = href.replace(/^#\/?/, '').split('/')[0]?.toLowerCase() ?? ''
  return HREF_ICONS[segment] ?? FileText
}

function detectApplePlatform(): boolean {
  if (typeof navigator === 'undefined') return false
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } }
  const platform = nav.userAgentData?.platform ?? nav.platform ?? ''
  return (
    /mac|iphone|ipad|ipod/i.test(platform) || /Mac OS X|iPhone|iPad|iPod/i.test(nav.userAgent ?? '')
  )
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  return (
    target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])') !==
    null
  )
}

function PaletteInput({ query, setQuery }: { query: string; setQuery: (value: string) => void }) {
  const input = useRef<HTMLInputElement>(null)
  const selected = useCommandState((state) => state.value)
  // cmdk 1.1.1 records the previous option ID when it auto-selects the first result.
  useLayoutEffect(() => {
    const field = input.current
    if (!field) return
    const list = document.getElementById(field.getAttribute('aria-controls') ?? '')
    if (!list) return
    const option = list.querySelector('[aria-selected="true"]')
    for (const element of [field, list]) {
      if (option) element.setAttribute('aria-activedescendant', option.id)
      else element.removeAttribute('aria-activedescendant')
    }
  }, [selected])
  return (
    <CommandInput
      ref={input}
      value={query}
      onValueChange={setQuery}
      placeholder="Search pages and work…"
      aria-label="Search pages and work"
    />
  )
}

export function CommandPalette({
  items,
  scope,
  disabled = false,
  onNavigate,
}: CommandPaletteProps) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [isApple, setIsApple] = useState(false)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const returnFocusRef = useRef<HTMLElement | null>(null)
  const navigatedRef = useRef(false)

  useEffect(() => {
    setIsApple(detectApplePlatform())
  }, [])

  const handleOpenChange = useCallback((next: boolean) => {
    setOpen(next)
    if (next) {
      const active = document.activeElement
      returnFocusRef.current =
        active instanceof HTMLElement && active !== document.body ? active : null
      navigatedRef.current = false
    } else {
      setQuery('')
    }
  }, [])

  useEffect(() => {
    const close = () => handleOpenChange(false)
    window.addEventListener('hashchange', close)
    return () => window.removeEventListener('hashchange', close)
  }, [handleOpenChange, scope])

  const openPalette = useCallback(() => {
    if (disabled) return
    handleOpenChange(true)
  }, [disabled, handleOpenChange])

  useEffect(() => {
    if (disabled) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat) return
      if (event.isComposing || event.keyCode === 229) return
      if (event.key.toLowerCase() !== 'k') return
      if (!event.metaKey && !event.ctrlKey) return
      if (event.altKey || event.shiftKey) return
      if (open) return
      if (isEditableTarget(event.target)) return
      if (document.querySelector(OPEN_OVERLAY_SELECTOR)) return
      event.preventDefault()
      openPalette()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [disabled, open, openPalette])

  const handleCloseAutoFocus = useCallback((event: Event) => {
    event.preventDefault()
    const navigated = navigatedRef.current
    navigatedRef.current = false
    const previous = returnFocusRef.current
    returnFocusRef.current = null
    if (navigated) return
    const candidates = [previous, triggerRef.current]
    for (const candidate of candidates) {
      if (candidate && candidate.isConnected && candidate.getClientRects().length > 0) {
        candidate.focus()
        return
      }
    }
  }, [])

  const handleSelect = useCallback(
    (item: CommandPaletteItem) => {
      if (HREF_PATTERN.test(item.href)) {
        navigatedRef.current = location.hash !== item.href
        window.location.hash = item.href
        onNavigate?.()
      }
      handleOpenChange(false)
    },
    [handleOpenChange, onNavigate],
  )

  const search = query.trim()
  const groups = useMemo(() => {
    // Let React restore the original order when a search is cleared.
    const matches = items
      .map((item) => ({
        item,
        score: search
          ? defaultFilter(item.id, search, [item.label, ...(item.keywords ?? [])])
          : Number(!item.searchOnly),
      }))
      .filter(({ score }) => score > 0)
      .sort((a, b) => b.score - a.score)
    return GROUPS.flatMap((group) => {
      const rows = matches.filter(({ item }) => item.group === group)
      return rows.length ? [{ group, items: rows.map(({ item }) => item), score: rows[0].score }] : []
    }).sort((a, b) => b.score - a.score)
  }, [items, search])

  const shortcutLabel = isApple ? '⌘ K' : 'Ctrl K'
  const ariaKeyshortcuts = isApple ? 'Meta+K' : 'Control+K'

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <Hint disabled={open} label={'Search · ' + shortcutLabel} side="right">
        <DialogTrigger asChild>
          <Button
            variant="plain"
            ref={triggerRef}
            type="button"
            className="relayQuick"
            aria-label="Open command palette"
            aria-keyshortcuts={ariaKeyshortcuts}
            disabled={disabled}
          >
            <Search size={15} aria-hidden="true" className="relayQuickIcon" />
            <span className="relayQuickLabel">Search</span>
            <kbd className="relayQuickKbd" aria-hidden="true">
              {shortcutLabel}
            </kbd>
          </Button>
        </DialogTrigger>
      </Hint>
      <DialogContent
        className="relayPalette"
        showCloseButton={false}
        onCloseAutoFocus={handleCloseAutoFocus}
      >
        <DialogHeader>
          <DialogTitle className="relayPaletteSrOnly">Command palette</DialogTitle>
          <DialogDescription className="relayPaletteSrOnly">{scope}</DialogDescription>
        </DialogHeader>
        <Command shouldFilter={false}>
          <PaletteInput query={query} setQuery={setQuery} />
          <CommandList>
            <CommandEmpty>
              <EmptyState
                compact
                icon={<Search />}
                title={search ? 'No results found.' : 'Type to find a page.'}
              />
            </CommandEmpty>
            {groups.map(({ group, items: groupItems }) => (
              <CommandGroup key={group} heading={group}>
                {groupItems.map((item) => {
                  const Icon = iconForHref(item.href)
                  return (
                    <CommandItem
                      key={item.id}
                      value={item.id}
                      onSelect={() => handleSelect(item)}
                    >
                      <Icon size={15} aria-hidden="true" className="relayPaletteItemIcon" />
                      <span className="relayPaletteItemLabel">{item.label}</span>
                      {item.hint ? <span className="relayPaletteItemHint">{item.hint}</span> : null}
                      <ArrowRight size={13} aria-hidden="true" className="relayPaletteItemArrow" />
                    </CommandItem>
                  )
                })}
              </CommandGroup>
            ))}
          </CommandList>
        </Command>
        <div className="relayPaletteFooter">
          <span className="relayPaletteFooterKeys" aria-hidden="true">
            <span className="relayPaletteFooterKey">
              <kbd>↑</kbd>
              <kbd>↓</kbd>
              Navigate
            </span>
            <span className="relayPaletteFooterKey">
              <kbd>↵</kbd>
              Open
            </span>
            <span className="relayPaletteFooterKey">
              <kbd>Esc</kbd>
              Close
            </span>
          </span>
          <span className="relayPaletteFooterScope">{scope}</span>
          <DialogClose asChild>
            <Button size="sm" type="button" className="relayPaletteClose">
              <X size={14} aria-hidden="true" />
              Close
            </Button>
          </DialogClose>
        </div>
      </DialogContent>
    </Dialog>
  )
}
