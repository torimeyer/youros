import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { AGENT_GROUPS, AGENT_LINEUP } from './agentLineup'

describe('the agents people can pick', () => {
  const server = readFileSync(resolve(process.cwd(), '../api/services/agent_lineup.py'), 'utf8')

  it('matches the server list, so the page never changes under the person', () => {
    const entries = [...server.matchAll(/_agent\(\n\s+"([^"]+)", "([^"]+)", "([^"]+)",\n\s+"([^"]+)",[\s\S]*?group="([^"]+)"/g)]
    expect(entries.map(([, slug, name, icon, description, group]) => ({ id: `builtin-${slug}`, group, name, icon, description }))).toEqual(AGENT_LINEUP)
    expect(AGENT_LINEUP).toHaveLength(14)
  })

  it('puts every agent in a named group, and names the groups the same', () => {
    for (const { id, heading } of AGENT_GROUPS) {
      expect(server).toContain(`"${id}": "${heading}"`)
      expect(AGENT_LINEUP.some((agent) => agent.group === id)).toBe(true)
    }
  })
})
