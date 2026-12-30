import { afterEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { enterDemoMode, exitDemoMode } from './demoMode'

afterEach(() => { exitDemoMode(); vi.unstubAllGlobals() })

it.each([
  ['Demo Mode turns on', () => enterDemoMode()],
  ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
])('an answer that arrives after %s is dropped', async (_what, change) => {
  let answer = (_response: Response) => {}
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => { answer = resolve })))
  const asked = api.get('/tasks')
  await Promise.resolve()
  change()
  answer(new Response(JSON.stringify({ tasks: ['private'] }), { status: 200 }))
  await expect(asked).rejects.toMatchObject({ name: 'AbortError' })
})
