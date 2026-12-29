import { afterEach, expect, it } from 'vitest'
import { AGENT_LINEUP } from '../data/agentLineup'
import { api } from './api'
import { enterDemoMode, exitDemoMode } from './demoMode'

afterEach(() => exitDemoMode())

it('Demo Mode shows the real agents with their questions', async () => {
  enterDemoMode()
  const { templates } = await api.get<{ templates: Array<Record<string, unknown>> }>('/agents/persona-templates?persona=pm')
  expect(templates.map((t) => t.name)).toEqual(AGENT_LINEUP.map((a) => a.name))
  expect(templates[6].user_inputs).toEqual(AGENT_LINEUP[6].user_inputs)
  expect(await api.get('/agents/user-templates')).toEqual({ templates: [] })
})
