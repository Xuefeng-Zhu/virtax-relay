import { useEffect, useRef, useState, type ReactNode } from 'react'
import { X } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogClose,
} from './components/ui/dialog'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogAction,
  AlertDialogCancel,
} from './components/ui/alert-dialog'
import './overlays.css'

function useRestoreFocus() {
  const [previous] = useState<HTMLElement | null>(() =>
    typeof document !== 'undefined' && document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null,
  )

  return (event: Event) => {
    if (!previous?.isConnected) return
    event.preventDefault()
    previous.focus({ preventScroll: true })
  }
}

export function Modal({
  title,
  close,
  children,
  dismissOutside = false,
}: {
  title: string
  close: () => void
  children: ReactNode
  dismissOutside?: boolean
}) {
  const closeRef = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRestoreFocus()
  // A customizable browser picker is outside Radix's layer stack. Let the
  // browser consume the first Escape before the document-level dialog listener.
  useEffect(() => {
    if (!CSS.supports('selector(select:open)')) return
    const dismissPicker = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && document.querySelector('.relayDialog select:open')) {
        event.stopPropagation()
      }
    }
    window.addEventListener('keydown', dismissPicker, true)
    return () => window.removeEventListener('keydown', dismissPicker, true)
  }, [])

  if (typeof document === 'undefined') {
    return (
      <section className="relayDialog" role="dialog" aria-modal="true" aria-label={title}>
        <div className="panelHead">
          <h2>{title}</h2>
        </div>
        <div className="body">{children}</div>
      </section>
    )
  }

  const preventOutside = (event: Event) => {
    if (!dismissOutside) event.preventDefault()
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
    >
      <DialogContent
        className="relayDialog"
        showCloseButton={false}
        aria-describedby={undefined}
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          closeRef.current?.focus({ preventScroll: true })
        }}
        onCloseAutoFocus={restoreFocus}
        onPointerDownOutside={preventOutside}
        onInteractOutside={preventOutside}
      >
        <DialogHeader className="panelHead">
          <DialogTitle>{title}</DialogTitle>
          <DialogClose ref={closeRef} type="button" className="icon" aria-label="Close">
            <X aria-hidden="true" />
          </DialogClose>
        </DialogHeader>
        <div className="body">{children}</div>
      </DialogContent>
    </Dialog>
  )
}

export function ConfirmScope({
  title,
  description,
  children,
  onCancel,
  onConfirm,
  action,
  disabled = false,
}: {
  title: string
  description: string
  children: ReactNode
  onCancel: () => void
  onConfirm: () => void
  action: string
  disabled?: boolean
}) {
  const cancelRef = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRestoreFocus()

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) onCancel()
      }}
    >
      <AlertDialogContent
        className="relayConfirm"
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          cancelRef.current?.focus({ preventScroll: true })
        }}
        onCloseAutoFocus={restoreFocus}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>
        <div className="body">{children}</div>
        <AlertDialogFooter>
          <AlertDialogCancel
            ref={cancelRef}
            type="button"
            onClick={(event) => {
              event.preventDefault()
              onCancel()
            }}
          >
            Cancel
          </AlertDialogCancel>
          <AlertDialogAction
            type="button"
            disabled={disabled}
            onClick={(event) => {
              event.preventDefault()
              onConfirm()
            }}
          >
            {action}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
