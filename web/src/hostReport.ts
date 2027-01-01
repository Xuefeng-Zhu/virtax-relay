// The user can open a compute_check --host report in this tab. Never render
// the file's arbitrary strings or use it for authorization or a network call.
export const hostRows = [
  ['Linux kernel', 'Linux 6.17 or newer', 'Use a supported kernel with matching build headers.'],
  ['Processor', 'x86-64 or arm64 with 4 KiB pages', 'Check the architecture and ARM page size.'],
  ['Host memory', '6 GiB visible RAM for this trial', 'Choose a larger dedicated VM.'],
  ['KVM device', '/dev/kvm available', 'Check nested virtualization support with your provider.'],
  [
    'Host module',
    'virtax_host loaded',
    'Ask the host admin to install Virtax and check module loading.',
  ],
] as const

export type HostReport = 'invalid' | 'unavailable' | 'wrong-os' | boolean[]

export async function readHostReport(file: Blob): Promise<HostReport> {
  if (!file.size || file.size > 8192) return 'invalid'
  try {
    const { source, assessment, checks } = JSON.parse(await file.text())
    if (source !== 'local_host' || !Array.isArray(checks)) return 'invalid'
    if (checks.length === 1) {
      const [row] = checks
      if (row.label === 'Operating system' && row.ok === false && assessment === 'blocked')
        return 'wrong-os'
      if (row.label === 'Observation' && row.ok === null && assessment === 'inconclusive')
        return 'unavailable'
    }
    if (
      checks.length !== hostRows.length ||
      !hostRows.every(([name], i) => checks[i]?.label === name && typeof checks[i].ok === 'boolean')
    )
      return 'invalid'
    const flags = checks.map((row) => row.ok)
    if (assessment !== (flags.every(Boolean) ? 'checks_passed' : 'blocked')) return 'invalid'
    return flags
  } catch {
    return 'invalid'
  }
}
