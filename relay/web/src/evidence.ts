import { pending, type Operation, type State } from './model'

const FIELDS = ['marker', 'progress', 'sha256'] as const

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function positiveCount(value: unknown): value is number {
  return count(value) && value > 0
}

function complete(state?: State): state is State {
  return (
    !!state &&
    typeof state.marker === 'string' &&
    /^[a-f0-9]{32}$/.test(state.marker) &&
    typeof state.sha256 === 'string' &&
    /^[a-f0-9]{64}$/.test(state.sha256) &&
    positiveCount(state.progress)
  )
}

export function policyObservation(result: Operation['result']): string {
  const { budget, allowed, policy_version: policyVersion, receipt_count: receiptCount } = result ?? {}
  if (
    typeof allowed !== 'boolean' ||
    !budget ||
    !positiveCount(policyVersion) ||
    !count(receiptCount) ||
    !count(budget.limit) ||
    !count(budget.spent) ||
    !count(budget.held) ||
    budget.spent + budget.held > budget.limit
  ) {
    return 'Policy observation missing'
  }

  return [
    `Policy v${policyVersion}`,
    allowed ? 'Reports allowed' : 'Reports revoked',
    `${budget.spent}/${budget.limit} spent`,
    `${budget.held} held`,
    `${receiptCount} ${receiptCount === 1 ? 'receipt' : 'receipts'}`,
  ].join(' · ')
}

// Only a promoted replacement can count as a match. A review may include
// a candidate whose marker agrees even though some other test failed.
export function compareRestore(restore: Operation, saved?: State) {
  const candidate = restore.result?.state
  if (pending(restore))
    return {
      outcome: 'Restore pending',
      detail: 'Waiting for the replacement machine.',
      verified: false,
    }
  if (restore.status !== 'succeeded') {
    const review = restore.status === 'review'
    return {
      outcome: review ? 'Review required' : 'Restore ' + restore.status,
      detail: candidate
        ? 'The candidate was not promoted. Inspect the recorded evidence.'
        : restore.error || 'No replacement was confirmed.',
      verified: false,
    }
  }
  if (!complete(saved) || !complete(candidate))
    return {
      outcome: 'Evidence incomplete',
      detail: 'The checkpoint or restore record lacks a valid marker, progress count or file hash.',
      verified: false,
    }
  const differences = FIELDS.filter((field) => saved[field] !== candidate[field])
  if (differences.length)
    return {
      outcome: 'State mismatch',
      detail: 'Changed at restore — ' + differences.join(', '),
      verified: false,
    }
  return {
    outcome: 'State matched',
    detail: `At restore, the memory marker, progress (${candidate.progress}) and file hash matched the checkpoint.`,
    verified: true,
  }
}
