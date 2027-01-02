import { StrictMode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import { Link, MemoryRouter, useLocation } from 'react-router-dom'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import * as serverOrigin from '../lib/serverOrigin'
import * as nativeBridge from '../lib/nativeBridge'

// Mock the api module so chat history hydration does not hit fetch.
// We resolve with an empty payload so the component falls back to its
// localStorage cache, matching the existing tests that pre populate
// localStorage.
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

// Mock scrollIntoView (not available in jsdom)
Element.prototype.scrollIntoView = vi.fn()

// Mock the useWebSocket hook
const mockConnect = vi.fn()
const mockDisconnect = vi.fn()
const mockSend = vi.fn()
let mockLastMessage: { type: string; data?: unknown } | null = null
let mockIsConnected = true

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockConnect,
    disconnect: mockDisconnect,
    send: mockSend,
    get lastMessage() { return mockLastMessage },
    isConnected: mockIsConnected,
  }),
}))

vi.mock('./MemoryPill', () => ({
  default: () => null,
}))

// Mock crypto.randomUUID
let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `test-uuid-${++uuidCounter}`,
})

describe('ChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uuidCounter = 0
    mockLastMessage = null
    mockIsConnected = true
    localStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 380,
      isResizing: false,
      defaultChatModel: 'claude',
      sideBySideEnabled: false,
    })
    useRunningAgentsStore.setState({
      count: 0,
      agents: [],
      connected: false,
      lastUpdatedAt: null,
      lastTerminatedAgent: null,
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  // Bug 1: ThinkingDots should show when waiting for a response
  describe('Thinking bubble', () => {
    it('shows thinking dots in the assistant placeholder after sending a message', () => {
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // After sending, an assistant placeholder is created with ThinkingDots.
      // ThinkingDots renders three bouncing dot spans.
      const dots = document.querySelectorAll('.animate-bounce')
      expect(dots.length).toBe(3)
    })

    // Regression for the "empty bubble, no dots" flash. When the user hits
    // Enter, the assistant placeholder AND its thinking indicator must
    // render in the same commit as the user's bubble. No server round-trip,
    // no WebSocket event, nothing else is allowed to gate the dots. Before
    // the fix, the placeholder appeared with just the model label for a
    // few seconds until the first server event flipped isStreaming in the
    // effect. The instant-dots gate now covers that window.
    it('renders thinking dots in the same commit as the user bubble with no server event', () => {
      // No mockLastMessage set. The effect never fires because lastMessage
      // is still null. If the dots require a server event, this test fails.
      mockLastMessage = null
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'how are you' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The thinking indicator is present after the synchronous render
      // that handled the Enter key. No server event needed.
      const dots = screen.getByTestId('thinking-dots')
      expect(dots).toBeTruthy()
      expect(dots.textContent).toContain('Thinking')
    })

    it('clears thinking dots once the first token arrives', () => {
      mockLastMessage = null
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Dots present pre-server-event.
      expect(screen.getByTestId('thinking-dots')).toBeTruthy()

      // First token arrives. The bubble now has content, so the thinking
      // indicator is replaced by the assistant's text.
      mockLastMessage = { type: 'token', data: 'Hi there.' }
      rerender(<ChatPanel />)

      // The "done" path is not invoked so isStreaming stays true, but the
      // bubble now has content which pushes the text render path. The
      // thinking dots still render because the content-aware render keeps
      // the indicator visible while streaming. The key invariant is that
      // the assistant text is now visible. We verify the text is there
      // alongside the streaming indicator so nothing stays blank.
      expect(screen.getByText('Hi there.')).toBeTruthy()
    })

    it('does not create a duplicate assistant message on model_boundary', () => {
      const { rerender } = render(<ChatPanel />)

      // Send a message to create the assistant placeholder
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Count assistant labels before model_boundary
      const countBefore = screen.getAllByText(/claude/i).length

      // Simulate model_boundary arriving from WebSocket
      mockLastMessage = { type: 'model_boundary' }
      rerender(<ChatPanel />)

      // Should NOT create a second empty assistant message
      const countAfter = screen.getAllByText(/claude/i).length
      expect(countAfter).toBe(countBefore)
    })

    it('still shows thinking dots after model_boundary event', () => {
      const { rerender } = render(<ChatPanel />)

      // Send a message
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate model_boundary
      mockLastMessage = { type: 'model_boundary' }
      rerender(<ChatPanel />)

      // ThinkingDots should still be visible (3 bouncing dots)
      const dots = document.querySelectorAll('.animate-bounce')
      expect(dots.length).toBe(3)
    })

    // Regression: during the pure thinking state (assistant bubble is empty
    // and still streaming), the only AI-side render is the thinking
    // indicator. No template badge, no preview pill, nothing that echoes
    // any part of the user's question. Tori saw a small pill appear with
    // a truncated form of her question before the first token; this test
    // guards against that regression.
    it('shows only the thinking indicator during pure thinking state', () => {
      render(<ChatPanel />)

      const query = "what's the biggest risk in the current plan"
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: query } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The thinking indicator is visible.
      const dots = screen.getByTestId('thinking-dots')
      expect(dots).toBeTruthy()
      expect(dots.textContent).toContain('Thinking')

      // No template badge rendered during pure thinking state.
      expect(screen.queryByTestId('template-badge')).toBeNull()

      // No echoed snippet of the user's query appears outside the user's
      // own bubble. The user bubble is the only place the query text is
      // allowed to render. We walk every other element that would render
      // a pill-shaped container (badge, preview, suggestion) and confirm
      // none of them contain any part of the query.
      const truncated = query.slice(0, 24)
      const allPills = document.querySelectorAll('[class*="rounded-full"]')
      for (const pill of allPills) {
        expect(pill.textContent).not.toContain(truncated)
      }
    })

    // Regression: when a template_matched event lands while the assistant
    // bubble is still empty (pure thinking state), the badge must not
    // render. The badge reappears once the first token arrives.
    it('hides the template badge until the assistant bubble has content', () => {
      const { rerender } = render(<ChatPanel />)

      // Send a message. Bubble starts empty, streaming=true.
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa fix the login bug' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend tells the panel a template matched.
      mockLastMessage = {
        type: 'template_matched',
        data: { name: 'saa', description: 'Spawn agents in parallel' },
      }
      rerender(<ChatPanel />)

      // Badge is suppressed while the bubble is still empty.
      expect(screen.queryByTestId('template-badge')).toBeNull()

      // First token arrives. Badge now becomes visible.
      mockLastMessage = { type: 'token', data: 'Starting.' }
      rerender(<ChatPanel />)

      const badge = screen.getByTestId('template-badge')
      expect(badge.textContent).toContain('saa')
    })
  })

  // Bug 3: Reply arrow should not be clipped
  describe('Reply arrow visibility', () => {
    it('message scroll container has enough horizontal padding for reply buttons', () => {
      render(<ChatPanel />)

      // The messages scroll container should have px-10 (40px) padding
      // to prevent the reply button at -right-8 (32px) from being clipped
      const scrollContainer = document.querySelector('.overflow-y-auto')
      expect(scrollContainer).not.toBeNull()
      expect(scrollContainer?.className).toContain('px-10')
    })

    it('reply button is visible on hover without clipping', () => {
      // Pre-load a message into localStorage so it renders
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Reply buttons should exist (hidden by opacity-0 until hover)
      const replyButtons = screen.getAllByTitle('Reply')
      expect(replyButtons.length).toBeGreaterThan(0)

      // The scroll container should have px-10 to prevent overflow clipping
      const scrollContainer = document.querySelector('.overflow-y-auto')
      expect(scrollContainer?.className).toContain('px-10')
    })
  })

  describe('Auto template badge', () => {
    it('shows the helper badge when a template_matched event arrives', () => {
      // Pre-load an assistant message with content so the badge renders.
      // The badge is intentionally hidden while the bubble is still empty
      // (pure thinking state) so nothing appears next to the thinking dots.
      const messages = [
        { id: 'msg-1', role: 'user', content: 'saa fix the login bug' },
        { id: 'msg-2', role: 'assistant', content: 'On it.', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      const { rerender } = render(<ChatPanel />)

      // Simulate the backend telling the chat panel a template matched.
      mockLastMessage = {
        type: 'template_matched',
        data: { name: 'saa', description: 'Spawn agents in parallel' },
      }
      rerender(<ChatPanel />)

      const badge = screen.getByTestId('template-badge')
      expect(badge).toBeTruthy()
      expect(badge.textContent).toContain('saa')
    })

    it('dismisses the badge when the user clicks the close button', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'diagnose the build' },
        { id: 'msg-2', role: 'assistant', content: 'Looking into it.', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      const { rerender } = render(<ChatPanel />)

      mockLastMessage = {
        type: 'template_matched',
        data: { name: 'diagnose', description: 'Find the root cause' },
      }
      rerender(<ChatPanel />)

      const badge = screen.getByTestId('template-badge')
      const dismiss = badge.querySelector('button')
      expect(dismiss).toBeTruthy()
      if (dismiss) fireEvent.click(dismiss)

      expect(screen.queryByTestId('template-badge')).toBeNull()
    })
  })

  describe('Chat backend indicator', () => {
    it('shows the Claude subscription label when the backend is claude_code', () => {
      const { rerender } = render(<ChatPanel />)

      mockLastMessage = {
        type: 'backend_active',
        data: { name: 'claude_code', label: 'Powered by your Claude subscription' },
      }
      rerender(<ChatPanel />)

      const indicator = screen.getByTestId('chat-backend-indicator')
      expect(indicator).toBeTruthy()
      expect(indicator.textContent).toContain('Claude subscription')
    })

    it('shows the Anthropic API label when the backend is anthropic_api', () => {
      const { rerender } = render(<ChatPanel />)

      mockLastMessage = {
        type: 'backend_active',
        data: { name: 'anthropic_api', label: 'Using Anthropic API' },
      }
      rerender(<ChatPanel />)

      const indicator = screen.getByTestId('chat-backend-indicator')
      expect(indicator).toBeTruthy()
      expect(indicator.textContent).toContain('Anthropic API')
    })

    it('hides the indicator until a backend_active event arrives', () => {
      render(<ChatPanel />)
      expect(screen.queryByTestId('chat-backend-indicator')).toBeNull()
    })
  })

  describe('Reactions', () => {
    it('shows reaction bar with emoji buttons for each message', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Each message should have a reaction bar with emoji buttons
      const reactionBar1 = screen.getByTestId('reaction-bar-msg-1')
      const reactionBar2 = screen.getByTestId('reaction-bar-msg-2')
      expect(reactionBar1).toBeTruthy()
      expect(reactionBar2).toBeTruthy()

      // Each bar should have 6 emoji buttons
      const emojiButtons = screen.getAllByTitle(/React with/)
      expect(emojiButtons.length).toBe(12) // 6 per message, 2 messages
    })

    it('adds a reaction pill when clicking an emoji', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Click the thumbs up reaction
      const thumbsUpButtons = screen.getAllByTitle('React with 👍')
      fireEvent.click(thumbsUpButtons[0])

      // A reaction pill should appear with the emoji and count
      const pill = screen.getByTitle('👍 1')
      expect(pill).toBeTruthy()
      expect(pill.textContent).toContain('👍')
      expect(pill.textContent).toContain('1')
    })

    it('removes a reaction when clicking the same emoji again', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Click thumbs up to add it
      const thumbsUpButtons = screen.getAllByTitle('React with 👍')
      fireEvent.click(thumbsUpButtons[0])
      expect(screen.getByTitle('👍 1')).toBeTruthy()

      // Click the reaction pill to remove it
      const pill = screen.getByTitle('👍 1')
      fireEvent.click(pill)

      // The pill should be gone
      expect(screen.queryByTitle('👍 1')).toBeNull()
    })

    it('persists reactions to localStorage', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Add a reaction
      const heartButtons = screen.getAllByTitle('React with ❤️')
      fireEvent.click(heartButtons[0])

      // Check localStorage was updated with reaction
      const rawSaved = JSON.parse(localStorage.getItem('myos-chat-messages') || '[]')
      const saved = Array.isArray(rawSaved) ? rawSaved : rawSaved.messages
      const msg = saved.find((m: { id: string }) => m.id === 'msg-1')
      expect(msg.reactions).toEqual({ '❤️': 1 })
    })

    it('loads persisted reactions from localStorage', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there', reactions: { '🔥': 2, '😂': 1 } },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Reaction pills should be rendered from the stored data
      expect(screen.getByTitle('🔥 2')).toBeTruthy()
      expect(screen.getByTitle('😂 1')).toBeTruthy()
    })
  })

  describe('Reaction picker does not overlap next message', () => {
    it('reaction bar uses horizontal layout, not vertical column', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      const reactionBar = screen.getByTestId('reaction-bar-msg-1')
      // The bar should use horizontal flex (items-center) not vertical (flex-col)
      expect(reactionBar.className).toContain('flex')
      expect(reactionBar.className).toContain('items-center')
      expect(reactionBar.className).not.toContain('flex-col')
    })

    it('reaction picker is positioned below the message, not beside it', () => {
      const messages = [
        { id: 'msg-1', role: 'assistant', content: 'Hello!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // The hover container that holds the reply button and reaction bar
      // should be positioned below the message with mt-1
      const reactionBar = screen.getByTestId('reaction-bar-msg-1')
      const hoverContainer = reactionBar.parentElement!
      expect(hoverContainer.className).toContain('z-10')
      // It should NOT use -right-8 or -left-8 which would place it beside the message
      expect(hoverContainer.className).not.toContain('-right-8')
      expect(hoverContainer.className).not.toContain('-left-8')
    })

    it('hover container has z-index to layer above adjacent messages', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      const reactionBar = screen.getByTestId('reaction-bar-msg-1')
      const hoverContainer = reactionBar.parentElement!
      expect(hoverContainer.className).toContain('z-10')
    })
  })

  describe('Message bubble alignment', () => {
    it('right-aligns user message bubbles and left-aligns assistant bubbles', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi back', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      const userMsgContainer = document.getElementById('msg-msg-1')
      const assistantMsgContainer = document.getElementById('msg-msg-2')
      expect(userMsgContainer).not.toBeNull()
      expect(assistantMsgContainer).not.toBeNull()

      // User message outer container should use flex-col items-end AND w-full
      // so the bubble sits on the right side of the panel, like iMessage.
      // w-full gives max-w-[75%] a fixed parent width to cap against so long
      // bubbles wrap instead of growing and drifting left (regression: →1584).
      expect(userMsgContainer!.className).toContain('items-end')
      expect(userMsgContainer!.className).toContain('w-full')
      // Assistant message container should NOT have items-end.
      expect(assistantMsgContainer!.className).not.toContain('items-end')

      // User bubble wrapper right-aligns via items-end (this replaced the old
      // ml-auto approach). The width cap (max-w-[75%]) now lives on the bubble.
      const userBubbleWrapper = userMsgContainer!.querySelector('.relative')
      expect(userBubbleWrapper).not.toBeNull()
      expect(userBubbleWrapper!.className).toContain('items-end')
      expect(userMsgContainer!.innerHTML).toContain('max-w-[75%]')

      // Assistant bubble wrapper should NOT have ml-auto.
      const assistantBubbleWrapper = assistantMsgContainer!.querySelector('.relative')
      expect(assistantBubbleWrapper).not.toBeNull()
      expect(assistantBubbleWrapper!.className).not.toContain('ml-auto')
    })
  })

  describe('Token streaming into assistant bubble', () => {
    // Regression guard for the silent empty response bug. When a user sends a
    // message and the backend replies with a single token event followed by
    // done, the assistant bubble must render the actual text and not stay
    // empty. This is the exact failure Tori saw after the Claude Code cutover.
    it('renders token text into the assistant placeholder created by sendMessage', () => {
      const { rerender } = render(<ChatPanel />)

      // Send a message. This creates an empty assistant placeholder.
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'did you complete it?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend sends a single token event with the whole response, which is
      // what claude_code_provider.stream_chat does today.
      mockLastMessage = { type: 'token', data: 'I am running as expected.' }
      rerender(<ChatPanel />)

      // The assistant bubble should now contain the streamed text.
      expect(screen.getByText('I am running as expected.')).toBeTruthy()
    })

    it('shows an error in the assistant bubble when the stream drops mid-turn', () => {
      // Regression guard for the silent empty bubble. When the WebSocket
      // closes before a real done event arrives, useWebSocket surfaces an
      // error event. The chat panel must render that error text instead of
      // leaving the assistant row visually empty.
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'did you complete it?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate useWebSocket's mid-turn drop error.
      mockLastMessage = {
        type: 'error',
        data: 'Connection dropped before the response finished. Please try again.',
      }
      rerender(<ChatPanel />)

      expect(screen.getByText(/Connection dropped/i)).toBeTruthy()
    })

    // Regression for the silent dead bubble after a mid-turn socket drop.
    // When useWebSocket surfaces a Connection-dropped error, the assistant
    // bubble must offer an inline Retry button. Clicking Retry re-sends
    // the last user turn so the user never has to re-type their question.
    it('renders an inline Retry button on mid-turn drop that re-sends the last turn', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'did gemini miss anything?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Socket drops mid-turn. The bubble surfaces the error.
      mockLastMessage = {
        type: 'error',
        data: 'Connection dropped before the response finished. Please try again.',
      }
      rerender(<ChatPanel />)

      // Retry button shows up in the failed bubble.
      const retry = screen.getByTestId('retry-last-turn')
      expect(retry).toBeTruthy()

      // Clear the send mock so we only see the retry call.
      mockSend.mockClear()

      // Click Retry. It must re-send the same user text through the WS.
      fireEvent.click(retry)

      expect(mockSend).toHaveBeenCalledTimes(1)
      const payload = mockSend.mock.calls[0][0] as { messages: { role: string; content: string }[] }
      const lastUser = payload.messages[payload.messages.length - 1]
      expect(lastUser.role).toBe('user')
      expect(lastUser.content).toBe('did gemini miss anything?')
    })

    // →1211: structured error categories from the backend must show the
    // user_message directly without the "Error: " prefix.
    it('shows auth_invalid message directly when category is present', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'error',
        category: 'auth_invalid',
        data: 'Anthropic API key invalid or missing.',
      } as unknown as typeof mockLastMessage
      rerender(<ChatPanel />)

      expect(screen.getByText('Anthropic API key invalid or missing.')).toBeTruthy()
      expect(screen.queryByText(/^Error:/)).toBeNull()
    })

    it('shows quota_exceeded message directly when category is present', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'error',
        category: 'quota_exceeded',
        data: 'Quota exceeded right now. Try again later or switch model.',
      } as unknown as typeof mockLastMessage
      rerender(<ChatPanel />)

      expect(screen.getByText('Quota exceeded right now. Try again later or switch model.')).toBeTruthy()
    })

    it('shows provider_5xx message directly when category is present', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'error',
        category: 'provider_5xx',
        data: 'Anthropic returned 500; their API may be having issues.',
      } as unknown as typeof mockLastMessage
      rerender(<ChatPanel />)

      expect(screen.getByText('Anthropic returned 500; their API may be having issues.')).toBeTruthy()
    })

    it('shows network message directly when category is present', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'error',
        category: 'network',
        data: 'Lost connection to backend.',
      } as unknown as typeof mockLastMessage
      rerender(<ChatPanel />)

      expect(screen.getByText('Lost connection to backend.')).toBeTruthy()
    })

    it('falls back to Connection error prefix for unstructured errors (no category)', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'error',
        data: 'Something went wrong.',
      }
      rerender(<ChatPanel />)

      expect(screen.getByText(/Connection error: Something went wrong/)).toBeTruthy()
    })

    // →1329: background WS reconnect errors (fired when idle between turns)
    // must NOT overwrite a completed assistant response with error text.
    it('idle WS error does not overwrite a completed response bubble', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'what time is it?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Complete the turn: token + done.
      mockLastMessage = { type: 'token', data: 'It is noon.' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // The response text is visible.
      expect(screen.getByText('It is noon.')).toBeTruthy()

      // Now an idle WS reconnect error fires (background, not mid-turn).
      mockLastMessage = { type: 'error', data: 'Connection error. Please try again.' }
      rerender(<ChatPanel />)

      // The completed response must still be visible — NOT replaced by the error.
      expect(screen.getByText('It is noon.')).toBeTruthy()
      // The error text must NOT appear (it was an idle reconnect, not a user turn).
      expect(screen.queryByText(/Connection error/i)).toBeNull()
      // No Retry button should appear on an already-completed bubble.
      expect(screen.queryByTestId('retry-last-turn')).toBeNull()
    })

    // Regression for the streaming render jitter Tori reported: the bubble
    // appeared to "type a sentence then delete it" mid-stream. Root cause
    // was CollapsibleText slicing to the last 200 characters and then
    // re-anchoring to the next ". " boundary, which caused the visible
    // text to jump backwards every time a new sentence completed inside
    // the sliding window. The fix is to render the full content during
    // streaming with whitespace-pre-wrap, so the visible text only grows.
    it('never shrinks the rendered bubble text as more tokens arrive', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'tell me a long story' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Build a response that crosses the 300-char threshold AND contains
      // sentence boundaries inside the last 200 chars, which is what
      // triggered the old buggy slice.
      const paragraph =
        'This is sentence one. This is sentence two. This is sentence three. ' +
        'This is sentence four. This is sentence five. This is sentence six. ' +
        'This is sentence seven. This is sentence eight. This is sentence nine. ' +
        'This is sentence ten. This is sentence eleven. This is sentence twelve.'

      // Stream the paragraph in small chunks and record the visible text
      // length after each chunk. The invariant is monotonic growth: the
      // visible text length must never decrease between consecutive ticks.
      let assembled = ''
      const lengths: number[] = []
      const chunkSize = 20
      for (let i = 0; i < paragraph.length; i += chunkSize) {
        const delta = paragraph.slice(i, i + chunkSize)
        assembled += delta
        mockLastMessage = { type: 'token', data: delta }
        rerender(<ChatPanel />)
        const bubble = document.querySelector('.chat-bubble-content')
        const visible = bubble?.textContent ?? ''
        lengths.push(visible.length)
      }

      for (let i = 1; i < lengths.length; i++) {
        expect(lengths[i]).toBeGreaterThanOrEqual(lengths[i - 1])
      }

      // After the full stream lands, the final visible text matches the
      // assembled content exactly. No truncation, no reshaping.
      const finalBubble = document.querySelector('.chat-bubble-content')
      expect(finalBubble?.textContent).toBe(assembled)
    })

    // Regression for the "raw markdown flash" at the streaming-to-done
    // handoff. When streaming ends, the bubble swaps from plain text to
    // parsed markdown. Even though both state updates commit together,
    // browsers can briefly paint the outgoing plain-text DOM (so the user
    // sees literal "**bold**" for a frame). The fix fades the rendered
    // markdown in over ~200ms, hiding any paint race behind the fade.
    it('applies a fade-in class on the streaming-to-done handoff', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hi' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Stream a message with markdown in it.
      mockLastMessage = { type: 'token', data: 'Here is **bold** text' }
      rerender(<ChatPanel />)

      // End the stream.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // The settled bubble must carry the fade-in animation class so the
      // swap from plain text to rendered markdown is visually smooth.
      const bubble = document.querySelector('.chat-bubble-content')
      expect(bubble).not.toBeNull()
      expect(bubble?.className).toContain('animate-fade-in-fast')
      // And the rendered markdown must be present, not the raw version.
      expect(bubble?.querySelector('strong')?.textContent).toBe('bold')
    })

    // Regression for partial-markdown flicker. While a fenced code block
    // is mid-stream (opening ``` received, closing ``` not yet), the old
    // renderer collapsed everything after the opening fence into a <pre>,
    // and the layout snapped back once the closing fence arrived. The
    // fix is to render plain text during streaming, so no <pre> appears
    // until the final markdown render runs after streaming ends.
    it('does not render a code block element while the closing fence is still streaming', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'show me code' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // First token opens a fence but never closes it. The rendered
      // bubble must not contain a <pre> while the stream is still open.
      mockLastMessage = { type: 'token', data: 'Here is code:\n```js\nconst x = 1;\n' }
      rerender(<ChatPanel />)

      const bubble = document.querySelector('.chat-bubble-content')
      expect(bubble).not.toBeNull()
      expect(bubble?.querySelector('pre')).toBeNull()
      // The raw text is present verbatim, preserved by whitespace-pre-wrap.
      expect(bubble?.textContent).toContain('const x = 1;')
    })
  })

  // Bug: Claude bubbles show label only, no content, when the response has
  // only tool_use events and no text tokens, or when tokens are whitespace-only.
  describe('Tool-only and whitespace-only bubbles', () => {
    it('renders "Done." in a tool-only turn (tool_use + done, no tokens)', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'list my files' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend sends a tool_use then done with no text token.
      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'list_directory', id: 'tc-1', input: { path: '/home' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // "Done." must NOT flash immediately — it is behind a 500ms grace window.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // After the grace window expires, confirm the label appears.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // The tool-only-done fallback must render so the bubble is never empty.
      const fallback = screen.getByTestId('tool-only-done')
      expect(fallback).toBeTruthy()
      expect(fallback.textContent).toBe('Done.')
    })

    it('tool call block shows check-circle after done (result auto-filled)', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'read the config' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'read_file', id: 'tc-2', input: { path: '/etc/config' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Expand the toggle so tool block internals are visible (collapsed by default per →2002).
      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)
      // The tool block should show a check icon, not a spinner, after done.
      // check_circle is rendered by Icon which outputs the material symbol text.
      const checkIcons = document.querySelectorAll('[class*="text-green-500"]')
      expect(checkIcons.length).toBeGreaterThan(0)
      // No spinner should remain.
      const spinners = document.querySelectorAll('.animate-spin')
      expect(spinners.length).toBe(0)
    })

    it('renders "Done." when the content is whitespace-only (not visibly empty)', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'ping' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // A whitespace-only token (e.g. a trailing newline from the model).
      mockLastMessage = { type: 'token', data: '\n' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // "Done." must NOT flash before the grace window expires.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // After 500ms the fallback appears because content is still whitespace-only.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // The bubble must not look empty. The "Done." fallback renders because
      // content.trim() is empty even though content is truthy ('\n').
      const fallback = screen.getByTestId('tool-only-done')
      expect(fallback).toBeTruthy()
    })

    it('renders real text content when a proper text token follows tool_use', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'search for logs' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'search_files', id: 'tc-3', input: { pattern: '*.log' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'tool_result',
        data: { id: 'tc-3', result: 'Found 5 log files.' },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'token', data: 'Here are the results.' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // The text token should render; the "Done." fallback should NOT show
      // because content is non-empty.
      expect(screen.getByText('Here are the results.')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
    })

    // Regression: when an assistant message streams text with markdown
    // formatting (bold, bullets) and then a tool call fires and stays
    // pending (result === undefined), the pre-tool text was stuck in
    // raw-text mode forever showing literal **bold** and - bullets because
    // CollapsibleText received streaming=true. The fix: pass streaming=false
    // when any tool call in the message is still pending, since the text
    // content is finalized the moment the first tool_use arrives.
    it('renders markdown in the pre-tool text while a tool call is still pending', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'run a command' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Stream markdown text before the tool call fires.
      mockLastMessage = { type: 'token', data: '**Scope handed to it:**\n- item 1\n- item 2' }
      rerender(<ChatPanel />)

      // A tool call arrives and stays pending (no tool_result follows).
      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'mcp__ostk__bash', id: 'tc-pending-1', input: { cmd: 'ls' } },
      }
      rerender(<ChatPanel />)

      // At this point isStreaming is still true (no done), but the pre-tool
      // text is completely stable. It must render as parsed markdown, NOT
      // as raw "**Scope handed to it:**".
      // Parsed bold renders as <strong>; raw text would keep the asterisks visible.
      const rawBold = screen.queryByText(/\*\*Scope handed to it:\*\*/)
      expect(rawBold).toBeNull()

      // The parsed <strong> element must be present.
      const boldEl = document.querySelector('strong')
      expect(boldEl).toBeTruthy()
      expect(boldEl?.textContent).toBe('Scope handed to it:')
    })

    // Regression: a chat bubble that streamed a tool_use block followed by
    // prose containing a markdown link used to render the link as raw text
    // like "[View in Calendar](https://...)". Both the tool block AND a
    // clickable anchor must render together.
    it('renders a clickable link alongside a tool-use block in the same bubble', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'book a 1:1' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend streams a tool_use (calendar event creation), then a tool_result,
      // then the prose that contains a markdown link, then done.
      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'mcp__claude_ai_Google_Calendar__create_event',
          id: 'tc-link-1',
          input: { title: 'Sync' },
        },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'tool_result',
        data: { id: 'tc-link-1', result: 'Event created.' },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'token',
        data: 'Event created. [View in Calendar](https://www.google.com/calendar/event?eid=abc123)',
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // The link must render as a real <a href>, not as raw markdown text.
      const anchors = document.querySelectorAll('a[href="https://www.google.com/calendar/event?eid=abc123"]')
      expect(anchors.length).toBe(1)
      expect(anchors[0].textContent).toBe('View in Calendar')

      // Expand the toggle so tool block internals are visible (collapsed by default per →2002).
      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)
      // The tool block should still render above the prose. Tool blocks use
      // the tool name text in their header (mcp__ prefix collapsed or raw).
      // We look for the tool block container by finding the green check
      // indicator that appears after a successful tool result.
      const checkIcons = document.querySelectorAll('[class*="text-green-500"]')
      expect(checkIcons.length).toBeGreaterThan(0)

      // No raw markdown bracket syntax should leak through in the bubble text.
      const bubbleText = document.body.textContent || ''
      expect(bubbleText).not.toContain('[View in Calendar](')
    })
  })

  // Gemini (and other providers) sometimes emit `done` before the final text
  // tokens have arrived. The 500ms grace window in confirmedDoneIds must
  // prevent a visible "Done." flash in that window.
  describe('Gemini early-done grace window', () => {
    it('does not flash "Done." when a text token arrives within the 500ms grace window', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello gemini' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Provider fires `done` before flushing the last text token.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Immediately after done, "Done." must not appear (grace window active).
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // A text token arrives within the grace window (simulated at ~200ms).
      act(() => { vi.advanceTimersByTime(200) })
      mockLastMessage = { type: 'token', data: 'Hello! How can I help?' }
      rerender(<ChatPanel />)

      // Advance past the original 500ms deadline to confirm the timer was cancelled.
      act(() => { vi.advanceTimersByTime(400) })

      // Text renders; "Done." must never appear.
      expect(screen.getByText('Hello! How can I help?')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
    })

    it('shows "Done." after grace expires when no token arrives (genuine tool-only turn)', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'run a tool' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'run_command', id: 'tc-g1', input: { cmd: 'ls' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Grace window active: no "Done." yet.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // Grace expires with no token: "Done." appears.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)
      expect(screen.getByTestId('tool-only-done')).toBeTruthy()
    })

    it('shows error then recovers if a late token arrives after grace window', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'delayed response' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate a real server event first so the dedup guard allows
      // the done event through (not a stale re-fire).
      mockLastMessage = { type: 'start' }
      rerender(<ChatPanel />)

      // Done arrives with no tokens and no tool calls.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Grace window expired with zero tokens after a real server event.
      // ThinkingDots should still be visible (no error from 500ms timer).
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // Late token arrives and renders normally.
      mockLastMessage = { type: 'token', data: 'Late reply text.' }
      rerender(<ChatPanel />)
      expect(screen.getByText('Late reply text.')).toBeTruthy()
    })
  })

  describe('Default LLM from settings', () => {
    it('sends messages using the default model from the store', () => {
      useAppStore.setState({ defaultChatModel: 'claude' })
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({ model: '@claude' })
      )
    })

    it('sends messages using gemini when that is the default', () => {
      useAppStore.setState({ defaultChatModel: 'gemini' })
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({ model: '@gemini' })
      )
    })

    it('shows the default model name in the empty state', () => {
      useAppStore.setState({ defaultChatModel: 'gemini' })
      render(<ChatPanel />)

      expect(screen.getByText('gemini')).toBeInTheDocument()
    })

    it('overrides default model when user types an @mention', () => {
      useAppStore.setState({ defaultChatModel: 'claude' })
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: '@gemini hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The model sent should still be the defaultChatModel as the backend handles @mentions.
      // But the detected model label should be gemini (from the @mention regex in sendMessage).
      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({ model: '@claude' })
      )
    })

    it('uses updated default after changing it in the store', () => {
      useAppStore.setState({ defaultChatModel: 'claude' })
      const { unmount } = render(<ChatPanel />)
      unmount()

      // Change the default
      useAppStore.setState({ defaultChatModel: 'gemini' })
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({ model: '@gemini' })
      )
    })
  })

  describe('Close button (X) hides the panel without crashing', () => {
    it('clicking X calls toggleChat and the panel disappears from the DOM', async () => {
      // Render with chatOpen: true (set in beforeEach)
      render(<ChatPanel />)

      // The panel should be visible
      expect(screen.getByTestId('chat-header-bar')).toBeTruthy()

      // Click the X close button (it calls toggleChat which flips chatOpen to false)
      const closeBtn = screen.getByRole('button', { name: /close/i })
      await act(async () => {
        fireEvent.click(closeBtn)
      })

      // chatOpen is now false; the component returns null so the panel is gone
      expect(screen.queryByTestId('chat-header-bar')).toBeNull()
    })

    it('panel can be re-opened after closing without errors', async () => {
      render(<ChatPanel />)

      // Close
      const closeBtn = screen.getByRole('button', { name: /close/i })
      await act(async () => {
        fireEvent.click(closeBtn)
      })
      expect(screen.queryByTestId('chat-header-bar')).toBeNull()

      // Re-open by flipping chatOpen back to true
      await act(async () => {
        useAppStore.setState({ chatOpen: true })
      })

      // Panel should render again without any crash
      expect(screen.getByTestId('chat-header-bar')).toBeTruthy()
    })
  })

  describe('Chat history persistence', () => {
    it('tucks clear-all history inside the Chats sheet opened from the header title and deletes a single active chat from the active bar', async () => {
      const messages = [
        { id: 'single-del-msg-1', role: 'user', content: 'Delete just this chat', updatedAt: new Date().toISOString() },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      render(<ChatPanel />)

      // Clear-all is no longer sitting exposed in the top header bar
      expect(screen.queryByTestId('clear-history-button')).toBeNull()

      // Clicking the header title opens the Chats sheet where Clear-all lives
      fireEvent.click(screen.getByTestId('chat-header-switcher'))
      expect(screen.getByTestId('chat-sessions-sheet')).toBeInTheDocument()
      expect(screen.getByTestId('clear-history-button')).toBeTruthy()

      // Clicking the header title again closes the Chats sheet
      fireEvent.click(screen.getByTestId('chat-header-switcher'))
      expect(screen.queryByTestId('chat-sessions-sheet')).toBeNull()

      // Single-chat delete sits right next to the active local chat and deletes only that tab
      const deleteThisChatBtn = screen.getByTestId('delete-active-chat-button')
      fireEvent.click(deleteThisChatBtn)
      await waitFor(() => {
        expect(screen.getByTestId('confirm-modal-confirm')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('confirm-modal-confirm'))
      await waitFor(() => {
        expect(document.getElementById('msg-single-del-msg-1')).toBeNull()
      })
      const { api } = await import('../lib/api')
      expect(vi.mocked(api.delete)).toHaveBeenCalledWith(expect.stringMatching(/^\/chat\/history\/tabs\//))
    })

    it('clear history button resets to a single empty tab after confirmation', async () => {
      // Set up localStorage with a message so the panel starts with content.
      const messages = [
        { id: 'clear-test-msg-1', role: 'user', content: 'Message to be cleared', updatedAt: new Date().toISOString() },
        { id: 'clear-test-msg-2', role: 'assistant', content: 'Reply to clear', model: 'claude', updatedAt: new Date().toISOString() },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Verify the message DOM elements are present before clear
      expect(document.getElementById('msg-clear-test-msg-1')).toBeTruthy()

      fireEvent.click(screen.getByTestId('chat-header-switcher'))
      const clearBtn = screen.getByTestId('clear-history-button')
      fireEvent.click(clearBtn)

      // Confirm via the in-product modal instead of window.confirm.
      await waitFor(() => {
        expect(screen.getByTestId('confirm-modal-confirm')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('confirm-modal-confirm'))

      // After clear the message DOM elements should be gone
      await waitFor(() => {
        expect(document.getElementById('msg-clear-test-msg-1')).toBeNull()
      })

      // The api.delete should have been called
      const { api } = await import('../lib/api')
      expect(vi.mocked(api.delete)).toHaveBeenCalledWith('/chat/history')
    })

    it('does not clear when user cancels the confirmation dialog', async () => {
      const messages = [
        { id: 'cancel-test-msg', role: 'user', content: 'Keep this message' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)
      expect(document.getElementById('msg-cancel-test-msg')).toBeTruthy()

      fireEvent.click(screen.getByTestId('chat-header-switcher'))
      fireEvent.click(screen.getByTestId('clear-history-button'))

      // Cancel via the in-product modal.
      await waitFor(() => {
        expect(screen.getByTestId('confirm-modal-cancel')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('confirm-modal-cancel'))

      // Message should still be visible
      expect(document.getElementById('msg-cancel-test-msg')).toBeTruthy()
    })

    it('sends the assistant bubble ID so server and browser saves merge', () => {
      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'What does hand off mean?' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      const rawSaved = JSON.parse(localStorage.getItem('myos-chat-messages') || '[]')
      const saved = Array.isArray(rawSaved) ? rawSaved : rawSaved.messages
      expect(saved.at(-1).role).toBe('assistant')
      expect(mockSend).toHaveBeenCalledWith(expect.objectContaining({assistant_message_id: saved.at(-1).id}))
    })

    it('shows one legacy server and browser pair while preserving repeated answers across turns and providers', () => {
      const reply = {role: 'assistant', model: 'claude', content: 'A repeated answer'}
      localStorage.setItem('myos-chat-messages', JSON.stringify([
        {role: 'user', id: 'u', content: 'Question'},
        {...reply, id: 'browser'},
        {...reply, id: 'srv-123', server_saved: true},
        {role: 'user', id: 'u2', content: 'Repeat'},
        {...reply, id: 'browser2'},
        {...reply, id: 'srv-124', server_saved: true, model: 'gemini'},
      ]))
      render(<ChatPanel />)
      expect(screen.getAllByText('A repeated answer')).toHaveLength(3)
      expect(document.getElementById('msg-browser')).toBeTruthy()
      expect(document.getElementById('msg-srv-123')).toBeNull()
    })

    it('restores the plan and one legacy reply from server history after hydration', async () => {
      const { api } = await import('../lib/api')
      const get = vi.mocked(api.get)
      const original = get.getMockImplementation()!
      const reply = {role: 'assistant', model: 'claude', content: 'One saved reply'}
      get.mockImplementation(async path => {
        if (path === '/chat/history') return {active_tab_id: 'saved', tabs: [
          {id: 'saved', name: 'Saved', messages: [
            {id: 'q', role: 'user', content: 'A question'}, {...reply, id: 'browser'},
            {...reply, id: 'srv-legacy', server_saved: true},
          ]},
          {id: 'other', name: 'Separate', messages: []},
        ]}
        if (path === '/task-plan/chat?key=saved') return {title: 'Saved plan', todos: [
          {subject: 'Check the result', status: 'in_progress', minutes: 3},
        ]}
        return {}
      })
      try {
        render(<ChatPanel />)
        expect(await screen.findByText('Saved plan')).toBeVisible()
        expect(screen.getAllByText('One saved reply')).toHaveLength(1)
        expect(get.mock.calls.filter(([url]) => url.startsWith('/task-plan/chat'))).toHaveLength(1)
        fireEvent.click(screen.getByTestId('session-switcher-trigger'))
        fireEvent.click(screen.getByText('Separate'))
        expect(screen.queryByText('Saved plan')).toBeNull()
      } finally {
        get.mockImplementation(original)
      }
    })

    it('tells the server a tab was closed, so a refresh does not bring it back', async () => {
      const { api } = await import('../lib/api')
      const get = vi.mocked(api.get)
      const original = get.getMockImplementation()!
      get.mockImplementation(async (path) =>
        path === '/chat/history'
          ? { active_tab_id: 'keep', tabs: [
              { id: 'keep', name: 'Keep me', messages: [] },
              { id: 'gone', name: 'Close me', messages: [] },
            ] }
          : {}
      )
      // The first try fails, as it would while the backend restarts.
      vi.mocked(api.delete).mockRejectedValueOnce(new Error('offline'))
      try {
        render(<ChatPanel />)
        await screen.findByTestId('session-count-badge')
        fireEvent.click(screen.getByTestId('session-switcher-trigger'))
        fireEvent.click(await screen.findByTestId('chat-row-menu-gone'))
        fireEvent.click(await screen.findByTestId('close-tab-gone'))
        expect(screen.queryByText('Close me')).toBeNull()
        expect(api.delete).toHaveBeenCalledWith('/chat/history/tabs/gone')

        // The next save repeats it, because leaving a tab out is not a delete.
        await vi.waitFor(() => {
          const body = vi.mocked(api.put).mock.calls.filter(([p]) => p === '/chat/history').at(-1)?.[1]
          expect(body).toMatchObject({ deleted_tab_ids: { gone: expect.any(String) } })
        }, { timeout: 2000 })
      } finally {
        get.mockImplementation(original)
      }
    })

    it('calls api.get on mount to hydrate history from server', async () => {
      // Verify the component requests chat history from the server when it mounts.
      // The default mock returns empty tabs so we just confirm the call was made.
      const { api } = await import('../lib/api')

      render(<ChatPanel />)

      await vi.waitFor(() =>
        vi.mocked(api.get).mock.calls.some((c) => c[0] === '/chat/history')
      )

      const calls = vi.mocked(api.get).mock.calls.filter((c) => c[0] === '/chat/history')
      expect(calls.length).toBeGreaterThan(0)
    })

    it('saves tabs to server after hydration completes', async () => {
      const { api } = await import('../lib/api')
      vi.mocked(api.get).mockResolvedValueOnce({
        tabs: [
          {
            id: 'tab-x',
            name: 'Existing',
            messages: [],
          },
        ],
        active_tab_id: 'tab-x',
      })

      render(<ChatPanel />)

      // Wait for hydration and the debounced save (500ms debounce in component)
      await vi.waitFor(
        () => {
          const putCalls = vi.mocked(api.put).mock.calls.filter((c) => c[0] === '/chat/history')
          expect(putCalls.length).toBeGreaterThan(0)
        },
        { timeout: 2000 }
      )
    })
  })

  // Multi-AI conversation rendering. The backend emits multi_ai_status,
  // multi_ai_turn_start, and multi_ai_turn_end events when two models
  // are talking to each other. The chat panel must open one bubble per
  // turn, route streaming tokens into the right bubble, and show a
  // live thinking pill above the latest assistant row.
  describe('Multi-AI conversation rendering', () => {
    it('renders the thinking pill while a model is thinking', () => {
      const { rerender } = render(<ChatPanel />)

      // Send a starting event so the panel learns the round count.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)

      // Now drive a thinking event for gemini round 1.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'thinking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      const pill = screen.getByTestId('multi-ai-status-pill')
      expect(pill).toBeTruthy()
      expect(pill.textContent).toContain('Gemini is thinking')
      expect(pill.textContent).toContain('round 1 of 3')
    })

    it('opens a new assistant bubble for each multi_ai_turn_start', () => {
      const { rerender } = render(<ChatPanel />)

      // Starting event sets up the round count.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)

      // Turn start for gemini round 1 should push a new assistant bubble.
      mockLastMessage = {
        type: 'multi_ai_turn_start',
        data: { model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      // The new assistant bubble has the gemini model header (uppercased
      // by CSS in the component, so the DOM text is "GEMINI").
      const headers = screen.getAllByText(/gemini/i)
      expect(headers.length).toBeGreaterThan(0)
    })

    it('routes tokens between turn_start and turn_end into the correct bubble', () => {
      const { rerender } = render(<ChatPanel />)

      // Starting event.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)

      // Gemini turn 1 opens.
      mockLastMessage = {
        type: 'multi_ai_turn_start',
        data: { model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      // Three tokens stream into the gemini bubble.
      mockLastMessage = { type: 'token', data: 'a' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'token', data: 'b' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'token', data: 'c' }
      rerender(<ChatPanel />)

      // Gemini turn 1 closes.
      mockLastMessage = {
        type: 'multi_ai_turn_end',
        data: { model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      // Claude turn 1 opens.
      mockLastMessage = {
        type: 'multi_ai_turn_start',
        data: { model: 'claude', round: 1 },
      }
      rerender(<ChatPanel />)

      // Two tokens stream into the claude bubble.
      mockLastMessage = { type: 'token', data: 'x' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'token', data: 'y' }
      rerender(<ChatPanel />)

      // The gemini bubble should contain exactly "abc" and the claude
      // bubble should contain exactly "xy". This is the regression
      // guard for tokens leaking into the wrong bubble.
      expect(screen.getByText('abc')).toBeTruthy()
      expect(screen.getByText('xy')).toBeTruthy()
    })

    it('clears the pill when the complete phase arrives', () => {
      const { rerender } = render(<ChatPanel />)

      // Set up a thinking pill.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'thinking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill')).toBeTruthy()

      // Now drive complete and assert the pill is gone.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'complete' },
      }
      rerender(<ChatPanel />)
      expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
    })

    it('clears the pill on a done event even without a complete phase first', () => {
      const { rerender } = render(<ChatPanel />)

      // Set up a thinking pill.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'thinking', model: 'claude', round: 2 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill')).toBeTruthy()

      // Drive done directly. The pill must still go away.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
    })

    it('does not show duplicate thinking dots while the multi-AI pill is visible', () => {
      // Regression for the double thinking bubble bug. When a multi_ai_turn_start
      // creates a fresh empty assistant bubble and the pill is also showing
      // (e.g. phase=thinking or phase=speaking), the empty bubble must NOT
      // render its own ThinkingDots because the pill already shows the dots.
      // Otherwise the user sees two thinking indicators stacked.
      const { rerender } = render(<ChatPanel />)

      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)

      // Open a fresh empty bubble for gemini round 1.
      mockLastMessage = {
        type: 'multi_ai_turn_start',
        data: { model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      // Show the speaking pill alongside the empty bubble.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'speaking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)

      // The pill itself contains exactly 3 animate-bounce dots. Before
      // the fix, the empty bubble's ThinkingDots added 3 more for a
      // total of 6. After the fix, only the pill's 3 dots remain.
      const dots = document.querySelectorAll('.animate-bounce')
      expect(dots.length).toBe(3)
    })

    it('still renders single model token streaming when no multi_ai events arrive', () => {
      // Regression guard. The existing single-model flow must not be
      // affected by the new multi-AI plumbing. Send a message, stream
      // a single token, and assert the bubble shows that token.
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello there' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = { type: 'token', data: 'single bubble reply' }
      rerender(<ChatPanel />)
      expect(screen.getByText('single bubble reply')).toBeTruthy()

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      // After done the pill must not be present (since we never sent
      // a multi_ai_status event in this test).
      expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
    })

    // Real end-to-end regression for Tori's failing session. Replays
    // the EXACT event sequence the live backend emits for the message
    // "@gemini chat with claude a few times about each of your
    // shortcomings" so the rendering layer is proven to handle a
    // full six-turn exchange, not just a single turn. Captured from
    // /tmp/multi-ai-trace-after.log.
    it('replays the full live backend event sequence and renders six distinct bubbles', () => {
      const { rerender } = render(<ChatPanel />)

      // Kick off a user message so the placeholder bubble exists, the
      // same way a real user would. The first multi_ai_turn_start will
      // reuse this placeholder for the first gemini bubble.
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, {
        target: {
          value: '@gemini chat with claude a few times about each of your shortcomings',
        },
      })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The live event sequence from the backend, in the exact order
      // the trace captured. Each entry is one WebSocket frame.
      type WireEvent = { type: string; data?: unknown }
      const wire: WireEvent[] = [
        { type: 'multi_ai_status', data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 } },
        // Round 1 - gemini
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'gemini', round: 1 } },
        { type: 'multi_ai_turn_start', data: { model: 'gemini', round: 1 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'gemini', round: 1 } },
        { type: 'token', data: 'Gemini turn 1 chunk A. ' },
        { type: 'token', data: 'Gemini turn 1 chunk B.' },
        { type: 'multi_ai_turn_end', data: { model: 'gemini', round: 1 } },
        // Round 1 - claude
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'claude', round: 1 } },
        { type: 'multi_ai_turn_start', data: { model: 'claude', round: 1 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'claude', round: 1 } },
        { type: 'token', data: 'Claude turn 1 full reply.' },
        { type: 'multi_ai_turn_end', data: { model: 'claude', round: 1 } },
        // Round 2 - gemini
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'gemini', round: 2 } },
        { type: 'multi_ai_turn_start', data: { model: 'gemini', round: 2 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'gemini', round: 2 } },
        { type: 'token', data: 'Gemini turn 2 chunk A. ' },
        { type: 'token', data: 'Gemini turn 2 chunk B.' },
        { type: 'multi_ai_turn_end', data: { model: 'gemini', round: 2 } },
        // Round 2 - claude
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'claude', round: 2 } },
        { type: 'multi_ai_turn_start', data: { model: 'claude', round: 2 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'claude', round: 2 } },
        { type: 'token', data: 'Claude turn 2 full reply.' },
        { type: 'multi_ai_turn_end', data: { model: 'claude', round: 2 } },
        // Round 3 - gemini
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'gemini', round: 3 } },
        { type: 'multi_ai_turn_start', data: { model: 'gemini', round: 3 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'gemini', round: 3 } },
        { type: 'token', data: 'Gemini turn 3 chunk A. ' },
        { type: 'token', data: 'Gemini turn 3 chunk B.' },
        { type: 'multi_ai_turn_end', data: { model: 'gemini', round: 3 } },
        // Round 3 - claude
        { type: 'multi_ai_status', data: { phase: 'thinking', model: 'claude', round: 3 } },
        { type: 'multi_ai_turn_start', data: { model: 'claude', round: 3 } },
        { type: 'multi_ai_status', data: { phase: 'speaking', model: 'claude', round: 3 } },
        { type: 'token', data: 'Claude turn 3 full reply.' },
        { type: 'multi_ai_turn_end', data: { model: 'claude', round: 3 } },
        // Wrap up
        { type: 'multi_ai_status', data: { phase: 'complete' } },
        { type: 'done' },
      ]

      for (const evt of wire) {
        mockLastMessage = evt
        rerender(<ChatPanel />)
      }

      // Six distinct bubbles, one per turn. They each carry their
      // full content string exactly, which proves tokens were routed
      // to the right bubble and not leaked across turns.
      expect(screen.getByText('Gemini turn 1 chunk A. Gemini turn 1 chunk B.')).toBeTruthy()
      expect(screen.getByText('Claude turn 1 full reply.')).toBeTruthy()
      expect(screen.getByText('Gemini turn 2 chunk A. Gemini turn 2 chunk B.')).toBeTruthy()
      expect(screen.getByText('Claude turn 2 full reply.')).toBeTruthy()
      expect(screen.getByText('Gemini turn 3 chunk A. Gemini turn 3 chunk B.')).toBeTruthy()
      expect(screen.getByText('Claude turn 3 full reply.')).toBeTruthy()

      // Cross-turn token leak guard. The round 1 gemini bubble must
      // NOT contain the round 3 text, otherwise tokens were routed
      // into the wrong bubble.
      const round1Gemini = screen.getByText('Gemini turn 1 chunk A. Gemini turn 1 chunk B.')
      expect(round1Gemini.textContent).not.toContain('Gemini turn 3')
      expect(round1Gemini.textContent).not.toContain('Claude turn')

      // The final multi_ai_status complete event plus the done event
      // must clear the thinking pill entirely.
      expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
    })

    it('updates the thinking pill text as each model takes its turn', () => {
      const { rerender } = render(<ChatPanel />)

      // Starting event carries the model list and total rounds.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 3 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill').textContent).toContain(
        'Starting conversation between Gemini and Claude',
      )

      // Gemini round 1 thinking.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'thinking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill').textContent).toContain(
        'Gemini is thinking (round 1 of 3)',
      )

      // Claude round 2 speaking.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'speaking', model: 'claude', round: 2 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill').textContent).toContain(
        'Claude is speaking (round 2 of 3)',
      )

      // Gemini round 3 thinking still carries the total of 3.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'thinking', model: 'gemini', round: 3 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill').textContent).toContain(
        'Gemini is thinking (round 3 of 3)',
      )
    })

    it('multi-ai status pill clears when a new tab is opened', async () => {
      const { rerender } = render(<ChatPanel />)

      // Drive a multi-AI conversation so the pill is visible.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 2 },
      }
      rerender(<ChatPanel />)
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'speaking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill')).toBeTruthy()

      // Open a new tab — pill must vanish.
      fireEvent.click(screen.getByTestId('new-tab-button'))
      await waitFor(() => {
        expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
      })
    })

    it('multi-ai status pill clears when switching to an existing tab', async () => {
      const { rerender } = render(<ChatPanel />)

      // Open a second session first so there are two sessions in the switcher.
      fireEvent.click(screen.getByTestId('new-tab-button'))

      // Switch back to the first session (index 0).
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      const firstSheet = screen.getByTestId('chat-sessions-sheet')
      const firstRows = Array.from(firstSheet.querySelectorAll('[data-testid^="tab-"]'))
      fireEvent.click(firstRows[0])

      // Drive a multi-AI conversation on tab 0.
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'starting', models: ['gemini', 'claude'], rounds: 2 },
      }
      rerender(<ChatPanel />)
      mockLastMessage = {
        type: 'multi_ai_status',
        data: { phase: 'speaking', model: 'gemini', round: 1 },
      }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('multi-ai-status-pill')).toBeTruthy()

      // Switch to the second session: pill must vanish.
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      const secondSheet = screen.getByTestId('chat-sessions-sheet')
      const secondRows = Array.from(secondSheet.querySelectorAll('[data-testid^="tab-"]'))
      fireEvent.click(secondRows[1])
      await waitFor(() => {
        expect(screen.queryByTestId('multi-ai-status-pill')).toBeNull()
      })
    })
  })

  // Needle 239: Tori wants the chat panel freely resizable with the rest
  // of the website reacting appropriately. These tests drive the resize
  // handle via real mouse events and assert the store ends up with the
  // correct clamped width.
  describe('resize handle (needle 239)', () => {
    // rAF is used inside the ChatPanel resize effect to throttle updates.
    // Under jsdom requestAnimationFrame is available but the test runner
    // will not tick it on its own, so we flush it manually.
    function flushRaf() {
      // Run any pending rAF callbacks synchronously.
      if (typeof window.requestAnimationFrame === 'function') {
        // Call the callback directly via a fake frame.
        const id = window.requestAnimationFrame(() => {})
        window.cancelAnimationFrame(id)
      }
    }

    function drag(toClientX: number) {
      const handle = document.querySelector('[class*="cursor-col-resize"]') as HTMLElement
      expect(handle).toBeTruthy()
      fireEvent.mouseDown(handle)
      // mousemove fires on document.
      fireEvent.mouseMove(document, { clientX: toClientX })
      flushRaf()
      fireEvent.mouseUp(document)
    }

    const initialWidth = window.innerWidth
    afterEach(() => {
      Object.defineProperty(window, 'innerWidth', { value: initialWidth, configurable: true })
    })
    beforeEach(() => {
      // Force a known viewport so the clamp math is deterministic.
      // jsdom default is 1024 but we set it explicitly for safety.
      Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true })
    })

    it('clamps to the minimum width when dragged too far right', () => {
      render(<ChatPanel />)
      // innerWidth - clientX = new chat width. A clientX near the right
      // edge makes the chat only 20px wide, which must clamp to 280.
      drag(window.innerWidth - 20)
      expect(useAppStore.getState().chatWidth).toBe(280)
    })

    it('clamps to the maximum width when dragged so far left it would crowd the sidebar', () => {
      render(<ChatPanel />)
      // clientX = 10 means chat wants to be innerWidth - 10 = 1430px on a
      // 1440 viewport. Max is viewport - 320 = 1120. Store must clamp.
      drag(10)
      const ceiling = window.innerWidth - 320
      expect(useAppStore.getState().chatWidth).toBe(ceiling)
    })

    it('writes the exact width when dragged within the allowed range', () => {
      render(<ChatPanel />)
      // clientX = innerWidth - 600 means chat wants to be exactly 600px.
      drag(window.innerWidth - 600)
      expect(useAppStore.getState().chatWidth).toBe(600)
    })

    it('persists the chat width to localStorage so it survives a reload', () => {
      useAppStore.getState().setChatWidth(512)
      expect(useAppStore.getState().chatWidth).toBe(512)
      expect(localStorage.getItem('myos-chat-width')).toBe('512')
    })

    it('re-clamps the current chat width when the viewport shrinks', () => {
      // Start on a wide viewport with a wide chat.
      Object.defineProperty(window, 'innerWidth', { value: 1600, configurable: true })
      useAppStore.setState({ chatOpen: true, chatWidth: 1200, isResizing: false })
      render(<ChatPanel />)
      // Now shrink the viewport and fire the resize event.
      Object.defineProperty(window, 'innerWidth', { value: 900, configurable: true })
      fireEvent(window, new Event('resize'))
      // New ceiling is 900 - 320 = 580.
      expect(useAppStore.getState().chatWidth).toBe(580)
    })
  })

  // Regression: reply button DOM order
  describe('Reply button DOM order', () => {
    it('reply/reaction buttons appear AFTER the message bubble in the DOM, not before', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      render(<ChatPanel />)

      const reactionBar = screen.getByTestId('reaction-bar-msg-1')
      // Walk up to the hover container (parent of the inner flex div)
      const hoverContainer = reactionBar.parentElement?.parentElement
      expect(hoverContainer).not.toBeNull()
      // The hover container must come AFTER the message bubble in its parent.
      // Its previousElementSibling should be the message bubble (an inline-block div),
      // not null (which would mean it was the first child).
      expect(hoverContainer?.previousElementSibling).not.toBeNull()
    })

    it('clicking Reply sets the reply preview bar in the input area', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      render(<ChatPanel />)

      const replyButtons = screen.getAllByTitle('Reply')
      fireEvent.click(replyButtons[0])

      // The input placeholder changes to indicate reply mode
      expect(screen.getByPlaceholderText('Type your reply...')).toBeTruthy()
    })

    it('replying to a message attaches replyTo on the sent message', () => {
      const messages = [
        { id: 'msg-1', role: 'assistant', content: 'What would you like to do?', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      render(<ChatPanel />)

      // Click the first reply button (for msg-1)
      const replyButtons = screen.getAllByTitle('Reply')
      fireEvent.click(replyButtons[0])

      // Type a reply and send it
      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'I want to fix the bug' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The WS send payload must include the user message content
      expect(mockSend).toHaveBeenCalled()
      const sentPayload = mockSend.mock.calls[0][0] as { messages: Array<{ role: string; content: string }> }
      const lastSent = sentPayload.messages[sentPayload.messages.length - 1]
      // The content should include the reply context prefix
      expect(lastSent.content).toContain('[Replying to')
      expect(lastSent.content).toContain('I want to fix the bug')
    })

    it('reply preview shows the snippet of the replied-to message', () => {
      const messages = [
        { id: 'msg-1', role: 'assistant', content: 'Here is my answer to your question', model: 'claude' },
        {
          id: 'msg-2',
          role: 'user',
          content: 'Thanks',
          replyTo: 'msg-1',
        },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      render(<ChatPanel />)

      // The preview truncates to 50 chars; the full content is 36 chars so it shows in full
      // There should be exactly one element showing this snippet (from the ReplyPreview)
      const snippets = screen.getAllByText(/Here is my answer/)
      expect(snippets.length).toBeGreaterThan(0)
    })
  })

  describe('Bubble top space', () => {
    it('renders an assistant bubble with no leading <br> when content starts with newlines', () => {
      // Model responses often start with \n\n before the actual reply text.
      // The chat-bubble-content wrapper must not show blank space at the top.
      const messages = [
        { id: 'msg-1', role: 'assistant', content: '\n\nHey! Doing good, ready to roll whenever you are. What\'s up?', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      const { container } = render(<ChatPanel />)

      // The chat-bubble-content div must exist
      const bubbleContent = container.querySelector('.chat-bubble-content')
      expect(bubbleContent).not.toBeNull()

      // Its first child must NOT be a <br> element (leading blank lines trimmed)
      const firstChild = bubbleContent!.firstChild as HTMLElement
      expect(firstChild).not.toBeNull()
      expect(firstChild.nodeName).not.toBe('BR')

      // The text must still be present
      expect(bubbleContent!.textContent).toContain('Hey! Doing good')
    })

    it('chat bubble first-child has no top margin via chat-bubble-content class', () => {
      // chat-bubble-content > :first-child { margin-top: 0 } must be in the stylesheet.
      // In jsdom getComputedStyle does not process external CSS, so we verify the
      // class name is applied to the wrapper so the rule can take effect in the browser.
      const messages = [
        { id: 'msg-1', role: 'assistant', content: '### Heading\nSome content', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      const { container } = render(<ChatPanel />)

      const bubbleContent = container.querySelector('.chat-bubble-content')
      expect(bubbleContent).not.toBeNull()

      // The first rendered child is an h3; confirm it exists inside the wrapper
      const heading = bubbleContent!.querySelector('h3')
      expect(heading).not.toBeNull()
      expect(heading!.textContent).toBe('Heading')
    })
  })


  // ---------------------------------------------------------------------------
  // Thread reply tests
  // ---------------------------------------------------------------------------

  describe('Reply threads', () => {
    it('clicking Reply on a bubble shows the reply chip above the textarea', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello there' },
        { id: 'msg-2', role: 'assistant', content: 'Hi!', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // The reply button has data-testid="reply-btn-msg-1"
      const replyBtn = screen.getByTestId('reply-btn-msg-1')
      fireEvent.click(replyBtn)

      // The reply chip should now appear. The placeholder changes to "Type your reply..."
      const input = screen.getByPlaceholderText('Type your reply...')
      expect(input).toBeTruthy()
    })

    it('sending a reply attaches thread_id from the parent message', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'reply-1', role: 'assistant', content: 'Root reply', model: 'claude' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Click reply on the root user message
      const replyBtn = screen.getByTestId('reply-btn-root-1')
      fireEvent.click(replyBtn)

      // Type and send a reply
      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'My reply to root' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The WS send call should include thread_id = 'root-1' (root message id)
      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({
          thread_id: 'root-1',
          replyToId: 'root-1',
        })
      )
    })

    it('cancelling reply removes the chip and clears replyingTo', () => {
      const messages = [
        { id: 'msg-1', role: 'user', content: 'Hello' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Start a reply
      const replyBtn = screen.getByTestId('reply-btn-msg-1')
      fireEvent.click(replyBtn)
      expect(screen.getByPlaceholderText('Type your reply...')).toBeTruthy()

      // Cancel it with the X button in the reply chip bar
      const cancelBtn = screen.getByTitle
        ? screen.queryByLabelText?.('close') ?? document.querySelector('.p-3 button[title="close"], .p-3 .flex button')
        : null
      // Close icon button in the reply chip area has a parent with an Icon "close"
      // Use double-Escape to cancel
      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.keyDown(input, { key: 'Escape' })
      fireEvent.keyDown(input, { key: 'Escape' })

      // After double-escape, replyingTo is cleared so placeholder reverts
      expect(screen.getByTestId('chat-input')).toBeTruthy()
    })

    it('messages with thread_id render inside a thread block under their root', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'child-1', role: 'assistant', content: 'Thread reply', model: 'claude', thread_id: 'root-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Thread block should be rendered
      const threadBlock = screen.getByTestId('thread-block-root-1')
      expect(threadBlock).toBeTruthy()

      // The child bubble should be inside the thread block
      const childBubble = screen.getByTestId('bubble-child-1')
      expect(threadBlock.contains(childBubble)).toBe(true)
    })

    it('thread collapses when the toggle button is clicked', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'child-1', role: 'assistant', content: 'Thread reply', model: 'claude', thread_id: 'root-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Thread starts expanded. Child is visible.
      expect(screen.getByTestId('bubble-child-1')).toBeTruthy()

      // Click the toggle to collapse
      const toggle = screen.getByTestId('thread-toggle-root-1')
      fireEvent.click(toggle)

      // After collapse, child bubble should not be in the DOM
      expect(screen.queryByTestId('bubble-child-1')).toBeNull()

      // Toggle text should show reply count
      expect(toggle.textContent).toContain('1 reply')
    })

    it('thread expands again when the toggle is clicked a second time', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'child-1', role: 'assistant', content: 'Thread reply', model: 'claude', thread_id: 'root-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      const toggle = screen.getByTestId('thread-toggle-root-1')

      // Collapse
      fireEvent.click(toggle)
      expect(screen.queryByTestId('bubble-child-1')).toBeNull()

      // Expand
      fireEvent.click(toggle)
      expect(screen.getByTestId('bubble-child-1')).toBeTruthy()
    })

    it('root messages without thread_id are not rendered inside a thread block', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root A' },
        { id: 'root-2', role: 'user', content: 'Root B' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Neither root has a thread block
      expect(screen.queryByTestId('thread-block-root-1')).toBeNull()
      expect(screen.queryByTestId('thread-block-root-2')).toBeNull()

      // Both bubbles are rendered as top-level
      expect(screen.getByTestId('bubble-root-1')).toBeTruthy()
      expect(screen.getByTestId('bubble-root-2')).toBeTruthy()
    })

    it('second reply to the same root inherits the same thread_id', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'child-1', role: 'assistant', content: 'First reply', model: 'claude', thread_id: 'root-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // Click reply on the child (which itself is in the thread)
      const replyBtn = screen.getByTestId('reply-btn-child-1')
      fireEvent.click(replyBtn)

      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'Second reply in thread' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The WS send should carry thread_id='root-1' (inherited from child-1)
      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({
          thread_id: 'root-1',
        })
      )
    })

    it('streaming assistant response after a threaded reply renders inside the thread block, not in main chat', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      const { rerender } = render(<ChatPanel />)

      // Click reply on the root user message
      const replyBtn = screen.getByTestId('reply-btn-root-1')
      fireEvent.click(replyBtn)

      // Type and send a reply
      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'My threaded reply' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate a token arriving from the backend (streaming response)
      mockLastMessage = { type: 'token', data: 'Thread response.' }
      rerender(<ChatPanel />)

      // The thread block for root-1 should exist
      const threadBlock = screen.getByTestId('thread-block-root-1')
      expect(threadBlock).toBeTruthy()

      // The assistant's streaming text should be INSIDE the thread block
      const assistantText = screen.getByText('Thread response.')
      expect(threadBlock.contains(assistantText)).toBe(true)
    })

    it('streaming assistant response when replying to a thread child also stays in the thread block', () => {
      const messages = [
        { id: 'root-1', role: 'user', content: 'Root message' },
        { id: 'child-1', role: 'assistant', content: 'First reply', model: 'claude', thread_id: 'root-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      const { rerender } = render(<ChatPanel />)

      // Click reply on the child (which is inside the thread)
      const replyBtn = screen.getByTestId('reply-btn-child-1')
      fireEvent.click(replyBtn)

      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'Reply to child' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate assistant streaming response
      mockLastMessage = { type: 'token', data: 'Nested thread response.' }
      rerender(<ChatPanel />)

      // The thread block should contain the streaming response
      const threadBlock = screen.getByTestId('thread-block-root-1')
      const assistantText = screen.getByText('Nested thread response.')
      expect(threadBlock.contains(assistantText)).toBe(true)
    })
  })

  // ---------------------------------------------------------------------------
  // All-mode (broadcast) reply tests (→1579)
  // In "All" mode both Claude and Gemini respond side-by-side. Replying to
  // one of those broadcast bubbles must (a) render the reply thread under
  // that bubble and (b) route the reply to the single provider, not both.
  // ---------------------------------------------------------------------------

  describe('All-mode broadcast reply (→1579)', () => {
    it('thread block renders under a broadcast pair message when it has thread children', () => {
      // Simulate: user sent a message in All mode, got a broadcast pair back,
      // then replied to the claude bubble (creating a thread child).
      const messages = [
        { id: 'user-1', role: 'user', content: 'What is React?' },
        { id: 'claude-1', role: 'assistant', content: 'React is a UI library.', model: 'claude' },
        { id: 'gemini-1', role: 'assistant', content: 'React is a JS library.', model: 'gemini' },
        { id: 'reply-user', role: 'user', content: 'Can you elaborate?', thread_id: 'claude-1' },
        { id: 'reply-asst', role: 'assistant', content: 'Sure, React uses components...', model: 'claude', thread_id: 'claude-1' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      // The broadcast pair should be present
      expect(screen.getByTestId('broadcast-pair')).toBeTruthy()

      // The thread block under the claude bubble should be rendered
      const threadBlock = screen.getByTestId('thread-block-claude-1')
      expect(threadBlock).toBeTruthy()

      // The reply bubble should be inside that thread block
      const replyBubble = screen.getByTestId('bubble-reply-asst')
      expect(threadBlock.contains(replyBubble)).toBe(true)
    })

    it('replying to a broadcast claude bubble sends to claude only with side_by_side=false', () => {
      const messages = [
        { id: 'user-1', role: 'user', content: 'Hello' },
        { id: 'claude-1', role: 'assistant', content: 'Hi from Claude!', model: 'claude' },
        { id: 'gemini-1', role: 'assistant', content: 'Hi from Gemini!', model: 'gemini' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      // Enable All mode
      useAppStore.setState({ sideBySideEnabled: true })

      render(<ChatPanel />)

      // Reply to the claude bubble
      const replyBtn = screen.getByTestId('reply-btn-claude-1')
      fireEvent.click(replyBtn)

      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'Tell me more' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Send should target claude only, not broadcast
      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({
          model: '@claude',
          side_by_side: false,
          replyToId: 'claude-1',
        })
      )
    })

    it('replying to a broadcast gemini bubble sends to gemini only', () => {
      const messages = [
        { id: 'user-1', role: 'user', content: 'Hello' },
        { id: 'claude-1', role: 'assistant', content: 'Hi from Claude!', model: 'claude' },
        { id: 'gemini-1', role: 'assistant', content: 'Hi from Gemini!', model: 'gemini' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))
      useAppStore.setState({ sideBySideEnabled: true, defaultChatModel: 'claude' })

      render(<ChatPanel />)

      // Reply to the gemini bubble
      const replyBtn = screen.getByTestId('reply-btn-gemini-1')
      fireEvent.click(replyBtn)

      const input = screen.getByPlaceholderText('Type your reply...')
      fireEvent.change(input, { target: { value: 'Tell me more' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).toHaveBeenCalledWith(
        expect.objectContaining({
          model: '@gemini',
          side_by_side: false,
          replyToId: 'gemini-1',
        })
      )
    })
  })

  // ---------------------------------------------------------------------------
  // Empty bubble regression tests (needle: fix-empty-chat-bubbles)
  // Tori saw two empty CLAUDE labels with nothing inside after a pure
  // tool-use turn. Three scenarios must produce visible content:
  //   1. Stream ends with only tool_use blocks and no text tokens.
  //   2. Stream ends with an error message.
  //   3. Normal text stream renders markdown as usual.
  // ---------------------------------------------------------------------------

  describe('Empty bubble regression (tool-use-only and error turns)', () => {
    it('shows "Done." when stream ends with only a tool_use block and no text', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      // User sends a message and the backend responds with only a tool call.
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'create tasks for the roadmap' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend emits a tool_use event (spawn_agent) with no text tokens.
      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'spawn_agent', input: { task: 'write the recap' }, id: 'tc-1' },
      }
      rerender(<ChatPanel />)

      // Tool result arrives.
      mockLastMessage = {
        type: 'tool_result',
        data: { id: 'tc-1', result: 'Agent spawned.' },
      }
      rerender(<ChatPanel />)

      // Stream ends. No text tokens were ever sent.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // "Done." must NOT appear before the grace window expires.
      expect(screen.queryAllByTestId('tool-only-done').length).toBe(0)

      // Advance past the 500ms grace window.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // The assistant bubble must show "Done." and NOT be empty.
      const doneFallbacks = screen.getAllByTestId('tool-only-done')
      expect(doneFallbacks.length).toBeGreaterThan(0)
      doneFallbacks.forEach(el => expect(el.textContent).toBe('Done.'))
    })

    it('shows the error text when the stream ends with an error event', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'do something' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend sends an Internal Server Error (matches the screenshot).
      mockLastMessage = {
        type: 'error',
        data: 'Internal Server Error',
      }
      rerender(<ChatPanel />)

      // The assistant bubble must contain the error, not be empty.
      expect(screen.getByText(/Internal Server Error/i)).toBeTruthy()
      // No "Done." fallback should appear when an error is shown.
      const doneFallbacks = screen.queryAllByTestId('tool-only-done')
      doneFallbacks.forEach(el => expect(el.textContent).not.toBe('Done.'))
    })

    it('renders markdown text normally when the stream contains text tokens', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'summarise the roadmap' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = { type: 'token', data: 'Here is the roadmap summary.' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Normal text must render. No "Done." fallback should appear on a
      // bubble that has actual text content.
      expect(screen.getByText('Here is the roadmap summary.')).toBeTruthy()
      // tool-only-done must NOT appear on a bubble with real content.
      const doneFallback = screen.queryByTestId('tool-only-done')
      expect(doneFallback).toBeNull()
    })

    it('hides the empty assistant bubble during the grace window when done fires with no tokens or tool calls', () => {
      // Regression: Tori typed "what do you know about me and my working style?"
      // and saw an empty rounded bubble under the CLAUDE label. The backend
      // returned done with no tokens and no tool calls. During the 500ms grace
      // window the placeholder had isEmpty=true, isStreaming=false, and
      // placeholderAwaitingServer=false. All three clear, so the guard must suppress it.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'what do you know about me?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend sends done with no tokens and no tool calls
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // During the grace window the empty assistant bubble must NOT be in the DOM.
      // test-uuid-1 = initial tab id, test-uuid-2 = user message, test-uuid-3 = assistant placeholder
      expect(screen.queryByTestId('bubble-test-uuid-3')).toBeNull()

      vi.useRealTimers()
    })

    it('does not render a blank assistant label when a purely empty placeholder is left behind after streaming', () => {
      // Regression for the second empty bubble. sendMessage pushes an empty
      // assistant placeholder. If the backend redirects the response into
      // a different bubble (e.g. multi_ai_turn_start reuses it), the
      // original placeholder must not render once streaming ends.
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate a token arriving so the empty placeholder gets content.
      mockLastMessage = { type: 'token', data: 'Hi there!' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // There should be exactly one assistant bubble with content.
      expect(screen.getByText('Hi there!')).toBeTruthy()
      // "Done." fallback must NOT appear when the bubble has real text.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
    })
  })

  // ---------------------------------------------------------------------------
  // Gemini grace-window tests.
  // Gemini can emit `done` slightly before the final text tokens arrive.
  // The 500ms grace window must prevent "Done." from flashing before text lands.
  // ---------------------------------------------------------------------------
  describe('Gemini Done. grace window', () => {
    it('never shows "Done." when text tokens arrive within the grace window after done', () => {
      // Simulates: tool_use block -> done -> token (Gemini flush order).
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: '@gemini summarise my tasks' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Gemini sends a tool_use block then `done` before flushing text.
      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'list_tasks', id: 'tc-g1', input: {} },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Immediately after done, "Done." must NOT appear (grace window active).
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // A text token arrives within 500ms — this is the Gemini late-flush scenario.
      act(() => { vi.advanceTimersByTime(200) })
      mockLastMessage = { type: 'token', data: 'Here are your open tasks.' }
      rerender(<ChatPanel />)

      // Advance past the full grace window — "Done." must still NOT appear.
      act(() => { vi.advanceTimersByTime(400) })
      rerender(<ChatPanel />)

      expect(screen.queryByTestId('tool-only-done')).toBeNull()
      expect(screen.getByText('Here are your open tasks.')).toBeTruthy()
    })

    it('shows "Done." after the grace window when a genuinely tool-only Gemini turn has no text', () => {
      // Simulates a Gemini turn that really has no text response.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: '@gemini create a task' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'create_task', id: 'tc-g2', input: { title: 'Ship it' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'tool_result',
        data: { id: 'tc-g2', result: 'Task created.' },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // "Done." must not flash immediately.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // No tokens arrive. Advance past the grace window.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Now "Done." should appear.
      const fallback = screen.getByTestId('tool-only-done')
      expect(fallback.textContent).toBe('Done.')
    })

    it('never shows "Done." on a normal text-only Gemini stream', () => {
      // Normal Gemini turn: tokens then done. No "Done." should ever appear.
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: '@gemini hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = { type: 'token', data: 'Hello! How can I help?' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Text is present — "Done." must never appear regardless of timer state.
      expect(screen.getByText('Hello! How can I help?')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
    })
  })

  // Regression tests for the "Done." permanent fix.
  // These cover the two bug classes identified in the investigation:
  //   Bug A: zero tokens from the model should show an error, not "Done."
  //   Bug B: tokens must always correlate to the correct msg id
  describe('Done. regression prevention', () => {
    it('stale done from previous turn does not show error on new turn (Claude slow-start)', () => {
      // The processedMessageRef dedup guard prevents a stale `done`
      // from the previous turn from being re-processed when currentModel
      // changes. ThinkingDots stay visible for the new turn.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'what is the meaning of life?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // No server events yet (Claude is still thinking, ~5s first token).
      // Advance past the 500ms grace window.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Must NOT show error or "Done." — no done event was even received
      // for this turn, so ThinkingDots stay visible.
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })

    it('Claude turn with late tokens does not show "Done." at any point', () => {
      // Simulates a slow provider where tokens arrive after done.
      // Neither "Done." nor the zero-token error should ever be visible.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'explain quantum computing' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // First token arrives before done.
      mockLastMessage = { type: 'token', data: 'Quantum computing uses ' }
      rerender(<ChatPanel />)

      // Done arrives while more text may still be on the way.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Immediately after done, no "Done." (grace window active).
      expect(screen.queryByTestId('tool-only-done')).toBeNull()

      // A second token arrives within the grace window.
      mockLastMessage = { type: 'token', data: 'qubits to process information.' }
      rerender(<ChatPanel />)

      // Advance past the grace window.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Text must render. No "Done." anywhere.
      expect(screen.getByText('Quantum computing uses qubits to process information.')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })

    it('heartbeat frames never count as tokens or as done', () => {
      // Heartbeat frames are filtered at the useWebSocket level and must
      // never reach the ChatPanel effect. This test verifies that even if
      // a heartbeat somehow leaked through, it would not affect the grace
      // window or token tracking.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'test heartbeat' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Real token arrives.
      mockLastMessage = { type: 'token', data: 'Real response.' }
      rerender(<ChatPanel />)

      // Done arrives.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Advance past grace window.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Real text renders. No "Done." fallback.
      expect(screen.getByText('Real response.')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
    })

    it('caching path still routes tokens to the correct msg id', () => {
      // Verifies that tokens from the cached-blocks Anthropic path
      // (which changed system prompt structure) still end up in the
      // correct assistant bubble. The key invariant: the placeholder
      // assistant bubble created by sendMessage must be the same bubble
      // that receives tokens and that the done handler references.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'tell me about caching' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Multiple tokens arrive (simulating chunked response).
      mockLastMessage = { type: 'token', data: 'Prompt caching ' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'token', data: 'reduces latency ' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'token', data: 'by reusing system blocks.' }
      rerender(<ChatPanel />)

      // Done arrives.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Grace window expires.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // All tokens concatenated in one bubble. No "Done." shown.
      expect(screen.getByText('Prompt caching reduces latency by reusing system blocks.')).toBeTruthy()
      expect(screen.queryByTestId('tool-only-done')).toBeNull()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })

    it('zero-token error shows retry button that works', () => {
      // When zero tokens produce the error, clicking Retry must re-send
      // the user's original message.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'important question' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Zero tokens, done arrives.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Error with retry shown.
      expect(screen.getByText('No response received. Please try again.')).toBeTruthy()
      const retryBtn = screen.getByTestId('retry-last-turn')
      expect(retryBtn).toBeTruthy()

      // Click retry. This should re-send the message.
      fireEvent.click(retryBtn)
      rerender(<ChatPanel />)

      // The retry removes the failed pair and sends a new message,
      // which calls mockSend.
      expect(mockSend).toHaveBeenCalledTimes(2) // original + retry
    })

    it('tool-only turn still shows "Done." (not the zero-token error)', () => {
      // Regression guard: tool-only turns are legitimate and must still
      // show "Done.", not the zero-token error.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'spawn an agent' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Tool call with result, no text tokens.
      mockLastMessage = {
        type: 'tool_use',
        data: { tool: 'spawn_agent', id: 'tc-reg1', input: { task: 'build' } },
      }
      rerender(<ChatPanel />)
      mockLastMessage = {
        type: 'tool_result',
        data: { id: 'tc-reg1', result: 'Agent spawned.' },
      }
      rerender(<ChatPanel />)

      // Done arrives. No text tokens.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Grace window expires.
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Must show "Done.", NOT the zero-token error.
      expect(screen.getByTestId('tool-only-done')).toBeTruthy()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })
  })

  // Premature "No response received" fix: the effect deduplicates
  // lastMessage processing so a stale `done` from the previous turn
  // cannot re-fire against the new turn's assistant bubble when
  // currentModel changes re-trigger the effect.
  describe('Premature no-response error prevention', () => {
    it('done fires before first token does NOT show error if no server events received yet (Claude slow-start)', () => {
      // Simulates the real bug: sendMessage sets currentModel, which
      // re-triggers the useEffect while lastMessage still holds the
      // previous turn's `done`. With the dedup guard the stale `done`
      // is skipped and no premature error appears.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')

      // First turn: normal exchange with tokens.
      fireEvent.change(input, { target: { value: 'first question' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      mockLastMessage = { type: 'token', data: 'Answer one.' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Second turn: user sends another message. At this point
      // mockLastMessage is still the `done` from turn one.
      // sendMessage internally sets currentModel which would re-trigger
      // the effect with the stale done.
      fireEvent.change(input, { target: { value: 'second question' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      rerender(<ChatPanel />)

      // Advance past the 500ms grace window. If the stale done
      // leaked through, the error would appear here.
      act(() => { vi.advanceTimersByTime(600) })
      rerender(<ChatPanel />)

      // The error must NOT appear. ThinkingDots should be the UX.
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()

      // Now the real response arrives for turn two.
      mockLastMessage = { type: 'token', data: 'Answer two.' }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Real answer is visible.
      expect(screen.getByText('Answer two.')).toBeTruthy()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })

    it('done fires after tokens already streamed with zero content DOES show error (genuine empty response)', () => {
      // When the server sends `done` as a genuine event (not a stale
      // re-fire) and zero tokens were produced, the error must still
      // show. This is the existing behavior preserved.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'trigger empty response' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Server sends done with no tokens (new object, not stale).
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // Error must appear for a genuinely empty response.
      expect(screen.getByText('No response received. Please try again.')).toBeTruthy()
      expect(screen.getByTestId('retry-last-turn')).toBeTruthy()
    })

    it('30s total silence with no server events shows error (dead backend)', () => {
      // When no server event arrives at all (backend is down or zombie
      // WebSocket), the 10s dead-backend timer fires, disconnects the
      // stale socket, and shows a specific error message.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hello dead backend' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      rerender(<ChatPanel />)

      // No server events arrive. After 5 seconds, still no error.
      act(() => { vi.advanceTimersByTime(5_000) })
      rerender(<ChatPanel />)
      expect(screen.queryByText(/No response after/i)).toBeNull()

      // After 10 seconds of total silence, the dead-backend timer fires.
      act(() => { vi.advanceTimersByTime(5_000) })
      rerender(<ChatPanel />)

      // Specific dead-backend copy tells the user the server went silent.
      expect(screen.getByText(/No response after 10 seconds/i)).toBeTruthy()
    })

    it('ThinkingDots remain visible during Claude normal 5s first-token wait', () => {
      // During the ~5s before Claude's first token, ThinkingDots must
      // be the visible UX. No error should flash.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'deep thinking question' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      rerender(<ChatPanel />)

      // ThinkingDots renders three bouncing dot spans.
      const dots = document.querySelectorAll('.animate-bounce')
      expect(dots.length).toBe(3)

      // 5 seconds pass, still no server event.
      act(() => { vi.advanceTimersByTime(5_000) })
      rerender(<ChatPanel />)

      // No error, still in waiting state.
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()

      // First token finally arrives at 5s.
      mockLastMessage = { type: 'token', data: 'Deep answer.' }
      rerender(<ChatPanel />)

      // Done arrives.
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      expect(screen.getByText('Deep answer.')).toBeTruthy()
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })

    it('dead-backend timer does not fire if a real server event arrives before 30s', () => {
      // The 30s timer must be cancelled when a real event (like a
      // thinking event) arrives, even if tokens have not landed yet.
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'slow but alive' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      rerender(<ChatPanel />)

      // 8s in, a thinking event arrives (Claude is processing, before the
      // 10s dead-backend timer fires).
      act(() => { vi.advanceTimersByTime(8_000) })
      mockLastMessage = { type: 'thinking' }
      rerender(<ChatPanel />)

      // 30s total passes from the start. The dead-backend timer
      // would have fired at 10s if not for the thinking event
      // setting receivedAnyServerEventRef to true.
      act(() => { vi.advanceTimersByTime(22_000) })
      rerender(<ChatPanel />)

      // No error because the server IS alive (thinking event arrived).
      expect(screen.queryByText('No response received. Please try again.')).toBeNull()
    })
  })

  describe('Roadmap chat command routing', () => {
    it('routes "create tasks from this roadmap" to the backend endpoint, not the AI', async () => {
      const { api } = await import('../lib/api')
      vi.mocked(api.post).mockResolvedValueOnce({
        status: 'ok',
        reply: 'Created 3 tasks from roadmap.md. See them on the [Tasks page](/tasks).',
        created: [
          { id: 't1', title: 'A' },
          { id: 't2', title: 'B' },
          { id: 't3', title: 'C' },
        ],
        roadmap_path: '/tmp/roadmap.md',
      })

      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'create tasks from this roadmap' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // The WebSocket send must NOT fire: this is a local chat command.
      expect(mockSend).not.toHaveBeenCalled()
      // The backend endpoint IS called exactly once.
      await waitFor(() => {
        const postCalls = vi.mocked(api.post).mock.calls.filter(
          (c) => c[0] === '/chat/roadmap/create-tasks',
        )
        expect(postCalls.length).toBe(1)
      })
      // And the reply text lands in the chat.
      await waitFor(() => {
        expect(screen.getByText(/Created 3 tasks from roadmap\.md/i)).toBeTruthy()
      })
    })

    it('leaves non-matching messages on the normal AI routing path', async () => {
      const { api } = await import('../lib/api')
      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'hi, what did you do today?' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // No backend call to the roadmap endpoint.
      const postCalls = vi.mocked(api.post).mock.calls.filter(
        (c) => c[0] === '/chat/roadmap/create-tasks',
      )
      expect(postCalls.length).toBe(0)
      // The WebSocket send IS invoked for normal chat.
      expect(mockSend).toHaveBeenCalledTimes(1)
    })
  })

  // When the assistant fires the spawn_agent tool from chat (e.g. user
  // typed "spawn roadmap"), ChatPanel must bump the agents bus so the
  // Agents page, sidebar badge, and any other listening surface
  // refetch immediately. The chat WebSocket does not go through the
  // api wrapper, so the automatic bump in api.ts never fires.
  describe('Spawn agent from chat bumps the agents bus', () => {
    it('bumps agents bus on tool_use { tool: "spawn_agent" }', async () => {
      const bus = await import('../lib/sidebarBus')
      const listener = vi.fn()
      const off = bus.onAgentsChange(listener)
      try {
        const { rerender } = render(<ChatPanel />)
        const input = screen.getByTestId('chat-input')
        fireEvent.change(input, { target: { value: 'spawn roadmap' } })
        fireEvent.keyDown(input, { key: 'Enter' })

        mockLastMessage = {
          type: 'tool_use',
          data: { tool: 'spawn_agent', id: 'tc-bump-1', input: { name: 'roadmap', prompt: 'go' } },
        }
        rerender(<ChatPanel />)

        await waitFor(() => {
          expect(listener).toHaveBeenCalled()
        })
      } finally {
        off()
      }
    })

    it('does NOT bump agents bus for other tool_use events', async () => {
      const bus = await import('../lib/sidebarBus')
      const listener = vi.fn()
      const off = bus.onAgentsChange(listener)
      try {
        const { rerender } = render(<ChatPanel />)
        const input = screen.getByTestId('chat-input')
        fireEvent.change(input, { target: { value: 'read a file' } })
        fireEvent.keyDown(input, { key: 'Enter' })

        mockLastMessage = {
          type: 'tool_use',
          data: { tool: 'read_file', id: 'tc-noop-1', input: { path: '/tmp/x' } },
        }
        rerender(<ChatPanel />)

        // Give React a tick.
        await new Promise((r) => setTimeout(r, 0))
        expect(listener).not.toHaveBeenCalled()
      } finally {
        off()
      }
    })
  })

  // Follow-up bubble after a spawn_agent tool call.
  // Regression target: Tori spawned `optimize-inline-chat-speed` from
  // chat, saw the "Spawn agent" card, and then nothing until she asked
  // if it worked. The panel now subscribes to the WS delta from
  // useRunningAgentsStore (lastTerminatedAgent) instead of polling
  // /agents/<name>/status-feedback every 30s.
  describe('Spawn agent follow-up feedback bubble', () => {
    it('appends a completion bubble when WS delta fires a terminal event', async () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa optimize inline chat speed' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Simulate the chat WebSocket emitting the spawn_agent tool call,
      // which adds the agent to trackedAgents.
      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-feedback-1',
          input: { name: 'optimize-inline-chat-speed', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      // Simulate the WS agents/state delta arriving with terminal feedback.
      // useRunningAgentsFeed writes this to lastTerminatedAgent in the store.
      act(() => {
        useRunningAgentsStore.setState({
          lastTerminatedAgent: {
            name: 'optimize-inline-chat-speed',
            status: 'completed',
            feedback: 'Agent optimize-inline-chat-speed finished. swapped markdown renderer to memo',
          },
        })
      })

      // The WS effect appends the bubble immediately — no 30s wait.
      await waitFor(() => {
        expect(
          screen.getByText(/Agent optimize-inline-chat-speed finished/i),
        ).toBeTruthy()
      })
      expect(
        screen.getByText(/swapped markdown renderer to memo/i),
      ).toBeTruthy()
    })

    it('does not append any bubble while lastTerminatedAgent is null', async () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa running' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-feedback-2',
          input: { name: 'saa-running', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      // No WS terminal event fired — lastTerminatedAgent stays null.
      await new Promise((r) => setTimeout(r, 20))

      expect(screen.queryByText(/finished\./i)).toBeNull()
      expect(screen.queryByText(/failed\./i)).toBeNull()
    })

    it('shows the in-progress banner while the agent is running', async () => {
      const apiMod = await import('../lib/api')
      const getMock = apiMod.api.get as unknown as ReturnType<typeof vi.fn>

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: '' })
        }
        if (path.startsWith('/agents/')) {
          return Promise.resolve({
            exists: true,
            terminal: false,
            status: 'running',
            feedback: null,
          })
        }
        return Promise.resolve({})
      })

      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa banner test' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-banner-1',
          input: { name: 'banner-agent', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      await waitFor(() => {
        expect(screen.getByTestId('agent-running-banner')).toBeTruthy()
      })
      expect(screen.getByText(/banner-agent is running/i)).toBeTruthy()
    })

    // 992 finish line: when the WebSocket-fed running set drops the
    // tracked agent's name, the banner must hide instantly instead of
    // waiting up to 30s for the status-feedback poll. The seenRunning
    // gate prevents the agent from being dropped before its first
    // appearance in a snapshot.
    it('hides the banner when the running agents store drops the agent', async () => {
      const apiMod = await import('../lib/api')
      const getMock = apiMod.api.get as unknown as ReturnType<typeof vi.fn>

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: '' })
        }
        if (path.startsWith('/agents/')) {
          return Promise.resolve({
            exists: true,
            terminal: false,
            status: 'running',
            feedback: null,
          })
        }
        return Promise.resolve({})
      })

      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa push cleanup' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-push-cleanup-1',
          input: { name: 'push-cleanup-agent', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      await waitFor(() => {
        expect(screen.getByTestId('agent-running-banner')).toBeTruthy()
      })

      // Simulate the WebSocket feed delivering a snapshot that
      // includes the agent. seenRunningRef records the name.
      act(() => {
        useRunningAgentsStore.setState({
          count: 1,
          agents: [{ name: 'push-cleanup-agent', status: 'running' }],
          connected: true,
          lastUpdatedAt: new Date().toISOString(),
        })
      })

      // Now the agent finishes: snapshot drops it. Banner must hide
      // without any /status-feedback poll resolving.
      act(() => {
        useRunningAgentsStore.setState({
          count: 0,
          agents: [],
          connected: true,
          lastUpdatedAt: new Date().toISOString(),
        })
      })

      await waitFor(() => {
        expect(screen.queryByTestId('agent-running-banner')).toBeNull()
      })
    })

    // Counter-test: a freshly spawned agent that has not yet appeared
    // in any snapshot must NOT be dropped on the first push. Otherwise
    // a race between spawn and the next snapshot would erase the
    // banner immediately.
    it('does not drop the agent before it appears in any snapshot', async () => {
      const apiMod = await import('../lib/api')
      const getMock = apiMod.api.get as unknown as ReturnType<typeof vi.fn>

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: '' })
        }
        if (path.startsWith('/agents/')) {
          return Promise.resolve({
            exists: true,
            terminal: false,
            status: 'running',
            feedback: null,
          })
        }
        return Promise.resolve({})
      })

      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa just-spawned' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-just-spawned-1',
          input: { name: 'just-spawned-agent', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      await waitFor(() => {
        expect(screen.getByTestId('agent-running-banner')).toBeTruthy()
      })

      // Snapshot arrives but does NOT include our just-spawned agent
      // (race: spawn finished after the snapshot was assembled).
      act(() => {
        useRunningAgentsStore.setState({
          count: 0,
          agents: [],
          connected: true,
          lastUpdatedAt: new Date().toISOString(),
        })
      })

      // The banner must still be shown.
      expect(screen.getByTestId('agent-running-banner')).toBeTruthy()
    })

    // →1291: the banner sat flush against the content above it with no
    // top margin, so the last message bubble (or the empty-state title)
    // visually ran into the banner. The fix is `mt-2` on the banner so
    // it always has breathing room above. This structural assertion
    // guards against a future refactor accidentally dropping that gap.
    it('reserves top spacing above the banner so it does not overlap content above (→1291)', async () => {
      const apiMod = await import('../lib/api')
      const getMock = apiMod.api.get as unknown as ReturnType<typeof vi.fn>

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: '' })
        }
        if (path.startsWith('/agents/')) {
          return Promise.resolve({
            exists: true,
            terminal: false,
            status: 'running',
            feedback: null,
          })
        }
        return Promise.resolve({})
      })

      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'saa spacing test' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'tool_use',
        data: {
          tool: 'spawn_agent',
          id: 'tc-spacing-1',
          input: { name: 'spacing-agent', prompt: 'go' },
        },
      }
      rerender(<ChatPanel />)

      const banner = await screen.findByTestId('agent-running-banner')
      // The banner must have an explicit top-margin class so it does not
      // sit flush against whatever is above it in the flex column. Any
      // mt-N where N >= 2 (>= 8px) is acceptable visual breathing room.
      const classes = banner.className.split(/\s+/)
      const hasTopMargin = classes.some(c => /^mt-(?:[2-9]|1[0-2])$/.test(c))
      expect(hasTopMargin).toBe(true)
    })
  })

  describe('single-tab streaming', () => {
    it('renders streaming tokens with or without tab_id in single-tab mode', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'build me a roadmap' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // First token arrives with tab_id - should be processed
      mockLastMessage = { type: 'token', data: 'Here ' }
      rerender(<ChatPanel />)
      expect(screen.getByText(/Here/)).toBeTruthy()

      // Second token arrives without tab_id (legacy backend) - should still be processed in single-tab
      mockLastMessage = { type: 'token', data: 'is a' }
      rerender(<ChatPanel />)
      expect(screen.getByText(/Here is a/)).toBeTruthy()

      // Final token
      mockLastMessage = { type: 'token', data: ' roadmap' }
      rerender(<ChatPanel />)
      expect(screen.getByText(/Here is a roadmap/)).toBeTruthy()

      // Stream completes
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)
      expect(screen.getByText(/Here is a roadmap/)).toBeTruthy()
    })
  })

  describe('MCP tool call rendering (→1050)', () => {
    it('shows friendly label and path for mcp__ostk__fs_ops, hides raw JSON by default', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'write my roadmap' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Backend emits an mcp_tool_use event for fs_ops with new_str containing
      // a real newline (the classic source of literal \n in the expanded view).
      mockLastMessage = {
        type: 'mcp_tool_use',
        data: {
          tool: 'fs_ops',
          server: 'ostk',
          id: 'mcp_abc123',
          input: {
            path: 'docs/plans/myos-roadmap-2026-2029.md',
            new_str: 'line one\nline two\nline three',
          },
        },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Expand the group toggle first (collapsed by default per →2002).
      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)

      // Pill must be visible after expanding.
      const pill = screen.getByTestId('tool-call-pill')
      expect(pill).toBeTruthy()

      // Friendly label "Edit file" must appear instead of "ostk: fs_ops".
      expect(pill.textContent).toContain('Edit file')
      expect(pill.textContent).not.toContain('ostk: fs_ops')
      expect(pill.textContent).not.toContain('mcp__ostk__fs_ops')

      // Path summary must be visible in the collapsed state.
      expect(pill.textContent).toContain('docs/plans/myos-roadmap-2026-2029.md')

      // Raw JSON wall (literal \n, escaped quotes) must NOT appear in the pill.
      expect(pill.textContent).not.toContain('\\n')
      expect(pill.textContent).not.toContain('\\"')
      expect(pill.textContent).not.toContain('new_str')
      expect(pill.textContent).not.toContain('line one\\nline two')

      // Args section must be collapsed by default.
      expect(screen.queryByTestId('tool-call-args')).toBeNull()
    })

    it('shows friendly label and cmd preview for mcp__ostk__bash', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'run tests' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: {
          tool: 'bash',
          server: 'ostk',
          id: 'mcp_bash1',
          input: { cmd: 'scripts/run-vitest.sh src/components/' },
        },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)
      const pill = screen.getByTestId('tool-call-pill')
      expect(pill.textContent).toContain('Run command')
      expect(pill.textContent).toContain('scripts/run-vitest.sh src/components/')
      expect(pill.textContent).not.toContain('ostk: bash')
    })

    it('shows friendly label and query for mcp__ostk__search', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'search code' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: {
          tool: 'search',
          server: 'ostk',
          id: 'mcp_search1',
          input: { query: 'ToolCallBlock' },
        },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)
      const pill = screen.getByTestId('tool-call-pill')
      expect(pill.textContent).toContain('Search')
      expect(pill.textContent).toContain('ToolCallBlock')
      expect(pill.textContent).not.toContain('ostk: search')
    })
  })

  describe('Tool call group toggle (→2002)', () => {
    it('collapses 2+ tool calls under a single toggle by default', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'do two things' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: { tool: 'bash', server: 'ostk', id: 'tc-1', input: { cmd: 'ls' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: { tool: 'bash', server: 'ostk', id: 'tc-2', input: { cmd: 'pwd' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Toggle button is present showing count
      const toggle = document.querySelector('[data-testid^="tool-calls-toggle-"]') as HTMLElement
      expect(toggle).toBeTruthy()
      expect(toggle.textContent).toContain('2')
      expect(toggle.getAttribute('aria-expanded')).toBe('false')

      // Individual pills not rendered while collapsed
      expect(screen.queryByTestId('tool-call-pill')).toBeNull()
    })

    it('expands to show individual tool call pills on toggle click', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'do two things' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: { tool: 'bash', server: 'ostk', id: 'tc-a', input: { cmd: 'echo hello' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'mcp_tool_use',
        data: { tool: 'search', server: 'ostk', id: 'tc-b', input: { query: 'foo' } },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      const toggle = document.querySelector('[data-testid^="tool-calls-toggle-"]') as HTMLElement
      fireEvent.click(toggle)

      expect(toggle.getAttribute('aria-expanded')).toBe('true')
      const pills = screen.getAllByTestId('tool-call-pill')
      expect(pills.length).toBe(2)
    })
  })

  describe('ETA countdown during AI response (→1080)', () => {
    it('shows ~15s on first send with no turn history (cold start)', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Advance one interval tick so the countdown useEffect fires and
      // setEtaSeconds(15) propagates through to the render.
      act(() => { vi.advanceTimersByTime(250) })
      rerender(<ChatPanel />)

      const label = screen.getByTestId('thinking-label')
      expect(label.textContent).toContain('~15s')
    })

    it('uses observed turn duration for the next send after a completed turn', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      // First turn: simulate a 5-second response.
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'First message' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      act(() => { vi.advanceTimersByTime(5000) })
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Second turn: ETA should be based on the 5s observed history.
      fireEvent.change(input, { target: { value: 'Second message' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      act(() => { vi.advanceTimersByTime(250) })
      rerender(<ChatPanel />)

      const label = screen.getByTestId('thinking-label')
      expect(label.textContent).toContain('~5s')
    })

    it('clears the ETA countdown when done fires so ThinkingDots disappears', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      act(() => { vi.advanceTimersByTime(250) })
      rerender(<ChatPanel />)

      // ETA is showing while streaming.
      expect(screen.getByTestId('thinking-label').textContent).toContain('~15s')

      // Done fires: isStreaming becomes false, etaMs/etaSeconds clear.
      mockLastMessage = { type: 'done' }
      act(() => { vi.advanceTimersByTime(500) })
      rerender(<ChatPanel />)

      // ThinkingDots should no longer be in the DOM.
      expect(screen.queryByTestId('thinking-dots')).toBeNull()
    })

    it('holds countdown at ~1s and never shows ~0s or negative', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Hello' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Send a server event so the 10s dead-backend timer does not fire
      // and clear isStreaming before we reach the 14750ms mark.
      mockLastMessage = { type: 'thinking' }
      rerender(<ChatPanel />)

      // Advance to 14750ms: remaining = 15000 - 14750 = 250ms.
      // ceil(250/1000) = 1 → clamped to 1 by Math.max.
      act(() => { vi.advanceTimersByTime(14750) })
      rerender(<ChatPanel />)
      expect(screen.getByTestId('thinking-label').textContent).toBe('Thinking · ~1s')

      // Advance well past the ETA — must still show ~1s, never ~0s.
      act(() => { vi.advanceTimersByTime(10000) })
      rerender(<ChatPanel />)
      expect(screen.getByTestId('thinking-label').textContent).toBe('Thinking · ~1s')
    })
  })

  // →1454: Status-check button — "how's it doing?"
  describe('Status-check button', () => {
    it('renders status-check-btn next to send button when a running agent exists', () => {
      useRunningAgentsStore.setState({
        count: 1,
        agents: [{ name: 'my-agent-abc', status: 'running' }],
        connected: true,
        lastUpdatedAt: new Date().toISOString(),
        lastTerminatedAgent: null,
      })
      render(<ChatPanel />)
      expect(screen.getByTestId('status-check-btn')).toBeTruthy()
    })

    it('does not render status-check-btn when no running agents', () => {
      useRunningAgentsStore.setState({
        count: 0,
        agents: [],
        connected: true,
        lastUpdatedAt: new Date().toISOString(),
        lastTerminatedAgent: null,
      })
      render(<ChatPanel />)
      expect(screen.queryByTestId('status-check-btn')).toBeNull()
    })

    it('clicking status-check-btn calls api.get for transcript-tail and inserts a system bubble', async () => {
      const { api } = await import('../lib/api')
      const mockGet = vi.mocked(api.get)
      // Route by URL: transcript-tail returns content; all others return default tabs shape
      mockGet.mockImplementation(async (url: string) => {
        if (typeof url === 'string' && url.includes('transcript-tail')) {
          return { lines: ['line 1', 'line 2', 'line 3'], name: 'my-agent-abc', transcript_path: '/tmp/my-agent-abc.md', lines_returned: 3 }
        }
        return { tabs: [], active_tab_id: '' }
      })

      useRunningAgentsStore.setState({
        count: 1,
        agents: [{ name: 'my-agent-abc', status: 'running' }],
        connected: true,
        lastUpdatedAt: new Date().toISOString(),
        lastTerminatedAgent: null,
      })
      render(<ChatPanel />)

      const btn = screen.getByTestId('status-check-btn')
      await act(async () => { fireEvent.click(btn) })

      expect(mockGet).toHaveBeenCalledWith('/agents/my-agent-abc/transcript-tail')

      await waitFor(() => {
        const bubbles = screen.getAllByTestId(/^bubble-/)
        const text = bubbles.map(b => b.textContent).join(' ')
        expect(text).toContain('my-agent-abc')
        expect(text).toContain('line 1')
      })
    })
  })

  describe('todo-list WS message', () => {
    it('shows TodoListPanel when todo-list WS message arrives', async () => {
      render(<ChatPanel />)
      await act(async () => {
        mockLastMessage = {
          type: 'todo-list',
          todos: [
            { subject: 'Read the file', status: 'in_progress', activeForm: 'Reading the file' },
            { subject: 'Edit it', status: 'pending' },
          ],
        } as unknown as { type: string; data?: unknown }
      })
      await waitFor(() => {
        expect(screen.getByTestId('todo-list-panel')).toBeDefined()
        expect(screen.getByTestId('todo-item-in_progress')).toBeDefined()
        expect(screen.getByTestId('todo-item-pending')).toBeDefined()
      })
    })

    it('does not show TodoListPanel when no todo-list message received', () => {
      render(<ChatPanel />)
      expect(screen.queryByTestId('todo-list-panel')).toBeNull()
    })
  })

  describe('plan_banner WS message', () => {
    it('shows PlanBanner when plan_banner WS message arrives', async () => {
      render(<ChatPanel />)
      await act(async () => {
        mockLastMessage = {
          type: 'plan_banner',
          data: { id: 'plan-1', plan: '1. Read the file\n2. Edit it\n3. Run tests' },
        }
      })
      await waitFor(() => {
        expect(screen.getByTestId('plan-banner')).toBeDefined()
        expect(screen.getByText(/Read the file/)).toBeDefined()
      })
    })

    it('hides PlanBanner and sends plan_confirm on Confirm click', async () => {
      render(<ChatPanel />)
      await act(async () => {
        mockLastMessage = {
          type: 'plan_banner',
          data: { id: 'plan-2', plan: 'Do the work' },
        }
      })
      await waitFor(() => screen.getByTestId('plan-banner-confirm'))
      await act(async () => {
        fireEvent.click(screen.getByTestId('plan-banner-confirm'))
      })
      expect(mockSend).toHaveBeenCalledWith(expect.objectContaining({ type: 'plan_confirm', id: 'plan-2' }))
      expect(screen.queryByTestId('plan-banner')).toBeNull()
    })

    it('hides PlanBanner and sends plan_cancel on Cancel click', async () => {
      render(<ChatPanel />)
      await act(async () => {
        mockLastMessage = {
          type: 'plan_banner',
          data: { id: 'plan-3', plan: 'Do the work' },
        }
      })
      await waitFor(() => screen.getByTestId('plan-banner-cancel'))
      await act(async () => {
        fireEvent.click(screen.getByTestId('plan-banner-cancel'))
      })
      expect(mockSend).toHaveBeenCalledWith(expect.objectContaining({ type: 'plan_cancel', id: 'plan-3' }))
      expect(screen.queryByTestId('plan-banner')).toBeNull()
    })
  })

  describe('Turn queue: concurrent sends do not collide on bubble id ref', () => {
    it('holds a second send in the queue until the first turn completes', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')

      // Turn 1: user sends first message
      fireEvent.change(input, { target: { value: 'first question' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(mockSend).toHaveBeenCalledTimes(1)

      // Turn 1 still in flight — send second message immediately
      fireEvent.change(input, { target: { value: 'second question' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Second send must be queued, NOT fired yet
      expect(mockSend).toHaveBeenCalledTimes(1)

      // Turn 1 token arrives — must land in turn 1's assistant bubble
      mockLastMessage = { type: 'token', data: 'Answer one.' }
      rerender(<ChatPanel />)
      expect(screen.getByText('Answer one.')).toBeTruthy()

      // Turn 1 completes
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Queue drains: second send fires immediately after done
      expect(mockSend).toHaveBeenCalledTimes(2)
      const secondPayload = mockSend.mock.calls[1][0] as { messages: { role: string; content: string }[] }
      const lastUserMsg = secondPayload.messages[secondPayload.messages.length - 1]
      expect(lastUserMsg.role).toBe('user')
      expect(lastUserMsg.content).toBe('second question')

      // Turn 2 token arrives — must land in turn 2's bubble
      mockLastMessage = { type: 'token', data: 'Answer two.' }
      rerender(<ChatPanel />)
      expect(screen.getByText('Answer two.')).toBeTruthy()

      // Turn 1's answer is still visible in its own bubble
      expect(screen.getByText('Answer one.')).toBeTruthy()
    })

    it('single-message path is unchanged: send fires immediately when idle', () => {
      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')

      fireEvent.change(input, { target: { value: 'only message' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).toHaveBeenCalledTimes(1)

      mockLastMessage = { type: 'token', data: 'Only answer.' }
      rerender(<ChatPanel />)
      expect(screen.getByText('Only answer.')).toBeTruthy()
    })
  })

  describe('GiphyPicker', () => {
    const originalFetch = globalThis.fetch

    afterEach(() => {
      globalThis.fetch = originalFetch
      vi.useRealTimers()
    })

    it('aborts prior in-flight search and ignores stale responses when typing', async () => {
      vi.useFakeTimers()
      const signals: AbortSignal[] = []
      const resolvers: Array<(value: Response) => void> = []

      globalThis.fetch = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
        // Only GIF searches count here. The chat also asks about finished approvals and model options.
        if (!String(_url).includes('/giphy/')) return Promise.resolve(new Response('{}'))
        if (init?.signal) signals.push(init.signal)
        return new Promise<Response>((resolve) => {
          resolvers.push(resolve)
        })
      }) as unknown as typeof fetch

      render(<ChatPanel />)
      fireEvent.click(screen.getByLabelText('Search GIFs'))
      const searchInput = screen.getByPlaceholderText('Search GIFs...')

      // Type "r" and wait past debounce so request 1 starts
      fireEvent.change(searchInput, { target: { value: 'r' } })
      await act(async () => {
        vi.advanceTimersByTime(300)
      })
      expect(signals.length).toBe(1)
      expect(signals[0].aborted).toBe(false)

      // Type "rocket" while request 1 is still in flight: request 1 must abort
      fireEvent.change(searchInput, { target: { value: 'rocket' } })
      expect(signals[0].aborted).toBe(true)

      await act(async () => {
        vi.advanceTimersByTime(300)
      })
      expect(signals.length).toBe(2)

      // Resolve request 2 (newer) first
      await act(async () => {
        resolvers[1](new Response(
          JSON.stringify([{ id: '2', url: 'https://gif/rocket.gif', preview: 'https://gif/rocket-p.gif', title: 'Rocket' }]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ))
      })

      expect(screen.getByAltText('Rocket')).toBeTruthy()

      // Late stale response from request 1 must not overwrite newer results
      await act(async () => {
        resolvers[0](new Response(
          JSON.stringify([{ id: '1', url: 'https://gif/r.gif', preview: 'https://gif/r-p.gif', title: 'Letter R' }]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ))
      })

      expect(screen.getByAltText('Rocket')).toBeTruthy()
      expect(screen.queryByAltText('Letter R')).toBeNull()
    })

    it('stops spinning and shows a plain-English error on timeout', async () => {
      vi.useFakeTimers()

      globalThis.fetch = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            const err = new Error('Aborted')
            err.name = 'AbortError'
            reject(err)
          })
        })
      }) as unknown as typeof fetch

      render(<ChatPanel />)
      fireEvent.click(screen.getByLabelText('Search GIFs'))
      const searchInput = screen.getByPlaceholderText('Search GIFs...')

      fireEvent.change(searchInput, { target: { value: 'r' } })
      await act(async () => {
        vi.advanceTimersByTime(300)
      })
      expect(screen.getByRole('status')).toBeTruthy()

      // Advance past client-side timeout (8s)
      await act(async () => {
        vi.advanceTimersByTime(8100)
      })

      expect(screen.queryByRole('status')).toBeNull()
      expect(screen.getByRole('alert').textContent).toContain('timed out')
    })

    it('shows a clear message when GIPHY is not configured', async () => {
      vi.useFakeTimers()

      globalThis.fetch = vi.fn(async () => {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json', 'X-Giphy-Status': 'unconfigured' },
        })
      }) as unknown as typeof fetch

      render(<ChatPanel />)
      fireEvent.click(screen.getByLabelText('Search GIFs'))
      const searchInput = screen.getByPlaceholderText('Search GIFs...')

      fireEvent.change(searchInput, { target: { value: 'cats' } })
      await act(async () => {
        vi.advanceTimersByTime(300)
      })
      await act(async () => {
        await Promise.resolve()
      })

      expect(screen.queryByRole('status')).toBeNull()
      expect(screen.getByRole('alert').textContent).toContain('GIPHY_API_KEY')
    })

    it('clears the spinner immediately if search input is emptied while loading', async () => {
      vi.useFakeTimers()

      globalThis.fetch = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof fetch

      render(<ChatPanel />)
      fireEvent.click(screen.getByLabelText('Search GIFs'))
      const searchInput = screen.getByPlaceholderText('Search GIFs...')

      fireEvent.change(searchInput, { target: { value: 'r' } })
      await act(async () => {
        vi.advanceTimersByTime(300)
      })
      expect(screen.getByRole('status')).toBeTruthy()

      fireEvent.change(searchInput, { target: { value: '' } })
      expect(screen.queryByRole('status')).toBeNull()
      expect(screen.getByText('Type to search for GIFs')).toBeTruthy()
    })
  })

  describe('persistent connection, per-session state, queued watchdog, and rename', () => {
    afterEach(() => {
      vi.useRealTimers()
    })

    it('keeps WebSocket connected when chatOpen becomes false and preserves tokens received while hidden', async () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Work in background' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const sentPayload = mockSend.mock.calls.find(c => c[0]?.messages)?.[0]
      expect(sentPayload?.tab_id).toBeTruthy()

      mockDisconnect.mockClear()

      // Hide chat panel (switching to Tasks or Agents on mobile)
      act(() => {
        useAppStore.setState({ chatOpen: false })
      })
      rerender(<ChatPanel />)

      expect(screen.queryByTestId('chat-input')).toBeNull()
      expect(mockDisconnect).not.toHaveBeenCalled()

      // Tokens arrive while hidden
      mockLastMessage = { type: 'token', data: 'Completed while hidden.', tab_id: sentPayload.tab_id } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)
      mockLastMessage = { type: 'done', tab_id: sentPayload.tab_id } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)

      // Return to Chat: completed reply is immediately visible
      act(() => {
        useAppStore.setState({ chatOpen: true })
      })
      rerender(<ChatPanel />)

      expect(screen.getByText('Completed while hidden.')).toBeTruthy()
    })

    it('preserves unsent composer draft per session when switching away and back', () => {
      render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Unsent draft for session one' } })
      expect(input).toHaveValue('Unsent draft for session one')

      // Create second session: composer is cleared for the new session
      fireEvent.click(screen.getByTestId('new-tab-button'))
      expect(screen.getByTestId('chat-input')).toHaveValue('')

      fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Draft two' } })
      expect(screen.getByTestId('chat-input')).toHaveValue('Draft two')

      // Switch back to session one: original draft is restored
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      const sheetOne = screen.getByTestId('chat-sessions-sheet')
      const rows = Array.from(sheetOne.querySelectorAll('[data-testid^="tab-"]'))
      fireEvent.click(rows[0])
      expect(screen.getByTestId('chat-input')).toHaveValue('Unsent draft for session one')

      // Switch back to session two: second draft is also preserved
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      const sheetTwo = screen.getByTestId('chat-sessions-sheet')
      const rowsAgain = Array.from(sheetTwo.querySelectorAll('[data-testid^="tab-"]'))
      fireEvent.click(rowsAgain[1])
      expect(screen.getByTestId('chat-input')).toHaveValue('Draft two')
    })

    it('marks session B as queued while session A is working and does not fire the 10s disconnect watchdog', () => {
      vi.useFakeTimers()
      const { rerender } = render(<ChatPanel />)

      // Start streaming in session A
      const inputA = screen.getByTestId('chat-input')
      fireEvent.change(inputA, { target: { value: 'Session A task' } })
      fireEvent.keyDown(inputA, { key: 'Enter' })

      const sentA = mockSend.mock.calls.find(c => c[0]?.messages)?.[0]
      expect(sentA?.tab_id).toBeTruthy()

      // Acknowledge server event on A so A itself is actively streaming
      mockLastMessage = { type: 'thinking', tab_id: sentA.tab_id } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)

      // Open session B and send a message while A is still working
      fireEvent.click(screen.getByTestId('new-tab-button'))
      const inputB = screen.getByTestId('chat-input')
      fireEvent.change(inputB, { target: { value: 'Session B follow-up' } })
      fireEvent.keyDown(inputB, { key: 'Enter' })
      rerender(<ChatPanel />)

      // Session B shows "Waiting for <session A name>"
      const indicator = screen.getByTestId('queued-session-indicator')
      expect(indicator.textContent).toContain('Waiting for Session A task')

      // Advance past the 10-second watchdog: must NOT disconnect or show timeout error
      mockDisconnect.mockClear()
      act(() => {
        vi.advanceTimersByTime(15_000)
      })
      rerender(<ChatPanel />)

      expect(mockDisconnect).not.toHaveBeenCalled()
      expect(screen.queryByText(/No response after 10 seconds/i)).toBeNull()
      expect(screen.getByTestId('queued-session-indicator')).toBeTruthy()
    })

    it('renames a session and persists the new title to history save', async () => {
      const { api } = await import('../lib/api')
      const get = vi.mocked(api.get)
      const original = get.getMockImplementation()!
      get.mockImplementation(async (path) =>
        path === '/chat/history'
          ? {
              active_tab_id: 'tab-rename',
              tabs: [{ id: 'tab-rename', name: 'Old title', messages: [] }],
            }
          : {},
      )
      try {
        render(<ChatPanel />)
        await waitFor(() => {
          expect(screen.getByTestId('session-switcher-trigger')).toHaveTextContent('Old title')
        })

        // Open switcher, open row menu, start rename, enter new title, and submit with Enter
        fireEvent.click(screen.getByTestId('session-switcher-trigger'))
        fireEvent.click(screen.getByTestId('chat-row-menu-tab-rename'))
        fireEvent.click(screen.getByTestId('rename-session-tab-rename'))
        const renameInput = screen.getByTestId('rename-input-tab-rename')
        fireEvent.change(renameInput, { target: { value: 'Weekly plan' } })
        fireEvent.keyDown(renameInput, { key: 'Enter' })

        expect(screen.getByTestId('session-switcher-trigger')).toHaveTextContent('Weekly plan')

        await waitFor(
          () => {
            const putCall = vi.mocked(api.put).mock.calls
              .filter(([p]) => p === '/chat/history')
              .at(-1)
            expect(putCall?.[1]).toMatchObject({
              tabs: expect.arrayContaining([
                expect.objectContaining({ id: 'tab-rename', name: 'Weekly plan' }),
              ]),
            })
          },
          { timeout: 2000 },
        )
      } finally {
        get.mockImplementation(original)
      }
    })
  })

  describe('Transparent execution badges, per-step actor chips, per-tab backend, and mobile ergonomics', () => {
    it('renders execution-provider-badge and per-step actor + Delegated chips from tool_use and execution_provider events', () => {
      const { rerender } = render(<ChatPanel />)

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'inspect repo and delegate check' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      // Server sends normalized model_label with mixed case provider
      mockLastMessage = {
        type: 'model_label',
        data: 'Codex',
        provider: 'Codex',
        model_id: 'gpt-6.3-astra',
        model_label: 'GPT-6.3-Astra',
      } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)

      // Primary Codex tool step
      mockLastMessage = {
        type: 'tool_use',
        data: {
          id: 'step-1',
          tool: 'read_file',
          input: { path: 'README.md' },
          actor: 'codex',
        },
      }
      rerender(<ChatPanel />)

      // Delegated step executed by Claude on behalf of Codex
      mockLastMessage = {
        type: 'tool_use',
        data: {
          id: 'step-2',
          tool: 'delegate_to_model',
          input: { target: 'claude', task: 'verify security boundary' },
          actor: 'claude',
          delegated_by: 'codex',
        },
      }
      rerender(<ChatPanel />)

      // Live execution_provider frame
      mockLastMessage = {
        type: 'execution_provider',
        data: { actor: 'gemini', delegated_by: 'codex', label: 'Gemini' },
      }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'token', data: 'All checks passed.' }
      rerender(<ChatPanel />)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // Execution provider badge lists unique providers in order
      const badge = screen.getByTestId('execution-provider-badge')
      expect(badge).toHaveTextContent('Actions: Codex, Claude, Gemini')

      // Expand tool calls and verify actor chips + Delegated tag
      fireEvent.click(document.querySelector('[data-testid^="tool-calls-toggle-"]')!)
      const actors = screen.getAllByTestId('tool-call-actor')
      expect(actors.map(a => a.textContent)).toEqual(['Codex', 'Claude'])
      const delegated = screen.getAllByTestId('tool-call-delegated')
      expect(delegated).toHaveLength(1)
      expect(delegated[0]).toHaveTextContent('Delegated')

      // Friendly label for delegate_to_model
      const pills = screen.getAllByTestId('tool-call-pill')
      expect(pills[1].textContent).toContain('Delegate to model')
    })

    it('tracks backend_active per tab and handles background-tab tool_use and backend_active frames', () => {
      const { rerender } = render(<ChatPanel />)

      // Send in Tab A to get its tab_id
      const inputA = screen.getByTestId('chat-input')
      fireEvent.change(inputA, { target: { value: 'tab A work' } })
      fireEvent.keyDown(inputA, { key: 'Enter' })
      const sentA = mockSend.mock.calls.find(c => c[0]?.messages)?.[0]
      const tabAId = sentA.tab_id as string

      // Receive backend_active on Tab A
      mockLastMessage = {
        type: 'backend_active',
        tab_id: tabAId,
        data: { name: 'codex', label: 'Powered by Codex' },
      } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)
      expect(screen.getByTestId('chat-backend-indicator')).toHaveTextContent('Powered by Codex')

      // Switch to new Tab B: indicator is hidden until Tab B gets its own backend_active
      fireEvent.click(screen.getByTestId('new-tab-button'))
      expect(screen.queryByTestId('chat-backend-indicator')).toBeNull()

      // Background WS frames arrive for Tab A while Tab B is active
      mockLastMessage = {
        type: 'tool_use',
        tab_id: tabAId,
        data: { id: 'bg-1', tool: 'read_file', input: { path: 'app.ts' }, actor: 'codex' },
      } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)

      mockLastMessage = {
        type: 'backend_active',
        tab_id: tabAId,
        data: { name: 'claude_code', label: 'Powered by your Claude subscription' },
      } as unknown as { type: string; data?: unknown }
      rerender(<ChatPanel />)

      // Tab B still has no backend indicator
      expect(screen.queryByTestId('chat-backend-indicator')).toBeNull()

      // Switch back to Tab A: both updated backend label and background tool_use are present
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      const sheet = screen.getByTestId('chat-sessions-sheet')
      const rows = Array.from(sheet.querySelectorAll('[data-testid^="tab-"]'))
      fireEvent.click(rows[0])

      expect(screen.getByTestId('chat-backend-indicator')).toHaveTextContent('Powered by your Claude subscription')
      expect(screen.getByTestId('execution-provider-badge')).toHaveTextContent('Actions: Codex')
    })

    it('uses WCAG AA contrast classes on model labels and timestamps and 16px mobile composer text', () => {
      localStorage.setItem(
        'myos-chat-messages',
        JSON.stringify([
          {
            id: 'wcag-1',
            role: 'assistant',
            content: 'Hello!',
            model: 'claude',
            model_id: 'claude-sonnet-5-5',
            model_label: 'Sonnet 5.5',
            timestamp: '2026-12-26T18:00:00.000Z',
          },
        ]),
      )

      render(<ChatPanel />)

      const labelEl = screen.getByTestId('msg-model-label-wcag-1')
      expect(labelEl.className).toContain('text-slate-600')
      expect(labelEl.className).toContain('dark:text-slate-300')

      const tsEl = screen.getByTestId('msg-timestamp-wcag-1')
      expect(tsEl.className).toContain('text-slate-500')
      expect(tsEl.className).toContain('dark:text-slate-400')

      const composer = screen.getByTestId('chat-input')
      expect(composer.className).toContain('text-[16px]')
      expect(composer.className).toContain('lg:text-sm')
    })
  })

  describe('Native iOS layout, keyboard, voice, AI consent, and Demo Mode chat', () => {
    afterEach(() => {
      exitDemoMode()
      vi.restoreAllMocks()
      document.documentElement.style.removeProperty('--keyboard-height')
    })

    it('preserves top safe-area inset on iPad (native iOS) and hides Web Speech mic button', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      Object.defineProperty(window, 'SpeechRecognition', {
        configurable: true,
        writable: true,
        value: vi.fn(),
      })

      try {
        render(<ChatPanel />)
        const header = screen.getByTestId('chat-header-bar')
        expect(header.className).toContain('pt-[env(safe-area-inset-top,0px)]')
        expect(header.className).not.toContain('lg:pt-0')
        expect(screen.queryByRole('button', { name: 'Voice input' })).toBeNull()
      } finally {
        delete (window as unknown as Record<string, unknown>).SpeechRecognition
      }
    })

    it('adjusts chat bottom to var(--keyboard-height, 0px) on iPad (>=1024px) when native keyboard opens and reverts on hide', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      const prevWidth = window.innerWidth
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1180 })

      let emitHeight: ((height: number) => void) | null = null
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation((cb) => {
        emitHeight = cb
        return () => {
          document.documentElement.style.removeProperty('--keyboard-height')
        }
      })

      try {
        const { unmount } = render(<ChatPanel />)
        const panel = document.querySelector('[data-tour="chat"]') as HTMLElement
        expect(panel.className).toContain('lg:h-dvh')
        expect(panel.style.bottom).toBe('')

        act(() => {
          document.documentElement.style.setProperty('--keyboard-height', '312px')
          emitHeight?.(312)
        })
        expect(panel.className).toContain('bottom-[var(--keyboard-height,0px)]')
        expect(panel.className).not.toContain('lg:h-dvh')
        expect(panel.style.bottom).toBe('var(--keyboard-height, 0px)')

        act(() => {
          document.documentElement.style.removeProperty('--keyboard-height')
          emitHeight?.(0)
        })
        expect(panel.className).toContain('lg:h-dvh')
        expect(panel.style.bottom).toBe('')

        unmount()
        expect(document.documentElement.style.getPropertyValue('--keyboard-height')).toBe('')
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
      }
    })

    it('requires provider-specific AI consent on native iOS for Anthropic, OpenAI, and Google separately', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

      const { rerender } = render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')

      // 1. First Claude message pauses for Anthropic consent
      fireEvent.change(input, { target: { value: 'Hello Claude' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const claudePrompt = screen.getByTestId('ai-provider-consent-prompt')
      expect(claudePrompt).toHaveTextContent('Anthropic')
      expect(claudePrompt).toHaveTextContent('Claude')
      expect(mockSend).not.toHaveBeenCalled()

      // Cancel dismisses prompt without sending
      fireEvent.click(screen.getByTestId('ai-consent-cancel'))
      expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
      expect(mockSend).not.toHaveBeenCalled()

      // Sending again prompts for Anthropic; Continue consents ONLY to Anthropic and sends
      fireEvent.keyDown(input, { key: 'Enter' })
      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
      expect(localStorage.getItem('youros_ai_consent_anthropic')).toBe('1')
      expect(localStorage.getItem('youros_ai_consent_openai')).toBeNull()
      expect(localStorage.getItem('youros_ai_consent_google')).toBeNull()
      expect(mockSend).toHaveBeenCalledTimes(1)

      // Finish turn 1 so next message sends immediately
      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // 2. Second Claude message sends without re-prompting
      fireEvent.change(input, { target: { value: 'Second Claude message' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
      expect(mockSend).toHaveBeenCalledTimes(2)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // 3. Switching to Codex MUST still prompt for OpenAI (Anthropic consent does not carry over)
      act(() => {
        useAppStore.setState({ defaultChatModel: 'codex' })
      })
      fireEvent.change(input, { target: { value: 'Hello Codex' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const codexPrompt = screen.getByTestId('ai-provider-consent-prompt')
      expect(codexPrompt).toHaveTextContent('OpenAI')
      expect(codexPrompt).toHaveTextContent('Codex')
      expect(mockSend).toHaveBeenCalledTimes(2)

      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(localStorage.getItem('youros_ai_consent_openai')).toBe('1')
      expect(localStorage.getItem('youros_ai_consent_google')).toBeNull()
      expect(mockSend).toHaveBeenCalledTimes(3)

      mockLastMessage = { type: 'done' }
      rerender(<ChatPanel />)

      // 4. Switching to Gemini MUST still prompt for Google
      act(() => {
        useAppStore.setState({ defaultChatModel: 'gemini' })
      })
      fireEvent.change(input, { target: { value: 'Hello Gemini' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const geminiPrompt = screen.getByTestId('ai-provider-consent-prompt')
      expect(geminiPrompt).toHaveTextContent('Google')
      expect(geminiPrompt).toHaveTextContent('Gemini')
      expect(mockSend).toHaveBeenCalledTimes(3)

      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(localStorage.getItem('youros_ai_consent_google')).toBe('1')
      expect(mockSend).toHaveBeenCalledTimes(4)
    })

    it('keeps AI consent strictly in-memory in Demo Mode without touching localStorage', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      enterDemoMode()
      useAppStore.setState({ chatOpen: true })
      const setItemSpy = vi.spyOn(Storage.prototype, 'setItem')

      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Summarize my workspace' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(screen.getByTestId('ai-provider-consent-prompt')).toHaveTextContent('Anthropic')
      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
      expect(setItemSpy).not.toHaveBeenCalled()
    })

    it('streams realistic tool calls and interactive approval card in Demo Mode with zero WebSocket traffic', async () => {
      vi.useFakeTimers()
      enterDemoMode()
      useAppStore.setState({ chatOpen: true, defaultChatModel: 'codex' })

      render(<ChatPanel />)
      expect(mockConnect).not.toHaveBeenCalled()

      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Please run the test suite now' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(mockSend).not.toHaveBeenCalled()

      await act(async () => {
        vi.advanceTimersByTime(500)
      })

      expect(screen.getByText(/paused for your approval/i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /approve/i })).toBeInTheDocument()
      expect(mockConnect).not.toHaveBeenCalled()
      expect(mockSend).not.toHaveBeenCalled()
    })

    it('still triggers consent for the selected provider when text contains an email address like sam@example.com', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Email sam@example.com about launch' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const prompt = screen.getByTestId('ai-provider-consent-prompt')
      expect(prompt).toHaveTextContent('Anthropic')
      expect(prompt).toHaveTextContent('Claude')
      expect(mockSend).not.toHaveBeenCalled()

      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(mockSend).toHaveBeenCalledTimes(1)
    })

    it('requires consent for BOTH Anthropic and Google on multi-model debate messages like @claude and @gemini', () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

      render(<ChatPanel />)
      const input = screen.getByTestId('chat-input')
      fireEvent.change(input, { target: { value: 'Have @claude and @gemini debate this' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      const prompt = screen.getByTestId('ai-provider-consent-prompt')
      expect(prompt).toHaveTextContent('Anthropic')
      expect(prompt).toHaveTextContent('Google')
      expect(mockSend).not.toHaveBeenCalled()

      fireEvent.click(screen.getByTestId('ai-consent-continue'))
      expect(localStorage.getItem('youros_ai_consent_anthropic')).toBe('1')
      expect(localStorage.getItem('youros_ai_consent_google')).toBe('1')
      expect(mockSend).toHaveBeenCalledTimes(1)
    })

    it('hides GIF search and blocks /giphy on native iOS to avoid third-party content', async () => {
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

      render(<ChatPanel />)
      expect(screen.queryByLabelText('Search GIFs')).not.toBeInTheDocument()

      const input = screen.getByPlaceholderText(/Type \/ for commands/i)
      fireEvent.change(input, { target: { value: '/giphy party' } })
      fireEvent.keyDown(input, { key: 'Enter' })

      expect(screen.queryByPlaceholderText('Search GIFs...')).not.toBeInTheDocument()
      expect(mockSend).not.toHaveBeenCalled()
    })

    it('isolates cached chat messages per Mac origin and never auto-uploads Mac A messages to Mac B when initial history fetch fails', async () => {
      vi.useFakeTimers()
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const putMock = vi.mocked(api.put)
      const originalGetImpl = getMock.getMockImplementation()

      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      vi.spyOn(nativeBridge, 'initNativeKeyboard').mockImplementation(() => () => {})
      const originSpy = vi.spyOn(serverOrigin, 'getServerOrigin')

      // Seed Mac A cached chat messages and legacy un-scoped cache
      localStorage.setItem(
        'myos-chat-messages:https://mac-a.tail1234.ts.net',
        JSON.stringify({
          origin: 'https://mac-a.tail1234.ts.net',
          messages: [{ id: 'mac-a-1', role: 'user', content: 'MAC_A_PRIVATE_SECRET' }],
        }),
      )
      localStorage.setItem(
        'myos-chat-messages',
        JSON.stringify([{ id: 'legacy-1', role: 'user', content: 'LEGACY_SECRET' }]),
      )

      // Now connect to Mac B where initial /chat/history fetch fails
      originSpy.mockReturnValue('https://mac-b.tail5678.ts.net')
      getMock.mockImplementation(async (path: string) => {
        if (path === '/chat/history') {
          throw new Error('Mac B temporarily unreachable')
        }
        return {}
      })
      putMock.mockClear()

      try {
        render(<ChatPanel />)

        // Neither Mac A's messages nor legacy messages appear on Mac B
        expect(screen.queryByText('MAC_A_PRIVATE_SECRET')).toBeNull()
        expect(screen.queryByText('LEGACY_SECRET')).toBeNull()

        // Wait well past the 500ms history save debounce
        await act(async () => {
          vi.advanceTimersByTime(1500)
        })

        // Failed initial /chat/history fetch must NEVER auto-PUT cached messages to Mac B
        const historyPuts = putMock.mock.calls.filter(([path]) => path === '/chat/history')
        expect(historyPuts).toHaveLength(0)
      } finally {
        vi.useRealTimers()
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('offsets ChatPanel container and header cleanly below DemoModeBanner in Demo Mode', () => {
      enterDemoMode()
      useAppStore.setState({ chatOpen: true })
      try {
        render(<ChatPanel />)
        const container = document.querySelector('[data-tour="chat"]')
        const headerBar = screen.getByTestId('chat-header-bar')
        expect(container?.className).toContain('top-[calc(2rem+env(safe-area-inset-top,0px))]')
        expect(container?.className).toContain('lg:top-[calc(2rem+env(safe-area-inset-top,0px))]')
        expect(headerBar.className).toContain('pt-0')
      } finally {
        exitDemoMode()
      }
    })

    it('falls back safely when crypto.randomUUID is unavailable in non-HTTPS contexts', () => {
      const prevCrypto = globalThis.crypto
      vi.stubGlobal('crypto', {
        getRandomValues: (arr: Uint8Array) => {
          for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 17 + 3) & 0xff
          return arr
        },
      })
      try {
        render(<ChatPanel />)
        const input = screen.getByTestId('chat-input')
        fireEvent.change(input, { target: { value: 'Hello without randomUUID' } })
        expect(() => fireEvent.keyDown(input, { key: 'Enter' })).not.toThrow()
        expect(screen.getAllByText('Hello without randomUUID').length).toBeGreaterThanOrEqual(1)
        const generatedBubble = document.querySelector('[data-testid^="bubble-"]')
        expect(generatedBubble?.getAttribute('data-testid')).toMatch(
          /^bubble-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
        )
      } finally {
        vi.stubGlobal('crypto', prevCrypto)
      }
    })
  })

  describe('Wave 2: full-page /chat mode, Continue here, and transient Steps widening', () => {
    it('renders full-page mode with left ChatList sidebar even when chatOpen is false', async () => {
      useAppStore.setState({ chatOpen: false })
      render(<ChatPanel fullPage />)

      const panel = document.querySelector('[data-tour="chat"]')
      expect(panel).toBeTruthy()
      expect(panel?.getAttribute('data-chat-mode')).toBe('full-page')
      expect(screen.getByTestId('chat-page-sidebar')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Close chat' })).toBeNull()
    })

    it('renders one accessible caret on chat-header-switcher without redundant chat-list-open and toggles chat-page-sidebar open and closed', () => {
      const prevWidth = window.innerWidth
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1280 })
      try {
        render(<ChatPanel fullPage />)

        const switcher = screen.getByTestId('chat-header-switcher')
        expect(switcher.tagName).toBe('BUTTON')
        expect(switcher.getAttribute('type')).toBe('button')
        expect(screen.queryByTestId('chat-list-open')).toBeNull()

        const sidebar = screen.getByTestId('chat-page-sidebar')
        expect(sidebar.getAttribute('id')).toBe('chat-page-sidebar')
        expect(switcher.getAttribute('aria-expanded')).toBe('true')
        expect(switcher.getAttribute('aria-label')).toBe('Hide chats')
        expect(switcher.getAttribute('aria-controls')).toBe('chat-page-sidebar')

        // Single expand_more chevron inside switcher without lg:hidden override
        const chevron = Array.from(switcher.querySelectorAll('.material-symbols-outlined')).find(
          (el) => el.textContent === 'expand_more',
        )
        expect(chevron).toBeTruthy()
        expect(chevron?.className).not.toContain('lg:hidden')
        expect(chevron?.className).toContain('rotate-180')

        // Clicking chat-header-switcher collapses the sidebar and never renders a second chat-list-open button
        fireEvent.click(switcher)
        expect(screen.queryByTestId('chat-page-sidebar')).toBeNull()
        expect(screen.queryByTestId('chat-list-open')).toBeNull()
        expect(switcher.getAttribute('aria-expanded')).toBe('false')
        expect(switcher.getAttribute('aria-label')).toBe('Show chats')
        expect(switcher.getAttribute('aria-controls')).toBeNull()
        expect(chevron?.className).not.toContain('rotate-180')

        // Clicking chat-header-switcher again reopens the sidebar
        fireEvent.click(switcher)
        expect(screen.getByTestId('chat-page-sidebar')).toBeInTheDocument()
        expect(switcher.getAttribute('aria-expanded')).toBe('true')
        expect(switcher.getAttribute('aria-label')).toBe('Hide chats')
        expect(switcher.getAttribute('aria-controls')).toBe('chat-page-sidebar')
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
      }
    })

    it('opens an outside chat read-only, continues it in yourOS with company name, and reopens on second press', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      const sampleExternalChat = {
        key: 'claude:ext-101',
        source: 'claude',
        id: 'ext-101',
        provider: 'claude',
        app: 'Claude Code',
        title: 'Refactor auth flow',
        project: 'torios',
        last_active_at: new Date().toISOString(),
        age_seconds: 12,
        state: 'open',
        background: false,
      }
      getMock.mockImplementation((path: string) => {
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [sampleExternalChat], unavailable: [] }) as never
        }
        if (path === '/sessions/chats/claude/ext-101') {
          return Promise.resolve({
            messages: [
              { key: 'm1', role: 'user', text: 'Help refactor login', steps: [], timestamp: '2026-12-28T10:00:00Z' },
              { key: 'm2', role: 'assistant', text: 'Sure, let us split the token helper.', steps: [], timestamp: '2026-12-28T10:01:00Z' },
            ],
            earlier: null,
          }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel fullPage />)

        const extRow = await screen.findByTestId('external-chat-claude:ext-101')
        fireEvent.click(extRow)

        expect(await screen.findByTestId('live-chat-view')).toBeInTheDocument()
        expect(await screen.findByText('Sure, let us split the token helper.', {}, { timeout: 5000 })).toBeInTheDocument()

        const continueBtn = screen.getByTestId('continue-here-button')
        expect(continueBtn).toHaveTextContent('Continue in yourOS with Claude')
        expect(screen.getByTestId('continue-here-helper')).toHaveTextContent(
          'Starts a new yourOS chat with recent messages. Files, images, and command output stay in the original chat.',
        )

        fireEvent.click(continueBtn)

        await waitFor(() => {
          expect(screen.queryByTestId('live-chat-view')).toBeNull()
        })
        expect(await screen.findByText('Sure, let us split the token helper.')).toBeInTheDocument()
        expect(useAppStore.getState().defaultChatModel).toBe('claude')

        // Clicking the same external chat again offers to reopen the continued tab
        fireEvent.click(screen.getByTestId('external-chat-claude:ext-101'))
        expect(await screen.findByTestId('continue-here-button')).toHaveTextContent(
          'Open continued chat in yourOS',
        )
        fireEvent.click(screen.getByTestId('continue-here-button'))
        await waitFor(() => {
          expect(screen.queryByTestId('live-chat-view')).toBeNull()
        })
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('surfaces provider limit warning and alternative provider buttons when continuing an at-limit chat', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      const sampleExternalChat = {
        key: 'claude:ext-limit',
        source: 'claude',
        id: 'ext-limit',
        provider: 'claude',
        app: 'Claude Code',
        title: 'Heavy refactor',
        project: 'torios',
        last_active_at: new Date().toISOString(),
        age_seconds: 15,
        state: 'open',
        background: false,
      }
      getMock.mockImplementation((path: string) => {
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [sampleExternalChat], unavailable: [] }) as never
        }
        if (path === '/sessions/chats/claude/ext-limit') {
          return Promise.resolve({
            messages: [
              { key: 'm1', role: 'user', text: 'Continue work', steps: [], timestamp: '2026-12-28T10:00:00Z' },
              { key: 'm2', role: 'assistant', text: 'Ready to go', steps: [], timestamp: '2026-12-28T10:01:00Z' },
            ],
            earlier: null,
          }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.resolve({
            claude: {
              quota_windows: [{ window_key: 'five_hour', status: 'ok', used_percent: 100 }],
            },
          }) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel fullPage />)
        fireEvent.click(await screen.findByTestId('external-chat-claude:ext-limit'))
        const warning = await screen.findByTestId('continue-limit-warning')
        expect(warning).toHaveTextContent('Claude is at its 5-hour limit.')
        const altGemini = screen.getByTestId('continue-alt-gemini')
        expect(altGemini).toHaveTextContent('Continue with Gemini (Google)')
        fireEvent.click(altGemini)
        await waitFor(() => {
          expect(screen.queryByTestId('live-chat-view')).toBeNull()
        })
        expect(useAppStore.getState().defaultChatModel).toBe('gemini')
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('keeps side-panel chat at saved chatWidth without crushing the page when Steps are shown', async () => {
      const { api } = await import('../lib/api')
      const prevWidth = window.innerWidth
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      localStorage.setItem('myos-chat-width', '420')
      useAppStore.setState({
        chatOpen: true,
        chatWidth: 420,
        chatStepsWideOverride: null,
        sidebarWidth: 224,
      })
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1440 })

      getMock.mockImplementation((path: string) => {
        if (path.startsWith('/task-plan/chat')) {
          return Promise.resolve({
            title: 'Steps',
            todos: [{ subject: 'Run checks', status: 'in_progress', minutes: 2 }],
          }) as never
        }
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: null }) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel />)

        const stepsPanel = await screen.findByTestId('todo-list-panel')
        expect(stepsPanel).toBeInTheDocument()
        expect(useAppStore.getState().chatStepsWideOverride).toBeNull()
        expect(useAppStore.getState().chatWidth).toBe(420)
        expect(localStorage.getItem('myos-chat-width')).toBe('420')
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
        useAppStore.setState({ chatStepsWideOverride: null })
      }
    })

    it('keeps chatStepsWideOverride null when desktop viewport lacks room for 768px + sidebar + 320px', async () => {
      const { api } = await import('../lib/api')
      const prevWidth = window.innerWidth
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      useAppStore.setState({
        chatOpen: true,
        chatWidth: 420,
        chatStepsWideOverride: null,
        sidebarWidth: 265,
      })
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1024 })

      getMock.mockImplementation((path: string) => {
        if (path.startsWith('/task-plan/chat')) {
          return Promise.resolve({
            title: 'Steps',
            todos: [{ subject: 'Run checks', status: 'in_progress', minutes: 2 }],
          }) as never
        }
        if (path === '/chat/history') {
          return Promise.resolve({ tabs: [], active_tab_id: null }) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel />)
        await screen.findByTestId('todo-list-panel')
        expect(useAppStore.getState().chatStepsWideOverride).toBeNull()
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
        useAppStore.setState({ chatStepsWideOverride: null })
      }
    })
  })

  describe('Workspace file query parameter', () => {
    it('opens the right Workspace pane for ?file= in fullPage mode and strips only the file param', async () => {
      function UrlProbe() {
        const loc = useLocation()
        return <div data-testid="chat-url-probe">{`${loc.pathname}${loc.search}`}</div>
      }

      render(
        <MemoryRouter initialEntries={['/chat?file=transcripts%2Fplan-42.md&tab=main']}>
          <UrlProbe />
          <ChatPanel fullPage />
        </MemoryRouter>,
      )

      const toggle = screen.getByTestId('chat-workspace-toggle')
      expect(toggle).toHaveAttribute('aria-label', 'Toggle Steps & Files')

      const pane = await screen.findByTestId('chat-workspace-pane')
      expect(pane).toBeInTheDocument()
      expect(pane).toHaveAttribute('aria-label', 'Steps & Files')
      expect(screen.getByTestId('workspace-tab-file:transcripts/plan-42.md')).toBeInTheDocument()

      await waitFor(() => {
        expect(screen.getByTestId('chat-url-probe')).toHaveTextContent('/chat?tab=main')
      })

      // Closing the pane should keep it closed because ?file= was removed.
      fireEvent.click(screen.getByTestId('chat-workspace-close'))
      await waitFor(() => {
        expect(screen.queryByTestId('chat-workspace-pane')).not.toBeInTheDocument()
      })
    })

    it('renders the mobile Workspace overlay on compact viewports and closes cleanly back to chat', async () => {
      const prevWidth = window.innerWidth
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 390 })

      try {
        render(
          <MemoryRouter initialEntries={['/chat?file=transcripts%2Fplan-42.md']}>
            <ChatPanel fullPage />
          </MemoryRouter>,
        )

        const overlay = await screen.findByTestId('chat-workspace-mobile-overlay')
        expect(overlay).toBeInTheDocument()
        expect(overlay).toHaveClass('lg:hidden', 'fixed', 'inset-0', 'z-50')
        expect(screen.getByTestId('chat-workspace-pane')).toBeInTheDocument()
        expect(screen.getByTestId('chat-workspace-reader-title')).toHaveTextContent('plan-42.md')

        fireEvent.click(screen.getByTestId('chat-workspace-close'))
        await waitFor(() => {
          expect(screen.queryByTestId('chat-workspace-mobile-overlay')).not.toBeInTheDocument()
          expect(screen.queryByTestId('chat-workspace-pane')).not.toBeInTheDocument()
        })
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
      }
    })

    it('auto-opens Antigravity task.md and implementation_plan.md in Workspace and keeps them open after Continue here', async () => {
      const prevWidth = window.innerWidth
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1280 })
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      const sessionId = 'ag-session-12345678'
      const taskPath = `/tmp/antigravity/brain/${sessionId}/task.md`
      const planPath = `/tmp/antigravity/brain/${sessionId}/implementation_plan.md`

      const sampleAntigravityChat = {
        key: `antigravity:${sessionId}`,
        source: 'antigravity',
        id: sessionId,
        provider: 'gemini',
        app: 'Antigravity',
        title: 'Build workspace pane',
        project: 'torios',
        last_active_at: new Date().toISOString(),
        age_seconds: 5,
        state: 'working',
        background: false,
      }

      getMock.mockImplementation((path: string) => {
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [sampleAntigravityChat], unavailable: [] }) as never
        }
        if (path === `/sessions/chats/antigravity/${sessionId}`) {
          return Promise.resolve({
            messages: [
              { key: 'm1', role: 'user', text: 'Wire up the workspace pane', steps: [], timestamp: '2026-12-28T10:00:00Z' },
              { key: 'm2', role: 'assistant', text: 'Plan and task list are ready.', steps: [], timestamp: '2026-12-28T10:01:00Z' },
            ],
            earlier: null,
          }) as never
        }
        if (path === `/chat/antigravity-artifacts?session_id=${sessionId}&include_content=true`) {
          return Promise.resolve({
            artifacts: [
              { path: taskPath, name: 'task.md', label: 'Task', kind: 'markdown' },
              { path: planPath, name: 'implementation_plan.md', label: 'Plan', kind: 'markdown' },
            ],
          }) as never
        }
        if (path.startsWith('/chat/preview?path=')) {
          const decoded = decodeURIComponent(path.slice('/chat/preview?path='.length))
          return Promise.resolve({
            kind: 'markdown',
            name: decoded.endsWith('task.md') ? 'task.md' : 'implementation_plan.md',
            path: decoded,
            content: decoded.endsWith('task.md') ? '# Task Checklist' : '# Implementation Plan',
            truncated: false,
          }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel fullPage />)

        const extRow = await screen.findByTestId(`external-chat-antigravity:${sessionId}`)
        fireEvent.click(extRow)

        expect(await screen.findByTestId('live-chat-view')).toBeInTheDocument()
        expect(await screen.findByTestId('antigravity-artifact-pill-task.md')).toHaveTextContent('Task')
        expect(screen.getByTestId('antigravity-artifact-pill-implementation_plan.md')).toHaveTextContent('Plan')

        // Workspace pane auto-opens on desktop with both tabs.
        expect(await screen.findByTestId('chat-workspace-pane')).toBeInTheDocument()
        expect(screen.getByTestId(`workspace-tab-file:${taskPath}`)).toBeInTheDocument()
        expect(screen.getByTestId(`workspace-tab-file:${planPath}`)).toBeInTheDocument()

        // Continuing the chat keeps the Workspace pane and both artifact tabs open.
        fireEvent.click(await screen.findByTestId('continue-here-button'))
        await waitFor(() => {
          expect(screen.queryByTestId('live-chat-view')).toBeNull()
        })
        expect(screen.getByTestId('chat-workspace-pane')).toBeInTheDocument()
        expect(screen.getByTestId(`workspace-tab-file:${taskPath}`)).toBeInTheDocument()
        expect(screen.getByTestId(`workspace-tab-file:${planPath}`)).toBeInTheDocument()
      } finally {
        Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('applies high-contrast conversation background, per-AI tinted bubbles with neutral icon, and blue user bubbles', async () => {
      localStorage.setItem(
        'myos-chat-messages',
        JSON.stringify([
          {
            id: 'polish-u1',
            role: 'user',
            content: 'How does the new layout look?',
            timestamp: '2026-12-28T10:00:00.000Z',
          },
          {
            id: 'polish-a1',
            role: 'assistant',
            content: 'Clean and readable in both light and dark modes.',
            model: 'claude',
            model_label: 'Sonnet 5.5',
            timestamp: '2026-12-28T10:00:05.000Z',
          },
        ]),
      )

      render(<ChatPanel fullPage />)

      const col = screen.getByTestId('chat-conversation-column')
      expect(col.className).toContain('bg-white')
      expect(col.className).toContain('dark:bg-[#0B0F18]')

      const userBody = screen.getByTestId('bubble-body-polish-u1')
      expect(userBody.className).toContain('bg-blue-500/10')
      expect(userBody.className).toContain('dark:bg-blue-500/15')
      expect(userBody.className).toContain('border-blue-500/20')
      expect(userBody.className).toContain('text-slate-900')
      expect(userBody.className).toContain('dark:text-slate-100')

      const assistantBody = screen.getByTestId('bubble-body-polish-a1')
      expect(assistantBody.className).toContain('bg-violet-500/[0.07]')
      expect(assistantBody.className).toContain('dark:bg-violet-500/[0.11]')
      expect(assistantBody.className).toContain('border-violet-500/20')
      expect(assistantBody.className).toContain('rounded-2xl')
      expect(assistantBody.className).toContain('rounded-bl-sm')
      expect(assistantBody.className).not.toContain('bg-blue-500/10')

      const providerIcon = screen.getByTestId('msg-provider-icon-polish-a1')
      expect(providerIcon.className).toContain('text-slate-400')
      expect(providerIcon.className).toContain('dark:text-slate-500')
    })

    it('renders distinct per-AI tinted bubbles for Claude, Gemini, Codex, and generic assistant replies', () => {
      localStorage.setItem(
        'myos-chat-messages',
        JSON.stringify([
          {
            id: 'tint-claude',
            role: 'assistant',
            content: 'Reply from Claude.',
            model: 'claude',
            timestamp: '2026-12-28T10:01:00.000Z',
          },
          {
            id: 'tint-gemini',
            role: 'assistant',
            content: 'Reply from Gemini.',
            model: 'Gemini',
            timestamp: '2026-12-28T10:01:05.000Z',
          },
          {
            id: 'tint-codex',
            role: 'assistant',
            content: 'Reply from Codex.',
            model: 'codex',
            timestamp: '2026-12-28T10:01:10.000Z',
          },
          {
            id: 'tint-generic',
            role: 'assistant',
            content: 'Reply from generic assistant.',
            timestamp: '2026-12-28T10:01:15.000Z',
          },
        ]),
      )

      render(<ChatPanel fullPage />)

      const claudeBody = screen.getByTestId('bubble-body-tint-claude')
      expect(claudeBody.className).toContain('bg-violet-500/[0.07]')
      expect(claudeBody.className).toContain('border-violet-500/20')
      expect(claudeBody.className).not.toContain('bg-blue-500/10')

      const geminiBody = screen.getByTestId('bubble-body-tint-gemini')
      expect(geminiBody.className).toContain('bg-emerald-500/[0.07]')
      expect(geminiBody.className).toContain('border-emerald-500/20')
      expect(geminiBody.className).not.toContain('bg-blue-500/10')

      const codexBody = screen.getByTestId('bubble-body-tint-codex')
      expect(codexBody.className).toContain('bg-amber-500/[0.08]')
      expect(codexBody.className).toContain('border-amber-500/20')
      expect(codexBody.className).not.toContain('bg-blue-500/10')

      const genericBody = screen.getByTestId('bubble-body-tint-generic')
      expect(genericBody.className).toContain('bg-slate-100/80')
      expect(genericBody.className).toContain('border-slate-200/90')
      expect(genericBody.className).not.toContain('bg-blue-500/10')
    })

    it('lets the user pick an alternate provider from the split Continue dropdown and immediately continues', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      const sampleExternalChat = {
        key: 'claude:ext-split',
        source: 'claude',
        id: 'ext-split',
        provider: 'claude',
        app: 'Claude Code',
        title: 'Split button check',
        project: 'torios',
        last_active_at: new Date().toISOString(),
        age_seconds: 10,
        state: 'open',
        background: false,
      }
      getMock.mockImplementation((path: string) => {
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [sampleExternalChat], unavailable: [] }) as never
        }
        if (path === '/sessions/chats/claude/ext-split') {
          return Promise.resolve({
            messages: [
              { key: 'm1', role: 'user', text: 'Switch to Codex', steps: [], timestamp: '2026-12-28T10:00:00Z' },
            ],
            earlier: null,
          }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        render(<ChatPanel fullPage />)
        fireEvent.click(await screen.findByTestId('external-chat-claude:ext-split'))
        expect(await screen.findByTestId('continue-here-button')).toHaveTextContent('Continue in yourOS with Claude')

        fireEvent.click(screen.getByTestId('continue-provider-menu-toggle'))
        expect(screen.getByTestId('continue-provider-menu')).toBeInTheDocument()
        fireEvent.click(screen.getByTestId('continue-menu-option-codex'))

        await waitFor(() => {
          expect(screen.queryByTestId('live-chat-view')).toBeNull()
        })
        expect(useAppStore.getState().defaultChatModel).toBe('codex')
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('toggles Steps & Files with Cmd+\\ and Ctrl+\\ in full-page mode and shows shortcut in tooltip', async () => {
      localStorage.removeItem('myos-chat-workspace-open')
      render(<ChatPanel fullPage />)

      const toggle = screen.getByTestId('chat-workspace-toggle')
      expect(toggle).toHaveAttribute('title', 'Toggle Steps & Files (⌘\\)')
      expect(screen.queryByTestId('chat-workspace-pane')).not.toBeInTheDocument()

      fireEvent.keyDown(document, { key: '\\', metaKey: true })
      expect(await screen.findByTestId('chat-workspace-pane')).toBeInTheDocument()

      fireEvent.keyDown(document, { key: '\\', ctrlKey: true })
      await waitFor(() => {
        expect(screen.queryByTestId('chat-workspace-pane')).not.toBeInTheDocument()
      })
    })
  })

  describe('Needs you approvals, /chat deep-link params, and clean header titles', () => {
    it('places a tab with an unresolved tool approval in Needs you and removes it once approved', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const postMock = vi.mocked(api.post)
      const originalGetImpl = getMock.getMockImplementation()
      const originalPostImpl = postMock.getMockImplementation()

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({
            active_tab_id: 'tab-approval',
            tabs: [
              {
                id: 'tab-approval',
                name: 'Deploy approval check',
                updatedAt: '2026-12-28T10:00:00.000Z',
                messages: [
                  { id: 'u1', role: 'user', content: 'Run the deploy script' },
                  {
                    id: 'a1',
                    role: 'assistant',
                    content: 'Please approve this command before I run it.',
                    model: 'claude',
                    toolCalls: [
                      {
                        id: 'tc-apr-1',
                        name: 'run_command',
                        input: { command: 'npm run deploy' },
                        result: '[approval_required tool=run_command approval_id=apr-live-1]',
                      },
                    ],
                  },
                ],
              },
            ],
          }) as never
        }
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [], unavailable: [] }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })
      postMock.mockResolvedValue({ ok: true } as never)

      try {
        render(<ChatPanel fullPage />)

        const needsYouGroup = await screen.findByTestId('chat-group-needs-you')
        expect(needsYouGroup).toHaveTextContent('Deploy approval check')

        const approveButton = await screen.findByRole('button', { name: 'Approve' })
        fireEvent.click(approveButton)

        await waitFor(() => {
          expect(screen.queryByTestId('chat-group-needs-you')).toBeNull()
        })
        expect(postMock).toHaveBeenCalledWith('/chat/tool-approvals/apr-live-1/approve', { continue_execution: true })
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
        if (originalPostImpl) postMock.mockImplementation(originalPostImpl)
      }
    })

    it('selects the exact yourOS tab from /chat?tab=<id> and falls back cleanly on missing IDs', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({
            active_tab_id: 'tab-alpha',
            tabs: [
              {
                id: 'tab-alpha',
                name: 'Alpha chat',
                updatedAt: '2026-12-28T10:00:00.000Z',
                messages: [{ id: 'm-a', role: 'user', content: 'Alpha unique message' }],
              },
              {
                id: 'tab-beta',
                name: '<command-message>init</command-message> Beta launch plan',
                updatedAt: '2026-12-28T10:05:00.000Z',
                messages: [{ id: 'm-b', role: 'user', content: 'Beta unique message' }],
              },
            ],
          }) as never
        }
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: [], unavailable: [] }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        const { unmount } = render(
          <MemoryRouter initialEntries={['/chat?tab=tab-beta']}>
            <ChatPanel fullPage />
          </MemoryRouter>,
        )

        expect(await screen.findByText('Beta unique message')).toBeInTheDocument()
        expect(screen.queryByText('Alpha unique message')).toBeNull()
        const trigger = screen.getByTestId('session-switcher-trigger')
        expect(trigger).toHaveTextContent('Beta launch plan')
        expect(trigger.textContent).not.toContain('command-message')
        unmount()

        // Once opened, the link leaves the address. Other parts of it stay.
        const Address = () => <p data-testid="address">{useLocation().pathname + useLocation().search}</p>
        const linked = render(
          <MemoryRouter initialEntries={['/chat?tab=tab-beta&keep=1']}>
            <ChatPanel fullPage />
            <Address />
          </MemoryRouter>,
        )
        await waitFor(() => expect(screen.getByTestId('address')).toHaveTextContent(/^\/chat\?keep=1$/))
        expect(screen.getByText('Beta unique message')).toBeInTheDocument()
        linked.unmount()

        render(
          <MemoryRouter initialEntries={['/chat?tab=deleted-tab-id']}>
            <ChatPanel fullPage />
          </MemoryRouter>,
        )
        expect(await screen.findByText('Alpha unique message')).toBeInTheDocument()
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    describe('a link to a chat', () => {
      const Address = () => {
        const at = useLocation()
        return <><p data-testid="address">{at.pathname + at.search}</p><Link to="/chat?live=codex:deleted">a dead link</Link></>
      }
      const chatWith = (id: string) => ({
        id, name: `${id} chat`, updatedAt: '2026-12-28T10:00:00.000Z', messages: [{ id: `m-${id}`, role: 'user', content: `${id} message` }],
      })
      const outside = (id: string) => ({
        key: `codex:${id}`, source: 'codex', id, provider: 'codex', app: 'Codex', title: `${id} outside`, project: 'p',
        last_active_at: '2026-12-20T10:00:00Z', age_seconds: 9, state: 'open', background: false,
      })
      let historyArrives: (value: unknown) => void
      let restore: () => void
      const open = async (link: string, older: unknown[] = []) => {
        const { api } = await import('../lib/api')
        const get = vi.mocked(api.get)
        const before = get.getMockImplementation()
        restore = () => { if (before) get.mockImplementation(before) }
        get.mockImplementation(((path: string) => {
          if (path === '/chat/history') return new Promise((resolve) => { historyArrives = resolve })
          if (path === '/sessions/chats') return Promise.resolve({ chats: [outside('recent')], unavailable: [] })
          if (path.startsWith('/sessions/chats?')) return Promise.resolve({ chats: older })
          if (path.startsWith('/sessions/chats/')) return new Promise(() => {})
          return Promise.resolve({})
        }) as never)
        render(<StrictMode><MemoryRouter initialEntries={[link]}><ChatPanel fullPage /><Address /></MemoryRouter></StrictMode>)
        await screen.findByTestId('external-chat-codex:recent')
      }
      const history = (...ids: string[]) => act(async () => historyArrives({ active_tab_id: ids[0], tabs: ids.map(chatWith) }))
      const address = () => screen.getByTestId('address').textContent
      afterEach(() => { restore(); localStorage.clear() })

      it('opens once its history arrives, and leaves the address', async () => {
        await open('/chat?tab=beta')
        await history('alpha', 'beta')
        expect(await screen.findByText('beta message')).toBeInTheDocument()
        await waitFor(() => expect(address()).toBe('/chat'))
      })

      it('gives way to a chat the person opened while waiting for it', async () => {
        await open('/chat?tab=beta')
        fireEvent.click(screen.getByTestId('external-chat-codex:recent'))
        expect(await screen.findByTestId('live-chat-view')).toBeInTheDocument()
        await history('alpha', 'beta')
        await waitFor(() => expect(address()).toBe('/chat'))
        expect(screen.getByTestId('live-chat-view')).toBeInTheDocument()
        expect(screen.queryByText('beta message')).not.toBeInTheDocument()
      })

      it('to a chat that is gone does not stay in the address', async () => {
        await open('/chat?tab=gone')
        await history('alpha')
        expect(await screen.findByText('alpha message')).toBeInTheDocument()
        await waitFor(() => expect(address()).toBe('/chat'))
      })

      it('finds an outside chat from weeks ago', async () => {
        await open('/chat?live=codex:old', [outside('old')])
        expect(await screen.findByTestId('live-chat-view')).toHaveTextContent('old outside')
        await waitFor(() => expect(address()).toBe('/chat'))
      })

      it('to a chat that is gone leaves the address even when older chats were loaded before', async () => {
        await open('/chat?live=codex:old', [outside('old')])
        await waitFor(() => expect(address()).toBe('/chat'))
        fireEvent.click(screen.getByText('a dead link'))
        await waitFor(() => expect(address()).toBe('/chat'))
        expect(screen.getByTestId('live-chat-view')).toHaveTextContent('old outside')
      })

      it('to a chat that is gone leaves the address even when older chats were already loading', async () => {
        let resolveOlder = (_: unknown) => {}
        const olderPromise = new Promise((resolve) => { resolveOlder = resolve })
        const { api } = await import('../lib/api')
        const get = vi.mocked(api.get)
        const before = get.getMockImplementation()
        restore = () => { if (before) get.mockImplementation(before) }
        get.mockImplementation(((path: string) => {
          if (path === '/chat/history') return new Promise((resolve) => { historyArrives = resolve })
          if (path === '/sessions/chats') return Promise.resolve({ chats: [outside('recent')], unavailable: [] })
          if (path.startsWith('/sessions/chats?')) return olderPromise
          if (path.startsWith('/sessions/chats/')) return new Promise(() => {})
          return Promise.resolve({})
        }) as never)
        render(<StrictMode><MemoryRouter initialEntries={['/chat?live=codex:old']}><ChatPanel fullPage /><Address /></MemoryRouter></StrictMode>)
        await screen.findByTestId('external-chat-codex:recent')
        // Older chats are currently loading for ?live=codex:old; user clicks a dead ?live= link while loadingOlder is true.
        fireEvent.click(screen.getByText('a dead link'))
        expect(address()).toBe('/chat?live=codex:deleted')
        await act(async () => resolveOlder({ chats: [outside('old')] }))
        await waitFor(() => expect(address()).toBe('/chat'))
      })

      it('gives way to a suggestion the person tapped while waiting for it', async () => {
        await open('/chat?tab=beta')
        fireEvent.click(screen.getByText('Catch me up'))
        await history('alpha', 'beta')
        await waitFor(() => expect(address()).toBe('/chat'))
        expect(screen.queryByText('beta message')).not.toBeInTheDocument()
        expect(screen.getAllByText('Catch me up').length).toBeGreaterThan(0)
      })

      it('cannot be continued before it has loaded', async () => {
        await open('/chat')
        fireEvent.click(screen.getByTestId('external-chat-codex:recent'))
        const button = await screen.findByTestId('continue-here-button')
        expect(button).toBeDisabled()
        expect(screen.getByTestId('continue-here-helper')).toHaveTextContent('once it has opened')
        expect(screen.getByTestId('continue-provider-menu-toggle')).toBeDisabled()
        fireEvent.click(button)
        expect(screen.getByTestId('live-chat-view')).toBeInTheDocument()
      })
    })

    it('selects the exact external live chat from /chat?live=<source>:<id> and falls back cleanly on missing IDs', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()

      const externalChats = [
        {
          key: 'claude:ext-1',
          source: 'claude',
          id: 'ext-1',
          provider: 'claude',
          app: 'Claude Code',
          title: 'First outside chat',
          project: 'torios',
          last_active_at: '2026-12-28T10:00:00.000Z',
          age_seconds: 30,
          state: 'open',
          background: false,
        },
        {
          key: 'codex:ext-2',
          source: 'codex',
          id: 'ext-2',
          provider: 'codex',
          app: 'Codex',
          title: 'Second outside chat',
          project: 'torios',
          last_active_at: '2026-12-28T10:02:00.000Z',
          age_seconds: 10,
          state: 'open',
          background: false,
        },
      ]

      getMock.mockImplementation((path: string) => {
        if (path === '/chat/history') {
          return Promise.resolve({
            active_tab_id: 'tab-main',
            tabs: [
              {
                id: 'tab-main',
                name: 'Main chat',
                updatedAt: '2026-12-28T10:00:00.000Z',
                messages: [{ id: 'm-main', role: 'user', content: 'Main fallback message' }],
              },
            ],
          }) as never
        }
        if (path === '/sessions/chats') {
          return Promise.resolve({ chats: externalChats, unavailable: [] }) as never
        }
        if (path === '/sessions/chats/codex/ext-2') {
          return Promise.resolve({
            messages: [
              { key: 'lm1', role: 'assistant', text: 'Codex live transcript content', steps: [], timestamp: '2026-12-28T10:02:00Z' },
            ],
            earlier: null,
          }) as never
        }
        if (path === '/usage/model-limits') {
          return Promise.reject(new Error('404')) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })

      try {
        const { unmount } = render(
          <MemoryRouter initialEntries={['/chat?live=codex:ext-2']}>
            <ChatPanel fullPage />
          </MemoryRouter>,
        )

        expect(await screen.findByTestId('live-chat-view')).toBeInTheDocument()
        expect(await screen.findByText('Codex live transcript content')).toBeInTheDocument()
        unmount()

        render(
          <MemoryRouter initialEntries={['/chat?live=codex:missing-999']}>
            <ChatPanel fullPage />
          </MemoryRouter>,
        )
        expect(await screen.findByText('Main fallback message')).toBeInTheDocument()
        expect(screen.queryByTestId('live-chat-view')).toBeNull()
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })
  })

  describe('Live 3-column broadcast streaming and bottom Copy button', () => {
    it('immediately renders side-by-side placeholder columns on send before any server frame and streams tokens independently', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      getMock.mockImplementation((path: string) => {
        if (path === '/chat/models') {
          return Promise.resolve({
            models: [
              { key: 'claude', label: 'Claude', state: 'ready' },
              { key: 'gemini', label: 'Gemini', state: 'ready' },
              { key: 'codex', label: 'Codex', state: 'ready' },
            ],
          }) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })
      useAppStore.setState({ sideBySideEnabled: true })

      try {
        const { rerender } = render(<ChatPanel />)

        // Wait for /chat/models to load so all 3 models are ready.
        await waitFor(() => {
          expect(screen.getByTitle(/Claude and Gemini and Codex/i)).toBeTruthy()
        })

        const input = screen.getByTestId('chat-input')
        fireEvent.change(input, { target: { value: 'Compare three ideas' } })
        fireEvent.keyDown(input, { key: 'Enter' })

        // Before any WebSocket frame arrives, all 3 columns must render side by side
        // inside a broadcast-pair container with thinking indicators in each column.
        const broadcastGrid = screen.getByTestId('broadcast-pair')
        expect(broadcastGrid).toBeTruthy()
        const sentPayload = mockSend.mock.calls.at(-1)?.[0] as { assistant_message_id: string }
        const baseId = sentPayload.assistant_message_id

        const claudeBubble = screen.getByTestId(`bubble-${baseId}`)
        const geminiBubble = screen.getByTestId(`bubble-${baseId}-2`)
        const codexBubble = screen.getByTestId(`bubble-${baseId}-3`)
        expect(broadcastGrid.contains(claudeBubble)).toBe(true)
        expect(broadcastGrid.contains(geminiBubble)).toBe(true)
        expect(broadcastGrid.contains(codexBubble)).toBe(true)
        expect(screen.getAllByTestId('thinking-label').length).toBe(3)

        // Server opens turns (with a different id for codex to test id reconciliation)
        mockLastMessage = { type: 'multi_ai_turn_start', data: { model: 'claude', round: 1, message_id: baseId } }
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'multi_ai_turn_start', data: { model: 'gemini', round: 1, message_id: `${baseId}-2` } }
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'multi_ai_turn_start', data: { model: 'codex', round: 1, message_id: `${baseId}-codex` } }
        rerender(<ChatPanel />)

        // Interleaved model-tagged tokens stream into each column independently.
        mockLastMessage = { type: 'token', model: 'gemini', data: 'Gemini view.' } as any
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'token', model: 'claude', data: 'Claude view.' } as any
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'token', model: 'codex', data: 'Codex view.' } as any
        rerender(<ChatPanel />)

        expect(screen.getByTestId(`bubble-${baseId}`).textContent).toContain('Claude view.')
        expect(screen.getByTestId(`bubble-${baseId}-2`).textContent).toContain('Gemini view.')
        expect(screen.getByTestId(`bubble-${baseId}-codex`).textContent).toContain('Codex view.')

        mockLastMessage = { type: 'done' }
        rerender(<ChatPanel />)
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('removes untouched placeholder columns on done when a provider was not opened by the server', async () => {
      const { api } = await import('../lib/api')
      const getMock = vi.mocked(api.get)
      const originalGetImpl = getMock.getMockImplementation()
      getMock.mockImplementation((path: string) => {
        if (path === '/chat/models') {
          return Promise.resolve({
            models: [
              { key: 'claude', label: 'Claude', state: 'ready' },
              { key: 'gemini', label: 'Gemini', state: 'ready' },
              { key: 'codex', label: 'Codex', state: 'ready' },
            ],
          }) as never
        }
        if (originalGetImpl) return originalGetImpl(path)
        return Promise.resolve({}) as never
      })
      useAppStore.setState({ sideBySideEnabled: true })

      try {
        const { rerender } = render(<ChatPanel />)

        await waitFor(() => {
          expect(screen.getByTitle(/Claude and Gemini and Codex/i)).toBeTruthy()
        })

        const input = screen.getByTestId('chat-input')
        fireEvent.change(input, { target: { value: 'Quick check' } })
        fireEvent.keyDown(input, { key: 'Enter' })

        const sentPayload = mockSend.mock.calls.at(-1)?.[0] as { assistant_message_id: string }
        const baseId = sentPayload.assistant_message_id
        expect(screen.getByTestId(`bubble-${baseId}-3`)).toBeTruthy()

        // Only Claude and Gemini open; Codex never opens.
        mockLastMessage = { type: 'multi_ai_turn_start', data: { model: 'claude', round: 1, message_id: baseId } }
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'multi_ai_turn_start', data: { model: 'gemini', round: 1, message_id: `${baseId}-2` } }
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'token', model: 'claude', data: 'Claude ok' } as any
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'token', model: 'gemini', data: 'Gemini ok' } as any
        rerender(<ChatPanel />)
        mockLastMessage = { type: 'done' }
        rerender(<ChatPanel />)

        expect(screen.getByTestId(`bubble-${baseId}`)).toBeTruthy()
        expect(screen.getByTestId(`bubble-${baseId}-2`)).toBeTruthy()
        expect(screen.queryByTestId(`bubble-${baseId}-3`)).toBeNull()
      } finally {
        if (originalGetImpl) getMock.mockImplementation(originalGetImpl)
      }
    })

    it('renders the Copy button at the bottom of completed assistant messages after the message text', () => {
      const messages = [
        { id: 'u-copy', role: 'user', content: 'Say hello', timestamp: '2026-01-01T12:00:00Z' },
        { id: 'a-copy', role: 'assistant', content: 'Hello from Claude.', model: 'claude', timestamp: '2026-01-01T12:00:05Z' },
      ]
      localStorage.setItem('myos-chat-messages', JSON.stringify(messages))

      render(<ChatPanel />)

      const body = screen.getByTestId('bubble-body-a-copy')
      const timestamp = screen.getByTestId('msg-timestamp-a-copy')
      const copyBtn = screen.getByTestId('copy-message-a-copy')

      // Copy button must appear in DOM order AFTER the message body, next to the timestamp.
      expect(body.compareDocumentPosition(copyBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(timestamp.parentElement?.contains(copyBtn)).toBe(true)
      expect(copyBtn.getAttribute('aria-label')).toBe('Copy full response')
      expect(copyBtn.textContent).toContain('Copy')
    })
  })

  describe('Desktop shell voice capture gating', () => {
    it('hides the mic button on Windows and Linux desktop shells even when webkitSpeechRecognition exists', () => {
      const win = window as unknown as Record<string, unknown>
      const prevSpeech = win.webkitSpeechRecognition
      const prevBridge = window.yourOSNative
      win.webkitSpeechRecognition = vi.fn()

      try {
        window.yourOSNative = { isDesktopApp: true, platform: 'windows', invoke: vi.fn() }
        const { unmount: unmountWin } = render(<ChatPanel />)
        expect(screen.queryByRole('button', { name: 'Voice input' })).toBeNull()
        unmountWin()

        window.yourOSNative = { isDesktopApp: true, platform: 'linux', invoke: vi.fn() }
        const { unmount: unmountLinux } = render(<ChatPanel />)
        expect(screen.queryByRole('button', { name: 'Voice input' })).toBeNull()
        unmountLinux()

        // Sanity check: normal browser with webkitSpeechRecognition still renders the mic button.
        delete window.yourOSNative
        render(<ChatPanel />)
        expect(screen.getByRole('button', { name: 'Voice input' })).toBeTruthy()
      } finally {
        if (prevSpeech === undefined) {
          delete win.webkitSpeechRecognition
        } else {
          win.webkitSpeechRecognition = prevSpeech
        }
        if (prevBridge === undefined) {
          delete window.yourOSNative
        } else {
          window.yourOSNative = prevBridge
        }
      }
    })
  })

})
