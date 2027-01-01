import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import {
  ClaudeLimitSwitchPrompt,
  findMatchingGooglePlanClaudeModel,
  parseClaudeLimitNotice,
} from './ClaudeLimitSwitchPrompt'
import {
  resetChatOptionsCacheForTests,
  type ChatModelOption,
} from './ChatModelPicker'

const GOOGLE_PLAN_CLAUDE_MODELS: ChatModelOption[] = [
  { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
  { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
  { id: 'claude-opus-5-5-low', label: 'Opus 5.5 (Low)', tier: 'opus', accounts: ['google_plan'] },
  { id: 'claude-opus-5-5-medium', label: 'Opus 5.5 (Medium)', tier: 'opus', accounts: ['google_plan'] },
  { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
  { id: 'claude-sonnet-5-5-low', label: 'Sonnet 5.5 (Low)', tier: 'sonnet', accounts: ['google_plan'] },
  { id: 'claude-sonnet-5-5-medium', label: 'Sonnet 5.5 (Medium)', tier: 'sonnet', accounts: ['google_plan'] },
  { id: 'claude-sonnet-5-5-high', label: 'Sonnet 5.5 (High)', tier: 'sonnet', accounts: ['google_plan'] },
]

describe('ClaudeLimitSwitchPrompt', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetChatOptionsCacheForTests()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('parseClaudeLimitNotice', () => {
    it('extracts reset time from standard Claude limit messages', () => {
      expect(
        parseClaudeLimitNotice("You've hit your 5-hour limit · resets 4:10pm (America/Chicago)"),
      ).toEqual({
        isClaudeLimit: true,
        resetTime: '4:10pm (America/Chicago)',
      })

      expect(parseClaudeLimitNotice("You've hit your weekly limit")).toEqual({
        isClaudeLimit: true,
        resetTime: null,
      })
    })

    it('returns false for non-limit messages', () => {
      expect(parseClaudeLimitNotice('Connection timed out')).toEqual({
        isClaudeLimit: false,
        resetTime: null,
      })
      expect(parseClaudeLimitNotice(null)).toEqual({
        isClaudeLimit: false,
        resetTime: null,
      })
    })
  })

  describe('findMatchingGooglePlanClaudeModel', () => {
    it('matches Opus to Opus and Sonnet to Sonnet on Google plan', () => {
      const opusMatch = findMatchingGooglePlanClaudeModel(
        'claude-opus-5-6',
        GOOGLE_PLAN_CLAUDE_MODELS,
      )
      expect(opusMatch?.model.id).toBe('claude-opus-5-5-high')
      expect(opusMatch?.displayLabel).toBe('Opus 5.5')

      const sonnetMatch = findMatchingGooglePlanClaudeModel(
        'claude-sonnet-5-6',
        GOOGLE_PLAN_CLAUDE_MODELS,
      )
      expect(sonnetMatch?.model.id).toBe('claude-sonnet-5-5-high')
      expect(sonnetMatch?.displayLabel).toBe('Sonnet 5.5')
    })

    it('falls back to closest Google plan Claude model for Haiku and returns null when none exist', () => {
      const haikuMatch = findMatchingGooglePlanClaudeModel(
        'claude-haiku-5-5',
        GOOGLE_PLAN_CLAUDE_MODELS,
      )
      expect(haikuMatch?.model.id).toBe('claude-sonnet-5-5-high')
      expect(haikuMatch?.displayLabel).toBe('Sonnet 5.5')

      expect(
        findMatchingGooglePlanClaudeModel('claude-opus-5-6', [
          { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan'] },
        ]),
      ).toBeNull()
    })
  })

  it('renders plain switch prompt when Auto hits Claude limit and Google plan is connected', () => {
    const onSwitch = vi.fn()
    const onWait = vi.fn()

    render(
      <ClaudeLimitSwitchPrompt
        notice="You've hit your 5-hour limit · resets 4:10pm (America/Chicago)"
        claudePathway="auto"
        currentModelId="claude-opus-5-6"
        claudeModels={GOOGLE_PLAN_CLAUDE_MODELS}
        googlePlanConnected={true}
        onSwitchToGooglePlan={onSwitch}
        onWaitForClaude={onWait}
      />,
    )

    const prompt = screen.getByTestId('claude-limit-switch-prompt')
    expect(prompt).toHaveTextContent(
      'Your Claude plan is out until 4:10pm (America/Chicago). Keep going with Opus 5.5 on your Google plan?',
    )
    expect(prompt.textContent ?? '').not.toContain('\u2014')

    const switchBtn = screen.getByTestId('claude-limit-switch-to-google')
    const waitBtn = screen.getByTestId('claude-limit-wait-for-claude')
    expect(switchBtn.className).toContain('min-h-[44px]')
    expect(waitBtn.className).toContain('min-h-[44px]')

    fireEvent.click(switchBtn)
    expect(onSwitch).toHaveBeenCalledWith('claude-opus-5-5-high', 'opus')

    fireEvent.click(waitBtn)
    expect(onWait).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('claude-limit-switch-prompt')).toBeNull()
  })

  it('stays hidden when pathway is not auto or Google plan is disconnected', () => {
    const { rerender } = render(
      <ClaudeLimitSwitchPrompt
        notice="You've hit your 5-hour limit · resets 4:10pm"
        claudePathway="claude_plan"
        currentModelId="claude-sonnet-5-6"
        claudeModels={GOOGLE_PLAN_CLAUDE_MODELS}
        googlePlanConnected={true}
        onSwitchToGooglePlan={vi.fn()}
      />,
    )
    expect(screen.queryByTestId('claude-limit-switch-prompt')).toBeNull()

    rerender(
      <ClaudeLimitSwitchPrompt
        notice="You've hit your 5-hour limit · resets 4:10pm"
        claudePathway="auto"
        currentModelId="claude-sonnet-5-6"
        claudeModels={GOOGLE_PLAN_CLAUDE_MODELS}
        googlePlanConnected={false}
        onSwitchToGooglePlan={vi.fn()}
      />,
    )
    expect(screen.queryByTestId('claude-limit-switch-prompt')).toBeNull()
  })
})
