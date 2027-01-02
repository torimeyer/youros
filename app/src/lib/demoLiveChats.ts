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
      project: 'keycraft-65',
      title: 'Build 65% keyboard studio',
      state: 'working',
      age_seconds: 3,
    },
    ask: 'Build the KeyCraft 65 custom 65% mechanical keyboard studio, and have Codex and Gemini review it.',
    answer:
      'I built the staggered 68-key 65% keyboard preview, anodized case and PBT colorway swatches, and brass plate engraving for KeyCraft 65, then ran independent reviews with Codex and Gemini. Codex caught `applyColorway()` wiping `plateLabel` and bypassing `calculateTotal()`, and Gemini flagged 36px mobile swatch tap targets. Both review fixes are now incorporated with all 48 combination tests passing, tracked in [keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md).',
    steps: [
      'Built staggered 68-key 65% preview and plate engraving input',
      'Ran Codex review (caught applyColorway() surcharge and plateLabel reset)',
      'Ran Gemini review (checked 44px mobile swatches and >= 10.9:1 legend contrast)',
      'Incorporated both review fixes and verified all 48 combination tests pass',
    ],
  },
  {
    chat: {
      source: 'codex',
      id: 'demo-codex',
      provider: 'codex',
      app: 'Codex',
      project: 'keycraft-65',
      title: 'Review 48-combo pricing math',
      state: 'open',
      age_seconds: 180,
    },
    ask: 'Review the KeyCraft 65 configurator branch and check all 48 case, colorway, and switch combinations before merge.',
    answer:
      'Caught a blocking state-reset bug before merge: `applyColorway()` returned `{ ...preset, total: BASE_PRICE + preset.price }`, wiping `plateLabel` and dropping Anodized Silver (+$20) and Silent Tactile (+$10) surcharges. I documented the 3-line `calculateTotal(next)` fix and 48/48 test checklist in [keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md).',
    steps: ['Read a file'],
  },
  {
    chat: {
      source: 'antigravity',
      id: 'demo-gemini',
      provider: 'gemini',
      app: 'Antigravity',
      project: 'keycraft-65',
      title: 'Audit mobile swatch contrast',
      state: 'open',
      age_seconds: 660,
    },
    ask: 'Review mobile swatch tap targets and key-legend contrast on KeyCraft 65 before merge.',
    answer:
      'Reviewed the keyboard studio on 390px phone screens and lifted colorway and switch swatch tap targets from 36px to 44px. Re-checked the updated build and confirmed >= 10.9:1 WCAG key-legend contrast across Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige, logged in [keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md).',
    steps: [
      'Audited mobile swatch tap targets (36px -> 44px) and >= 10.9:1 legend contrast',
      'Verified updated build passes across all 4 colorways with zero layout issues',
    ],
  },
  {
    chat: {
      source: 'antigravity',
      id: 'demo-antigravity-rates',
      provider: 'gemini',
      app: 'Antigravity',
      project: 'keycraft-65',
      title: 'Check PBT legend contrast',
      state: 'open',
      age_seconds: 1500,
    },
    ask: 'Verify WCAG legend contrast ratios across all four KeyCraft 65 PBT keycap colorways.',
    answer:
      'Tokyo Night, Matcha Cream, and Deep Forest exceed 11.4:1 contrast. 90s Beige hits 10.9:1 after darkening the warm charcoal sub-legends.',
    steps: ['Read a file'],
  },
  {
    chat: {
      source: 'claude',
      id: 'demo-claude-older',
      provider: 'claude',
      app: 'Claude Code',
      project: 'keycraft-65',
      title: 'Tune Web Audio switch clicks',
      state: 'earlier',
      age_seconds: 21600,
    },
    ask: 'Add muted-by-default Web Audio switch sound previews for Tactile, Linear, and Silent Tactile switches.',
    answer: 'Synthesized Tactile, Linear, and Silent Tactile keystroke envelopes via Web Audio API with Sound: Off by default and zero external audio files.',
    steps: ['Edited a file'],
  },
  {
    chat: {
      source: 'codex',
      id: 'demo-codex-bg',
      provider: 'codex',
      app: 'Codex',
      project: 'keycraft-65',
      title: 'Nightly 48-build matrix check',
      state: 'open',
      age_seconds: 540,
      background: true,
    },
    ask: 'Run all 48 case, colorway, and switch combinations across forward and reverse selection orders.',
    answer: 'Checked all 48 combinations across 6 selection orders (288 assertions). All 288 totals and plateLabel checks passed.',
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
