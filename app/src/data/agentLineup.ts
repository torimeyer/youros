import lineup from './agentLineup.json'

/**
 * The agents people can pick, with their questions, so the page has them before
 * the computer answers. agentLineup.json is made from
 * api/services/agent_lineup.py, and a server test keeps the two equal.
 */
export type AgentGroup = 'daily' | 'research' | 'projects'

export interface AgentQuestion {
  key: string
  label: string
  placeholder?: string
  type: 'text' | 'textarea' | 'select' | 'chips' | 'multi_chips'
  options?: string[]
  required?: boolean
  advanced?: boolean
  /** The answer already chosen when the window opens. */
  default?: string
}

export interface LineupAgent {
  id: string
  group: AgentGroup
  name: string
  icon: string
  description: string
  user_inputs: AgentQuestion[]
}

export const AGENT_GROUPS: { id: AgentGroup; heading: string }[] = [
  { id: 'daily', heading: 'Your day' },
  { id: 'research', heading: 'Research and decisions' },
  { id: 'projects', heading: 'Projects and code' },
]

export const AGENT_LINEUP = lineup as LineupAgent[]
