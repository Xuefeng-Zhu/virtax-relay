import { useState } from 'react'
import { RotateCcw } from 'lucide-react'
import { Button } from '../src/components/ui/button'
import { ConfirmScope } from '../src/RelayDialog'
import { useCreate } from '../src/hubApi'
import { saveCompute } from '../src/defaultCompute'
import './demo.css'

export default function GuestBar() {
  const [open, setOpen] = useState(false)
  const reset = useCreate('/reset')
  return <div role="region" className="guestBar" aria-label="Demo controls">
    <a href="/">Relay home</a>
    <span>Demo · Agent, GitHub and compute actions are replays. Use sample data only.</span>
    <Button size="sm" variant="ghost" onClick={() => setOpen(true)}><RotateCcw />Reset</Button>
    {open && <ConfirmScope title="Reset demo" description="Clear this guest workspace, including its tasks, approvals and sample compute?"
      action="Reset workspace" disabled={reset.disabled} onCancel={() => setOpen(false)}
      onConfirm={() => void reset.submit({}, () => {
        saveCompute('atlas-owner')
        history.replaceState(null, '', '/app#/p/northwind')
        location.reload()
      })}>
        <p>{reset.error || 'This starts a new 24-hour session in this browser.'}</p>
    </ConfirmScope>}
  </div>
}
