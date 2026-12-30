import { describe, expect, it } from 'vitest'
import { AGENT_GROUPS, AGENT_LINEUP } from './agentLineup'

describe('the agents people can pick', () => {
  it('puts all fourteen in a named group', () => {
    expect(AGENT_LINEUP).toHaveLength(14)
    const groups = AGENT_GROUPS.map((group) => group.id)
    for (const agent of AGENT_LINEUP) expect(groups).toContain(agent.group)
  })
})
