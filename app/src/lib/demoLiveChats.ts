import type { LiveChat, LiveChatPage } from './liveChats'

// Made-up chats for Demo Mode. Nothing here comes from a real computer.
const CHATS: Array<{
  chat: Omit<LiveChat, 'key' | 'last_active_at' | 'background'>
  ask: string
  answer: string
  step: string
}> = [
  {
    chat: {
      source: 'claude', id: 'demo-claude', provider: 'claude', app: 'Claude Code', project: 'demo-shop',
      title: 'Fix the discount code on the checkout page', state: 'working', age_seconds: 3,
    },
    ask: 'The discount code is applied twice at checkout. Can you find out why?',
    answer: 'Found it. The code was applied once on the cart page and again at checkout. I am removing the second one and adding a test.',
    step: 'Edited a file',
  },
  {
    chat: {
      source: 'codex', id: 'demo-codex', provider: 'codex', app: 'Codex', project: 'demo-shop',
      title: 'Review the checkout plan', state: 'open', age_seconds: 240,
    },
    ask: 'Review the checkout plan and tell me what is missing.',
    answer: 'The plan is close. It does not say what happens when a code expires while someone is paying.',
    step: 'Read a file',
  },
  {
    chat: {
      source: 'antigravity', id: 'demo-gemini', provider: 'gemini', app: 'Antigravity', project: 'demo-shop',
      title: 'Design the order confirmation screen', state: 'open', age_seconds: 720,
    },
    ask: 'Design a simple order confirmation screen for phones.',
    answer: 'Here is a first version: the order number at the top, a clear delivery date, and one button to track the order.',
    step: 'Wrote a file',
  },
]

export function demoLiveChats(): { chats: LiveChat[]; unavailable: string[] } {
  return {
    chats: CHATS.map(({ chat }) => ({
      ...chat,
      key: `${chat.source}:${chat.id}`,
      last_active_at: new Date(Date.now() - chat.age_seconds * 1000).toISOString(),
      background: false,
    })),
    unavailable: [],
  }
}

export function demoLiveChatPage(id: string): LiveChatPage | null {
  const chat = CHATS.find((c) => c.chat.id === id)
  if (!chat) return null
  return {
    messages: [
      { key: '1', role: 'user', text: chat.ask, steps: [], timestamp: '' },
      { key: '2', role: 'assistant', text: chat.answer, steps: [chat.step], timestamp: '' },
    ],
    earlier: null,
  }
}
