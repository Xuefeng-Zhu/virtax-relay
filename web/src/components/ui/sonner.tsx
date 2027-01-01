'use client'

// Adapted from the shadcn/ui radix-nova sonner example (MIT).
import { CircleCheck, Info, Loader2, OctagonX, TriangleAlert, X } from 'lucide-react'
import { Toaster as SonnerToaster, toast, type ToasterProps } from 'sonner'

function Toaster({ icons, toastOptions, ...props }: ToasterProps) {
  return (
    <SonnerToaster
      className="toaster"
      theme="light"
      position="bottom-right"
      mobileOffset={12}
      visibleToasts={2}
      closeButton
      icons={{
        success: <CircleCheck aria-hidden="true" />,
        info: <Info aria-hidden="true" />,
        warning: <TriangleAlert aria-hidden="true" />,
        error: <OctagonX aria-hidden="true" />,
        loading: <Loader2 data-slot="toast-loading" aria-hidden="true" />,
        close: <X aria-hidden="true" />,
        ...icons,
      }}
      {...props}
      toastOptions={{
        ...toastOptions,
        unstyled: true,
        closeButtonAriaLabel: 'Dismiss',
        classNames: {
          ...toastOptions?.classNames,
          toast: 'toast',
          title: 'toastTitle',
          icon: 'toastIcon',
          closeButton: 'toastDismiss',
        },
      }}
    />
  )
}

function notify(message: string, error = false, id?: string): string | number {
  const options = {
    duration: error ? Infinity : 3600,
    ...(id === undefined ? {} : { id }),
  }

  return error ? toast.error(message, options) : toast.success(message, options)
}

export { notify, Toaster, toast }
