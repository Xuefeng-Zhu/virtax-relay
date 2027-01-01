import type { BadgeVariant } from './components/ui/badge'

const INFO: ReadonlySet<string> = new Set([
  'running',
  'busy',
  'verifying',
  'checking',
  'starting',
  'publishing',
  'cleaning',
  'working',
])

const POSITIVE: ReadonlySet<string> = new Set([
  'ready',
  'completed',
  'verified',
  'passed',
  'published',
  'confirmed',
  'selected',
  'succeeded',
])

const WARNING: ReadonlySet<string> = new Set([
  'stale',
  'held',
  'review',
  'needs_review',
  'pausing',
  'awaiting_agent',
  'paused',
  'interrupted',
  'pending',
  'waiting',
  'needs_approval',
  'manual_review',
  'approval',
  'disconnected',
  'unverified',
  'hibernated',
])

const DANGER: ReadonlySet<string> = new Set([
  'failed',
  'rejected',
  'error',
  'offline',
  'blocked',
  'expired',
  'revoked',
  'denied',
])

export function statusTone(status: string): BadgeVariant {
  const normalized = status
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')

  if (INFO.has(normalized)) return 'info'
  if (POSITIVE.has(normalized)) return 'positive'
  if (WARNING.has(normalized)) return 'warning'
  if (DANGER.has(normalized)) return 'danger'
  return 'neutral'
}
