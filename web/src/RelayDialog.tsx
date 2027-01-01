import { Button } from './components/ui/button'
import { useEffect, useRef, useState, type ReactNode, type Ref } from 'react'
import { X } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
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
    // Radix restores on unmount. A user may have focused another control in the meantime.
    if (document.activeElement === document.body || document.activeElement === null) {
      previous.focus({ preventScroll: true })
    }
  }
}

export function ModalHeader({
  title,
  description,
  closeRef,
}: {
  title: ReactNode
  description?: ReactNode
  closeRef?: Ref<HTMLButtonElement>
}) {
  return (
    <DialogHeader>
      <div>
        <DialogTitle>{title}</DialogTitle>
        {description && <DialogDescription>{description}</DialogDescription>}
      </div>
      <DialogClose asChild>
        <Button ref={closeRef} type="button" size="icon-sm" variant="ghost" aria-label="Close">
          <X aria-hidden="true" />
        </Button>
      </DialogClose>
    </DialogHeader>
  )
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
        <div data-slot="dialog-header">
          <h2 data-slot="dialog-title">{title}</h2>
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
        <ModalHeader title={title} closeRef={closeRef} />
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
        aria-modal="true"
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          // On short or zoomed viewports the footer scrolls with the evidence.
          cancelRef.current?.focus()
        }}
        onCloseAutoFocus={restoreFocus}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>
        <div className="body">{children}</div>
        <AlertDialogFooter>
          <AlertDialogCancel asChild>
            <Button
              ref={cancelRef}
              type="button"
              onClick={(event) => {
                event.preventDefault()
                onCancel()
              }}
            >
              Cancel
            </Button>
          </AlertDialogCancel>
          <AlertDialogAction asChild>
            <Button
              variant="default"
              type="button"
              disabled={disabled}
              onClick={(event) => {
                event.preventDefault()
                onConfirm()
              }}
            >
              {action}
            </Button>
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
