import type { LiveChat, LiveChatPage } from './liveChats'

// Made-up chats for Demo Mode. Nothing here comes from a real computer.
const CHATS: Array<{
  chat: Omit<LiveChat, 'key' | 'last_active_at' | 'background'> & { background?: boolean }
  ask: string
  answer: string
  steps: string[]
}> = [
  {
    chat: {
      source: 'claude',
      id: 'demo-claude',
      provider: 'claude',
      app: 'Claude Code',
      project: 'pine-and-peak',
      title: 'Build cabin booking calendar',
      state: 'working',
      age_seconds: 3,
    },
    ask: 'Build the online booking calendar for Pine & Peak Cabins, and have Codex and Gemini review it.',
    answer:
      'I built the cabin date-range picker and availability grid for Pine & Peak Cabins, then ran independent reviews with Codex and Gemini. Codex caught an overlapping-dates double-booking bug, and Gemini flagged mobile calendar tap targets and contrast. Both review fixes are now incorporated with all 18 tests passing, tracked in [pine-and-peak-booking-plan.md](plans/pine-and-peak-booking-plan.md).',
    steps: [
      'Built cabin date-range picker and availability grid',
      'Ran Codex review (caught overlapping-dates double-booking bug)',
      'Ran Gemini review (checked mobile calendar tap targets and contrast)',
      'Incorporated both review fixes and verified all 18 tests pass',
    ],
  },
  {
    chat: {
      source: 'codex',
      id: 'demo-codex',
      provider: 'codex',
      app: 'Codex',
      project: 'pine-and-peak',
      title: 'Review booking overlap guard',
      state: 'open',
      age_seconds: 180,
    },
    ask: 'Review the Pine & Peak Cabins booking branch and check for reservation edge cases before merge.',
    answer:
      'Caught a blocking bug before merge: two guests could reserve the same cabin for overlapping dates when one stay starts before an existing checkout. I documented the fix and test checklist in [pine-and-peak-booking-plan.md](plans/pine-and-peak-booking-plan.md).',
    steps: ['Read a file'],
  },
  {
    chat: {
      source: 'antigravity',
      id: 'demo-gemini',
      provider: 'gemini',
      app: 'Antigravity',
      project: 'pine-and-peak',
      title: 'Review mobile calendar layout',
      state: 'open',
      age_seconds: 660,
    },
    ask: 'Review mobile tap targets and contrast on the Pine & Peak Cabins date picker before merge.',
    answer:
      'Reviewed the cabin date picker on 390px phone screens and flagged two tight tap targets (36px -> 44px) plus low contrast on disabled dates. Re-checked the updated build after the fixes and confirmed all three cabins pass with zero layout issues, logged in [pine-and-peak-booking-plan.md](plans/pine-and-peak-booking-plan.md).',
    steps: [
      'Audited mobile tap targets (flagged 36px -> 44px) and disabled-date contrast',
      'Verified updated build passes with zero layout issues',
    ],
  },
  {
    chat: {
      source: 'antigravity',
      id: 'demo-antigravity-rates',
      provider: 'gemini',
      app: 'Antigravity',
      project: 'pine-and-peak',
      title: 'Check seasonal cabin rates',
      state: 'open',
      age_seconds: 1500,
    },
    ask: 'Verify weekend and holiday nightly rates for all three Pine & Peak cabins.',
    answer:
      'Cedar Ridge and Timberline Loft match the rate sheet. Alpine Creek had a stale weekend rate, so I listed the rows to update.',
    steps: ['Read a file'],
  },
  {
    chat: {
      source: 'claude',
      id: 'demo-claude-older',
      provider: 'claude',
      app: 'Claude Code',
      project: 'pine-and-peak',
      title: 'Polish cabin photo gallery',
      state: 'earlier',
      age_seconds: 21600,
    },
    ask: 'Tune the Pine & Peak cabin photo gallery so cards load cleanly on phones and desktop.',
    answer: 'Updated image aspect ratios and checked all three cabin cards in light and dark mode.',
    steps: ['Edited a file'],
  },
  {
    chat: {
      source: 'codex',
      id: 'demo-codex-bg',
      provider: 'codex',
      app: 'Codex',
      project: 'pine-and-peak',
      title: 'Nightly booking link checker',
      state: 'open',
      age_seconds: 540,
      background: true,
    },
    ask: 'Check every cabin detail and policy link on the Pine & Peak Cabins site.',
    answer: 'Checked 38 cabin and policy links. All 38 returned 200 OK.',
    steps: ['Ran a check'],
  },
]

export function demoLiveChats(): { chats: LiveChat[]; unavailable: string[] } {
  return {
    chats: CHATS.map(({ chat }) => ({
      ...chat,
      key: `${chat.source}:${chat.id}`,
      last_active_at: new Date(Date.now() - chat.age_seconds * 1000).toISOString(),
      background: Boolean(chat.background),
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
      { key: '2', role: 'assistant', text: chat.answer, steps: chat.steps, timestamp: '' },
    ],
    earlier: null,
  }
}
