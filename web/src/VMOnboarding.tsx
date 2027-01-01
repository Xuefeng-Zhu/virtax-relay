import { notify } from './components/ui/sonner'
import { Input } from './components/ui/input'
import { Button } from './components/ui/button'
import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CircleAlert,
  CircleCheck,
  Copy,
  ExternalLink,
  FileJson,
  History,
  Laptop,
  Link2,
  RefreshCw,
  Server,
  ShieldCheck,
  Terminal,
} from 'lucide-react'
import { checkOwnerLink, type OwnerCheck } from './ownerCheck'
import { hostRows, readHostReport, type HostReport } from './hostReport'
import './onboarding.css'

const steps = [
  ['Check the VM', 'Linux worker'],
  ['Start Relay', 'Linux worker'],
  ['Connect Fleet', 'This computer'],
  ['Verify & run', 'Browser'],
]
const forward = [
  'umask 077',
  'mkdir -p .local/byoc-web',
  'ssh -N -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ExitOnForwardFailure=yes \\',
  '  -L "$PWD/.local/byoc-web/link.sock:${REMOTE_RELAY:?Set REMOTE_RELAY}/.local/web-trial/fleet.sock" \\',
  '  "${RELAY_SSH_HOST:?Set RELAY_SSH_HOST}"',
].join('\n')
const support = {
  disabled: [
    'Owner link disabled',
    'Stop the ordinary Fleet server, start the owner gateway in step 3, then reload this page.',
  ],
  offline: [
    'No reply from the worker',
    'Check that the original host service and the SSH forward are still running. Inspect the host ledger if the service stopped. Do not start a second service.',
  ],
  denied: [
    'Owner access required',
    'Return to the trusted computer running the single-worker owner gateway. A workspace profile cannot enable it.',
  ],
  invalid: [
    'Unexpected worker response',
    'Check the forwarded socket, worker-0 and Virtax version. Do not submit a job until you can confirm the installation.',
  ],
  available: [
    'Worker found · permission required',
    'Choose Add compute → Virtax single server. Select worker-0, approve native dispatch, then choose Link compute.',
  ],
  ready: ['Worker linked', 'Keep the worker page open. Its heartbeat keeps the grant current.'],
  interrupted: [
    'Reconnect required',
    'Open Compute to disconnect the previous grant or wait for it to expire. Then choose Reconnect.',
  ],
  stale: [
    'Permission expired',
    'Open compute and choose Reconnect to check the original machine and renew the grant.',
  ],
  disconnected: [
    'Dispatch disconnected',
    'Open compute and choose Reconnect to resume dispatch on this worker.',
  ],
  unlinked: [
    'Worker unlinked',
    'The previous grant is revoked. Confirm that the trial resources have been released before shutting down the host.',
  ],
} as const

function Command({ title, cmd }: { title: string; cmd: string }) {
  const [message, set] = useState('')
  const code = useRef<HTMLElement>(null)
  async function copy() {
    try {
      await navigator.clipboard.writeText(cmd)
      set('Copied')
      notify('Command copied', false, 'copy')
    } catch {
      if (code.current) {
        const selection = window.getSelection()
        selection?.selectAllChildren(code.current)
      }
      set('Copy manually')
    }
  }
  return (
    <div className="vmSnippet">
      <div>
        <Terminal />
        {title}
        <Button
          variant="plain"
          type="button"
          aria-label={'Copy ' + title}
          onClick={copy}
          onBlur={() => set('')}
        >
          {message === 'Copied' ? <Check /> : <Copy />}
          <span aria-live="polite">{message || 'Copy'}</span>
        </Button>
      </div>
      <pre>
        <code ref={code}>{cmd}</code>
      </pre>
    </div>
  )
}

function Report({
  result,
  read,
}: {
  result?: HostReport
  read: (value: HostReport | undefined) => void
}) {
  const id = useRef(0)
  useEffect(
    () => () => {
      id.current++
    },
    [],
  )
  const input = useRef<HTMLInputElement>(null)
  const flags = Array.isArray(result) ? result : undefined
  const message =
    result === 'invalid'
      ? 'Use the JSON from the host command below, up to 8 KiB.'
      : result === 'wrong-os'
        ? 'This machine is controller-only. Run the check on the Linux VM.'
        : result === 'unavailable'
          ? 'Could not read the host. Ask the VM administrator to check permissions.'
          : flags?.every(Boolean)
            ? 'File reports 5 of 5 checks passed. The worker will check again.'
            : flags
              ? 'File reports ' +
                flags.filter(Boolean).length +
                ' of 5 checks passed. Resolve the remaining items first.'
              : ''
  return (
    <>
      <div className="vmChecks">
        {hostRows.map(([title, desc, action], i) => (
          <div key={title} data-ok={flags?.[i]}>
            {flags?.[i] === true ? (
              <CircleCheck aria-label="Passed" />
            ) : flags ? (
              <CircleAlert aria-label="Blocked" />
            ) : (
              <i />
            )}
            <b>{title}</b>
            <div>
              {desc}
              {flags?.[i] === false && <p>{action}</p>}
            </div>
          </div>
        ))}
      </div>
      <Command
        title="Host check"
        cmd={
          'python3 -I -B -S scripts/compute_check.py --host > relay-host.json\ncat relay-host.json'
        }
      />
      <div className="vmLoad">
        <Input
          hidden
          ref={input}
          type="file"
          accept=".json,application/json"
          onChange={async (e) => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (!file) return
            const ticket = ++id.current
            read(undefined)
            const next = await readHostReport(file)
            if (id.current === ticket) read(next)
          }}
        />
        <Button className="outline" onClick={() => input.current?.click()}>
          <FileJson />
          {result ? 'Replace report' : 'Open host report'}
        </Button>
        <p>
          Optional · Bring relay-host.json to this computer. Read in memory only, never uploaded.
        </p>
      </div>
      <div role="status" className="vmMessage" data-pass={!!flags?.every(Boolean)}>
        {message}
      </div>
    </>
  )
}

function Verify({
  enabled,
  result,
  checking,
  probe,
}: {
  enabled: boolean
  result?: OwnerCheck
  checking: boolean
  probe: () => void
}) {
  const status = result?.state ?? (enabled ? undefined : 'disabled')
  const worker = result?.worker
  const existing = result?.run
  const [heading, description] = status
    ? support[status]
    : [
        'Check the private link',
        'Read the worker service and its last Virtax observation. This does not authorize dispatch or renew a lease.',
      ]
  return (
    <>
      <div className="vmProbe" aria-live="polite" data-error={!!status && !worker && enabled}>
        <h3>
          {worker ? <CircleCheck /> : <Link2 />}
          {checking ? 'Checking the private link…' : heading}
        </h3>
        <p>{description}</p>
        {worker && (
          <>
            <strong>
              worker-0 · {worker.cpu} vCPU · {worker.memory_mib.toLocaleString('en-US')} MiB
            </strong>
            <p>
              Service read at {new Date(result.checkedAt!).toLocaleTimeString()}. Last reported
              configuration{result.generation ? ' · Grant generation ' + result.generation : ''}.
              Fleet rechecks at authorization.
            </p>
          </>
        )}
        <div className="vmActions">
          {enabled ? (
            <Button
              variant={worker ? 'outline' : 'default'}
              className={worker ? 'outline' : 'dark'}
              disabled={checking}
              onClick={probe}
            >
              <RefreshCw />
              {checking ? 'Checking…' : result ? 'Check again' : 'Verify private link'}
            </Button>
          ) : (
            <Button className="outline" onClick={() => window.location.reload()}>
              <RefreshCw />
              Reload Fleet
            </Button>
          )}
          {worker && (
            <Button asChild variant="default">
              <a className="button dark" href="/connect/single/#/compute">
                Open worker compute <ArrowRight />
              </a>
            </Button>
          )}
        </div>
      </div>
      {existing ? (
        <div className="vmRun">
          <h3>Existing job · {existing.status}</h3>
          <p>One job per installation. Inspect this run instead of submitting again.</p>
          <a href={'/connect/single/#/fleet/' + existing.id}>
            Open {existing.id.slice(4, 12)} <ArrowRight />
          </a>
        </div>
      ) : (
        <div className="vmRun">
          <h3>Run the first job</h3>
          <p>
            Once linked, choose <b>New job</b>, select <b>Virtax single server</b> and queue{' '}
            <b>Duration parser</b>. This starts real VMs and can incur costs.
          </p>
          <p>
            Check placement on worker-0. Compare both fixes, select the one that passes all 8 tests
            and download duration.py.
          </p>
        </div>
      )}
      <details open={!!existing}>
        <summary>Reconnect or release resources</summary>
        <p>
          Keep one worker tab open. After a lost link, restore the same private forward. For a stale
          grant, choose Reconnect and return to the same run. Check unknown outcomes before
          retrying.
        </p>
        <p>
          Save your result, cancel the job and wait for cleanup. Disconnect stops dispatch. Unlink
          removes permission. Verify VM, Point and disk inventories before the owner tears down the
          cloud host. Closing the tab does not stop billing.
        </p>
      </details>
    </>
  )
}

export function VMOnboarding({ enabled }: { enabled: boolean }) {
  // Resume only the instructions in this navigation entry. Never persist a
  // host report, worker observation, consent or connection status.
  const [step, show] = useState(() => {
    if (enabled) return 3
    const saved = typeof history === 'undefined' ? undefined : history.state?.relayGuide
    return typeof saved === 'number' && Number.isInteger(saved) && steps[saved] ? saved : 0
  })
  const [installed, choose] = useState(enabled)
  const [report, read] = useState<HostReport>()
  const [result, set] = useState<OwnerCheck>()
  const [checking, busy] = useState(false)
  const request = useRef<AbortController | null>(null)
  const panel = useRef<HTMLHeadingElement>(null)
  const port = typeof location !== 'undefined' && location.port ? location.port : '8744'
  useEffect(() => () => request.current?.abort(), [])
  function go(i: number) {
    if (!enabled) history.replaceState({ ...history.state, relayGuide: i }, '')
    show(i)
    requestAnimationFrame(() => panel.current?.focus())
  }
  async function probe() {
    if (request.current) return
    const ctrl = new AbortController()
    request.current = ctrl
    busy(true)
    set(undefined)
    try {
      const r = await checkOwnerLink(ctrl.signal)
      if (!ctrl.signal.aborted) set(r)
    } finally {
      if (!ctrl.signal.aborted) busy(false)
      request.current = null
    }
  }
  const grant = result?.worker
    ? result.state === 'available'
      ? 'Not granted'
      : result.state
    : 'Not checked'
  return (
    <div className="vmSetup">
      <div className="vmTitle">
        <div>
          <h1>Connect a Linux VM</h1>
          <p>Use one dedicated VM as a Virtax worker for a single test job.</p>
        </div>
        <a href="#/evidence/single">
          <History />
          Inspect recorded AWS run
        </a>
      </div>
      <div className="vmLayout">
        <aside>
          <div className="vmSteps">
            <h2>
              <Server />
              Single worker
            </h2>
            <ol aria-label="Setup steps">
              {steps.map(([name, device], i) => (
                <li key={name}>
                  <Button
                    variant="plain"
                    aria-current={step === i ? 'step' : undefined}
                    onClick={() => go(i)}
                  >
                    <span>{i + 1}</span>
                    <span>
                      {name}
                      <small>{device}</small>
                    </span>
                  </Button>
                </li>
              ))}
            </ol>
            <dl>
              <div>
                <dt>Owner gateway</dt>
                <dd>{enabled ? 'Enabled' : 'Off'}</dd>
              </div>
              <div>
                <dt>Last link check</dt>
                <dd>
                  {checking
                    ? 'Checking'
                    : result?.worker
                      ? 'Reachable'
                      : (result?.state ?? 'Not checked')}
                </dd>
              </div>
              <div>
                <dt>Last grant</dt>
                <dd>{grant}</dd>
              </div>
            </dl>
          </div>
          <p className="vmNote">
            <ShieldCheck />
            Keep SSH keys and provider credentials out of Fleet.
          </p>
        </aside>
        <section className="box vmPanel" aria-label="Worker setup">
          <header>
            <div>
              {step < 2 ? <Server /> : step === 2 ? <Laptop /> : <ShieldCheck />}
              {steps[step][1]} · Step {step + 1} of 4
            </div>
            <h2 tabIndex={-1} ref={panel}>
              {
                [
                  'What’s on your VM?',
                  'Start the worker service',
                  'Connect this computer',
                  'Check access and run a job',
                ][step]
              }
            </h2>
          </header>
          {step === 0 && (
            <>
              <div className="vmOptions" role="group" aria-label="Starting point">
                {['New Linux VM', 'Virtax installed'].map((t, i) => (
                  <Button
                    variant="plain"
                    key={t}
                    aria-pressed={installed === Boolean(i)}
                    onClick={() => choose(Boolean(i))}
                  >
                    <i />
                    {t}
                  </Button>
                ))}
              </div>
              <p>
                {installed
                  ? 'Use an empty Virtax 0.1.25 one-server installation with worker-0. Check that the VM, Point and disk inventories are empty.'
                  : 'Use an empty VM with nested virtualization. Ask the host admin to install Virtax 0.1.25 before starting Relay.'}
              </p>
              <details>
                <summary>Get the worker files</summary>
                <p>In your local Relay checkout, build the worker archive and note its SHA-256.</p>
                <Command title="This computer" cmd="./owner-link bundle" />
                <p>
                  Transfer only <code>relay-worker.tar.gz</code> to an empty directory on the
                  verified VM. Compare the full hash with the one printed on this computer.
                </p>
                <Command title="Verify on Linux" cmd="sha256sum relay-worker.tar.gz" />
                <p>
                  Only if the hashes match, unpack the files. Run all worker steps from this folder.
                </p>
                <Command
                  title="Linux worker"
                  cmd="tar -xzf relay-worker.tar.gz && cd relay-worker && sha256sum -c SHA256SUMS"
                />
              </details>
              <details>
                <summary>
                  {installed ? 'Check the installation requirements' : 'How do I prepare a new VM?'}
                </summary>
                <p>
                  Use a supported Linux distribution with systemd. From the worker folder, run{' '}
                  <code>sh scripts/preflight.sh</code> to check KVM access, headers and build tools.
                </p>
                <p>
                  Follow the{' '}
                  <a
                    href="https://docs.virtax.dev/setup/install/one-server"
                    target="_blank"
                    rel="noreferrer"
                  >
                    Virtax one-server guide <ExternalLink />
                  </a>
                  . A missing host module can be expected before installation. Recheck afterwards.
                  Relay cannot import existing VM workloads.
                </p>
                <p>
                  Need two workers? Start with a <a href="#/compute/pair">shared-storage cluster</a>
                  . A one-server installation cannot expand into that topology.
                </p>
              </details>
              <Report result={report} read={read} />
            </>
          )}
          {step === 1 && (
            <>
              <p>
                Use an unprivileged account in the Relay folder. Only continue on a dedicated, empty
                installation. Set an independent shutdown deadline first.
              </p>
              <details>
                <summary>Prepare the worker dependencies</summary>
                <p>
                  Use Python 3.13 and Node.js 22.12+ with npm. Install dependencies before loading
                  any provider configuration. The npm package includes the local PostgreSQL
                  binaries.
                </p>
                <Command
                  title="Worker dependencies"
                  cmd={
                    'python3.13 -m venv .venv &&\n.venv/bin/python -m pip install -r requirements.txt &&\nnpm --prefix web ci --include=dev --include=optional'
                  }
                />
              </details>
              <div className="vmRun">
                <h3>Before starting</h3>
                <p>
                  Verify the host’s existing <code>RELAY_ONE_SERVER_ID</code>, private local{' '}
                  <code>VIRTAX_API</code> and protected SDK credentials. Have the administrator
                  configure these on the worker.
                </p>
                <p>
                  Allow at least 4 GiB of free worker memory and 12 GiB of storage above the pool
                  reserve. The service checks the host and local control before starting.
                </p>
              </div>
              <details>
                <summary>Check the Virtax installation before starting</summary>
                <p>
                  Run this read-only check in the prepared environment. If any of the eight checks
                  fail or are inconclusive, ask the host admin to resolve them before continuing.
                </p>
                <Command
                  title="Local control on Linux"
                  cmd=".venv/bin/python -I -B scripts/compute_check.py --configured"
                />
              </details>
              <Command title="Worker terminal" cmd="./owner-link serve" />
              <p>
                Leave this terminal running. In a second session on the same VM, check the private
                socket.
              </p>
              <Command
                title="Socket check"
                cmd={'test -S .local/web-trial/fleet.sock && echo "Worker socket ready"'}
              />
              <p>
                Wait for <b>Worker socket ready</b>. If a trial ledger already exists, inspect the
                original service. Do not delete it or start over.
              </p>
            </>
          )}
          {step === 2 && (
            <>
              <p>
                Open two terminals in the Relay folder on this computer. Use a trusted personal
                machine. Other local users with access to the gateway could operate the worker.
              </p>
              <h3>Forward only the worker socket</h3>
              <p>
                Set <code>RELAY_SSH_HOST</code> to your verified SSH destination and{' '}
                <code>REMOTE_RELAY</code> to the absolute Relay directory on the worker. Keep paths
                short. Only use an existing, verified host key.
              </p>
              <Command title="Local terminal 1" cmd={forward} />
              <p>
                Leave the forward running. If the socket is in use, check the existing forward
                before proceeding.
              </p>
              <h3>Enable the owner gateway</h3>
              <p>
                Stop the local demo first. Use the same checkout and port. Keep the worker and SSH
                sessions running.
              </p>
              <Command title="Local terminal 2" cmd={'./owner-link fleet --port ' + port} />
              <p>
                When Fleet starts, reload this page. Enabling the gateway alone grants no permission
                to schedule jobs.
              </p>
            </>
          )}
          {step === 3 && (
            <Verify enabled={enabled} result={result} checking={checking} probe={probe} />
          )}
          <footer>
            {step > 0 ? (
              <Button className="outline" onClick={() => go(step - 1)}>
                <ArrowLeft />
                Back
              </Button>
            ) : (
              <span />
            )}
            {step === 0 &&
            report !== undefined &&
            !(Array.isArray(report) && report.every(Boolean)) ? (
              <Button className="outline" onClick={() => read(undefined)}>
                Clear report
              </Button>
            ) : (
              step < 3 && (
                <Button variant="default" className="dark" onClick={() => go(step + 1)}>
                  Next · {steps[step + 1][0]}
                  <ArrowRight />
                </Button>
              )
            )}
          </footer>
        </section>
      </div>
    </div>
  )
}
