import { describe, expect, it } from 'vitest'
import { mergeNewest, prependEarlier, quietLabel, toBlocks, type LiveChatMessage } from './liveChats'

const msg = (key: string, text = key, steps: string[] = []): LiveChatMessage =>
  ({ key, role: 'assistant', text, steps, timestamp: '' })
const keys = (page: { messages: LiveChatMessage[] }) => page.messages.map((m) => m.key)

describe('liveChats', () => {
  it('adds only new messages and keeps the older page marker', () => {
    const merged = mergeNewest({ messages: [msg('1'), msg('2')], earlier: 50 }, { messages: [msg('2'), msg('3')], earlier: 90 })
    expect(keys(merged)).toEqual(['1', '2', '3'])
    expect(merged.earlier).toBe(50)
  })

  it('starts over when so much arrived that the pages no longer touch', () => {
    const merged = mergeNewest({ messages: [msg('1')], earlier: null }, { messages: [msg('8'), msg('9')], earlier: 700 })
    expect(keys(merged)).toEqual(['8', '9'])
    expect(merged.earlier).toBe(700)
  })

  it('puts earlier messages first without repeats', () => {
    const page = prependEarlier({ can_reply: true, messages: [msg('2'), msg('3')], earlier: 20 }, { messages: [msg('1'), msg('2')], earlier: null })
    expect(keys(page)).toEqual(['1', '2', '3'])
    expect(page.can_reply).toBe(true)
    expect(page.earlier).toBeNull()
  })

  it('folds a run of steps into one line', () => {
    const blocks = toBlocks([
      msg('1', 'Starting', ['Ran a command']), msg('2', '', ['Ran a command']), msg('3', '', ['Read a file']), msg('4', 'Done'),
    ])
    expect(blocks.map((b) => (b.kind === 'steps' ? b.text : b.message.text))).toEqual([
      'Starting', 'Ran a command (2 times) · Read a file', 'Done',
    ])
  })

  it('says how long a chat has been quiet', () => {
    expect([10, 240, 7300].map(quietLabel)).toEqual(['Just now', 'Quiet for 4m', 'Quiet for 2h'])
  })
})
