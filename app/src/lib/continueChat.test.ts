import { describe, expect, it } from 'vitest'
import {
  buildContinuedChatDraft,
  MAX_CHAT_TABS,
  MAX_CONTINUED_CHARS,
  MAX_CONTINUED_MESSAGES,
  TRUNCATED_MESSAGE_NOTE,
} from './continueChat'
import type { LiveChat, LiveChatMessage } from './liveChats'
import type { ModelLimitsResponse, ProviderModelLimits } from '../pages/usage/types'

const makeChat = (over: Partial<LiveChat & { sourcePath?: string }> = {}) => ({
  key: 'claude:ext-1',
  source: 'claude' as const,
  id: 'ext-1',
  provider: 'claude' as const,
  app: 'Claude Code',
  title: 'Refactor sidebar',
  project: 'torios',
  last_active_at: '2026-12-28T12:00:00Z',
  age_seconds: 30,
  state: 'open' as const,
  background: false,
  sourcePath: '/tmp/claude/ext-1.jsonl',
  ...over,
})

const makeMsg = (
  key: string,
  role: 'user' | 'assistant',
  text: string,
  over: Partial<LiveChatMessage> = {},
): LiveChatMessage => ({
  key,
  role,
  text,
  steps: [],
  timestamp: '2026-12-28T12:00:00Z',
  ...over,
})

const okProviderLimits = (): ProviderModelLimits => ({
  quota_windows: [
    {
      window_key: 'five_hour',
      label: '5-hour',
      status: 'ok',
      used_percent: 25,
      resets_at_epoch: null,
      resets_at_iso: null,
      observed_at_epoch: null,
      observed_at_iso: null,
      is_expired: false,
    },
    {
      window_key: 'seven_day',
      label: 'Weekly',
      status: 'ok',
      used_percent: 40,
      resets_at_epoch: null,
      resets_at_iso: null,
      observed_at_epoch: null,
      observed_at_iso: null,
      is_expired: false,
    },
  ],
  model_limits: [],
})

const makeModelLimits = (
  over: Partial<Record<'claude' | 'codex' | 'gemini', ProviderModelLimits>> = {},
): ModelLimitsResponse => ({
  ledger_revision: 1,
  claude: okProviderLimits(),
  codex: okProviderLimits(),
  gemini: okProviderLimits(),
  ...over,
})

describe('buildContinuedChatDraft', () => {
  it('reopens an existing tab if continued_from.id already matches', () => {
    const result = buildContinuedChatDraft({
      chat: makeChat({ id: 'ext-42' }),
      messages: [makeMsg('1', 'user', 'Hi'), makeMsg('2', 'assistant', 'Hello')],
      existingTabs: [{ id: 'tab-existing', continued_from: { id: 'ext-42' } }],
    })

    expect(result).toEqual({ kind: 'reopen', tabId: 'tab-existing' })
  })

  it('returns prefill_draft when there is no AI reply yet', () => {
    const result = buildContinuedChatDraft({
      chat: makeChat(),
      messages: [
        makeMsg('1', 'user', 'First prompt'),
        makeMsg('2', 'assistant', '   ', { steps: ['Read a file'] }),
        makeMsg('3', 'user', 'Second prompt'),
      ],
      existingTabs: [],
    })

    expect(result.kind).toBe('prefill_draft')
    if (result.kind !== 'prefill_draft') return
    expect(result.draftText).toBe('Second prompt')
    expect(result.provider).toBe('claude')
    expect(result.continued_from).toEqual({
      app: 'Claude Code',
      id: 'ext-1',
      title: 'Refactor sidebar',
      sourcePath: '/tmp/claude/ext-1.jsonl',
    })
  })

  it('filters empty step-only items, marks truncated messages, keeps timestamps, and assigns unique IDs', () => {
    const result = buildContinuedChatDraft({
      chat: makeChat(),
      messages: [
        makeMsg('1', 'user', 'Start here', { timestamp: '2026-12-28T11:00:00Z' }),
        makeMsg('2', 'assistant', '', { steps: ['Ran a command'] }),
        makeMsg('3', 'assistant', 'Trimmed reply', {
          truncated: true,
          timestamp: '2026-12-28T11:01:00Z',
        }),
      ],
      existingTabs: [],
    })

    expect(result.kind).toBe('create')
    if (result.kind !== 'create') return
    expect(result.messages).toHaveLength(2)
    expect(result.messages[0].content).toBe('Start here')
    expect(result.messages[0].timestamp).toBe('2026-12-28T11:00:00Z')
    expect(result.messages[1].content).toContain(TRUNCATED_MESSAGE_NOTE)
    expect(result.messages[1].content).toContain('Trimmed reply')
    expect(result.messages[1].timestamp).toBe('2026-12-28T11:01:00Z')
    expect(result.messages[0].id).not.toBe(result.messages[1].id)
    expect(result.messages[0].id).not.toBe('1')
  })

  it('keeps newest messages up to 18 messages and 50,000 characters', () => {
    const manyMessages: LiveChatMessage[] = Array.from({ length: 24 }, (_, idx) =>
      makeMsg(`m-${idx}`, idx % 2 === 0 ? 'user' : 'assistant', `Message number ${idx}`),
    )

    const byCount = buildContinuedChatDraft({
      chat: makeChat(),
      messages: manyMessages,
      existingTabs: [],
    })
    expect(byCount.kind).toBe('create')
    if (byCount.kind === 'create') {
      expect(byCount.messages).toHaveLength(MAX_CONTINUED_MESSAGES)
      expect(byCount.messages[0].content).toBe('Message number 6')
      expect(byCount.messages[17].content).toBe('Message number 23')
      expect(byCount.trimmedCount).toBe(6)
    }

    const hugeMessages: LiveChatMessage[] = [
      makeMsg('h1', 'user', 'A'.repeat(20_000)),
      makeMsg('h2', 'assistant', 'B'.repeat(20_000)),
      makeMsg('h3', 'user', 'C'.repeat(20_000)),
      makeMsg('h4', 'assistant', 'D'.repeat(20_000)),
    ]
    const byChars = buildContinuedChatDraft({
      chat: makeChat(),
      messages: hugeMessages,
      existingTabs: [],
    })
    expect(byChars.kind).toBe('create')
    if (byChars.kind === 'create') {
      const totalChars = byChars.messages.reduce((sum, m) => sum + m.content.length, 0)
      expect(totalChars).toBeLessThanOrEqual(MAX_CONTINUED_CHARS)
      expect(byChars.messages).toHaveLength(2)
      expect(byChars.messages[0].content.startsWith('C')).toBe(true)
      expect(byChars.messages[1].content.startsWith('D')).toBe(true)
    }
  })

  it('surfaces limitWarning and alternativeProviders when provider is at limit or not connected', () => {
    const limits = makeModelLimits({
      claude: {
        quota_windows: [
          {
            window_key: 'five_hour',
            label: '5-hour',
            status: 'cooldown_rejected',
            used_percent: 100,
            resets_at_epoch: null,
            resets_at_iso: null,
            observed_at_epoch: null,
            observed_at_iso: null,
            is_expired: false,
          },
        ],
        model_limits: [],
      },
      codex: {
        quota_windows: [
          {
            window_key: 'seven_day',
            label: 'Weekly',
            status: 'ok',
            used_percent: 100,
            resets_at_epoch: null,
            resets_at_iso: null,
            observed_at_epoch: null,
            observed_at_iso: null,
            is_expired: false,
          },
        ],
        model_limits: [],
      },
    })

    const atLimit = buildContinuedChatDraft({
      chat: makeChat({ provider: 'claude' }),
      messages: [makeMsg('1', 'user', 'Hi'), makeMsg('2', 'assistant', 'Hello')],
      existingTabs: [],
      modelLimits: limits,
      availableProviders: ['claude', 'codex', 'gemini'],
    })

    expect(atLimit.kind).toBe('create')
    if (atLimit.kind === 'create') {
      expect(atLimit.limitWarning).toContain('5-hour limit')
      expect(atLimit.alternativeProviders).toEqual(['gemini'])
      expect(atLimit.recommendedProvider).toBe('gemini')
    }

    const disconnected = buildContinuedChatDraft({
      chat: makeChat({ provider: 'codex', source: 'codex', app: 'Codex' }),
      messages: [makeMsg('1', 'user', 'Hi'), makeMsg('2', 'assistant', 'Hello')],
      existingTabs: [],
      modelLimits: null,
      availableProviders: ['claude', 'gemini'],
    })

    expect(disconnected.kind).toBe('create')
    if (disconnected.kind === 'create') {
      expect(disconnected.limitWarning).toContain('not connected')
      expect(disconnected.alternativeProviders).toEqual(['claude', 'gemini'])
      expect(disconnected.recommendedProvider).toBe('claude')
    }
  })

  it('sets willEvictOldest when existingTabs reaches 25 and ignores missing modelLimits gracefully', () => {
    const tabs = Array.from({ length: MAX_CHAT_TABS }, (_, idx) => ({ id: `tab-${idx}` }))
    const result = buildContinuedChatDraft({
      chat: makeChat(),
      messages: [makeMsg('1', 'user', 'Hi'), makeMsg('2', 'assistant', 'Hello')],
      existingTabs: tabs,
      modelLimits: undefined,
    })

    expect(result.kind).toBe('create')
    if (result.kind !== 'create') return
    expect(result.willEvictOldest).toBe(true)
    expect(result.limitWarning).toBeNull()
    expect(result.recommendedProvider).toBe('claude')
  })
})
