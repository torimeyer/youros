import { describe, expect, it } from 'vitest'
import { choiceFromPicker, choiceFromSettings } from './claudeChoice'

// The same pairs the server saves (claude_choice_updates in chat_providers.py).
describe('how Claude is paid for', () => {
  it('Settings decides for chats and background work alike', () => {
    expect(choiceFromSettings('claude_code').pathway).toBe('claude_plan')
    expect(choiceFromSettings('anthropic_api').pathway).toBe('api_key')
    expect(choiceFromSettings('auto').pathway).toBe('auto')
  })

  it('the chat picker never moves background work to the paid key', () => {
    expect(choiceFromPicker('api_key', 'claude_code').preference).toBe('auto')
    expect(choiceFromPicker('api_key', 'anthropic_api').preference).toBe('anthropic_api')
    expect(choiceFromPicker('claude_plan', 'auto').preference).toBe('claude_code')
    expect(choiceFromPicker('auto', 'anthropic_api').preference).toBe('auto')
  })
})
