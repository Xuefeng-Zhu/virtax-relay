import './agentBinding.css'

type Agent = {
  id: string
  model: string
  fingerprint: string
  protocol: 'relay-cli/1' | 'vibe/1'
}

export type AgentPair = Record<'coding' | 'qa', Agent>
export type Profiles = Partial<Record<'github_app' | 'github_form' | 'orders_live', AgentPair>>

export function agentMode(pair?: AgentPair) {
  if (!pair) return 'live'
  const coding = pair.coding.model.startsWith('fixture-')
  const qa = pair.qa.model.startsWith('fixture-')
  if (coding && qa) return 'fixture'
  return coding || qa ? 'mixed' : 'live'
}

export function agentLabel(pair?: AgentPair, live = 'Live coding agent') {
  switch (agentMode(pair)) {
    case 'fixture':
      return 'Offline CLI fixture'
    case 'mixed':
      return 'Mixed · One test fixture'
    default:
      return live
  }
}

export function AgentBinding({ pair, pinned }: { pair?: AgentPair; pinned?: boolean }) {
  if (!pair) return null
  return (
    <section className="agentBinding" aria-label="Agent assignment">
      <strong>
        {agentMode(pair) === 'fixture'
          ? 'Offline CLI fixture · No model calls'
          : agentLabel(pair, pinned ? 'Pinned to this plan' : 'Agent configuration')}
      </strong>
      <dl>
        {(['coding', 'qa'] as const).map((role) => {
          const agent = pair[role]
          return (
            <div key={role}>
              <dt>{role === 'coding' ? 'Coding & repair' : 'Browser QA'}</dt>
              <dd>
                {agent.id === 'vibe' ? 'Mistral Vibe' : agent.id} · {agent.model}
              </dd>
            </div>
          )
        })}
      </dl>
      <details>
        <summary>Adapter fingerprints</summary>
        {(['coding', 'qa'] as const).map((role) => (
          <div key={role}>
            {role === 'coding' ? 'Coding' : 'QA'} · {pair[role].protocol}
            <code>{pair[role].fingerprint}</code>
          </div>
        ))}
      </details>
    </section>
  )
}
