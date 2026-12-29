/**
 * In-app approval UI for risky chat tools (run_command, send_email).
 *
 * The backend replies to a risky tool call with a preview containing
 * `[approval_required tool=<name> approval_id=<id>]`. ChatPanel must show the
 * exact command or email with Approve and Deny buttons (never a native
 * browser dialog) and call the approval endpoint. The server runs the action
 * once, and the chat carries on by itself with the result.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

const { mockPost } = vi.hoisted(() => ({ mockPost: vi.fn() }))

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: mockPost,
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

const { mockApiFetch } = vi.hoisted(() => ({ mockApiFetch: vi.fn() }))
vi.mock('../lib/remoteCsrf', async (original) => ({
  ...(await original<typeof import('../lib/remoteCsrf')>()),
  apiFetch: mockApiFetch,
}))

const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

/** The record the server hands to one device after an action finishes. */
function finished(extra: Record<string, unknown> = {}) {
  return {
    approval_id: 'abc123', chat_id: null, tool: 'run_command', summary: 'Run command: rm -rf build',
    purpose: 'Clear the old build', status: 'completed', succeeded: true, execution_result: 'Exit code: 0', ...extra,
  }
}

vi.mock('./MemoryPill', () => ({ default: () => null }))

Element.prototype.scrollIntoView = vi.fn()

const mockConnect = vi.fn()
const mockSend = vi.fn()
let mockLastMessage: { type: string; data?: unknown } | null = null

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockConnect,
    send: mockSend,
    get lastMessage() {
      return mockLastMessage
    },
    isConnected: true,
  }),
}))

let uuidCounter = 0
vi.stubGlobal('crypto', { randomUUID: () => `test-uuid-${++uuidCounter}` })

function previewFor(tool: string, id: string): string {
  return (
    'Approval required before running shell command: `rm -rf build`\n' +
    `approval_id: ${id}\n` +
    `[approval_required tool=${tool} approval_id=${id}]\n` +
    'Project folder: ~/claude/my-app\n' +
    'The app is showing the user an Approve button for this exact action.'
  )
}

function runTurn(
  rerender: (ui: React.ReactElement) => void,
  tool: string,
  input: Record<string, unknown>,
  approvalId: string,
) {
  const box = screen.getByTestId('chat-input')
  fireEvent.change(box, { target: { value: 'do the thing' } })
  fireEvent.keyDown(box, { key: 'Enter' })
  mockLastMessage = { type: 'token', data: 'Asking for approval.' }
  rerender(<ChatPanel />)
  mockLastMessage = { type: 'tool_use', data: { tool, id: 'tu_1', input } }
  rerender(<ChatPanel />)
  mockLastMessage = { type: 'tool_result', data: { id: 'tu_1', result: previewFor(tool, approvalId) } }
  rerender(<ChatPanel />)
  mockLastMessage = { type: 'done' }
  rerender(<ChatPanel />)
}

describe('ChatPanel tool approval card', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPost.mockResolvedValue({ ok: true, status: 'completed', succeeded: true })
    mockApiFetch.mockImplementation(async (url: string) =>
      url.endsWith('/follow-up') ? reply(finished()) : reply({}, 404))
    uuidCounter = 0
    mockLastMessage = null
    localStorage.clear()
    useAppStore.setState({ chatOpen: true, chatWidth: 380, isResizing: false, defaultChatModel: 'claude' })
  })

  it('shows the command with Approve and Deny buttons, outside the collapsed tool list', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'rm -rf build' }, 'abc123')

    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('rm -rf build')
    expect(screen.getByTestId('approval-folder')).toHaveTextContent('In ~/claude/my-app')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeTruthy()
  })

  it('shows the recipient, subject and body for an email', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(
      rerender,
      'send_email',
      { to: 'sam@example.com', subject: 'Lunch', body: 'Noon works for me.' },
      'mail1',
    )
    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('Send this email?')
    expect(card.textContent).toContain('sam@example.com')
    expect(card.textContent).toContain('Lunch')
    expect(card.textContent).toContain('Noon works for me.')
  })

  it('shows delete_emails query, count, and permanent warning when permanent is true', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(
      rerender,
      'delete_emails',
      { query: 'from:spam@example.com', message_ids: ['m1', 'm2'], permanent: true },
      'del1',
    )
    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('Delete these emails?')
    expect(card.textContent).toContain('from:spam@example.com')
    expect(card.textContent).toContain('2')
    expect(card.textContent?.toLowerCase()).toContain('permanent')
  })

  it('shows file path for write_file and edit_file approvals', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(
      rerender,
      'write_file',
      { path: 'src/config.ts', content: 'export const x = 1' },
      'wf1',
    )
    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('Save changes to this file?')
    expect(card.textContent).toContain('src/config.ts')
  })

  it('shows commit message for git_commit approvals', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(
      rerender,
      'git_commit',
      { message: 'Fix build polling loop' },
      'gc1',
    )
    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('Create this git commit?')
    expect(card.textContent).toContain('Fix build polling loop')
  })

  it('shows command or fallback JSON for chat_monitor approvals', () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(
      rerender,
      'chat_monitor',
      { action: 'watch', channel: 'general' },
      'cm1',
    )
    const card = screen.getByTestId('tool-approval-card')
    expect(card.textContent).toContain('Run this command?')
    expect(card.textContent).toContain('"channel":"general"')
  })

  it('Approve runs it on the computer once, then the chat carries on with the result', async () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'rm -rf build' }, 'abc123')
    mockSend.mockClear()

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1))
    expect(mockPost).toHaveBeenCalledWith('/chat/tool-approvals/abc123/approve', { continue_execution: true })
    const payload = mockSend.mock.calls[0][0] as { messages: { role: string; content: string }[] }
    const last = payload.messages[payload.messages.length - 1]
    expect(last.role).toBe('user')
    expect(last.content).toContain('already run once')
    expect(last.content).toContain('Exit code: 0')
    expect(last.content).not.toContain('approval_id=')
    // What the command printed is fenced off from what the person says.
    expect(last.content).toMatch(/<(output-\S+)>\nExit code: 0\n<\/\1>/)
    expect(mockSend.mock.calls[0][0]).toMatchObject({ follow_up_of: 'abc123' })
    // The person sees one short line, not the message written for the assistant.
    expect(screen.getByTestId('chat-note')).toHaveTextContent('Approved: Clear the old build')
    expect(screen.queryByText(/already run once/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(screen.getByTestId('tool-approval-card')).toHaveTextContent('Done.')
  })

  it('says plainly when an approved action failed, and tells the assistant', async () => {
    const error = "'App.xcworkspace' does not exist."
    mockPost.mockResolvedValue({ ok: true, status: 'failed', succeeded: false, execution_error: error })
    mockApiFetch.mockImplementation(async (url: string) => url.endsWith('/follow-up')
      ? reply(finished({ status: 'failed', succeeded: false, execution_error: error }))
      : reply({}, 404))
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'build' }, 'abc123')
    mockSend.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('tool-approval-card')).toHaveTextContent(`That didn't work. ${error}`)
    expect(screen.getByTestId('chat-note')).toHaveTextContent("Approved, but it didn't work")
    const { messages } = mockSend.mock.calls[0][0] as { messages: { content: string }[] }
    expect(messages[messages.length - 1].content).toContain('Result: it failed.')
    expect(messages[messages.length - 1].content).toContain(error)
  })

  it('carries on when the chat opens, if the action finished while it was closed', async () => {
    let waiting = ['abc123']
    mockApiFetch.mockImplementation(async (url: string) => {
      if (url.includes('/follow-ups?chat_id=')) return reply({ approval_ids: waiting })
      if (url.endsWith('/follow-up')) {
        waiting = []
        return reply(finished())
      }
      return reply({}, 404)
    })
    render(<ChatPanel />)
    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1))
    expect(mockSend.mock.calls[0][0]).toMatchObject({ follow_up_of: 'abc123' })
    expect(screen.getByTestId('chat-note')).toHaveTextContent('Approved: Clear the old build')
  })

  it('does not take a result while a reply is running, then carries on after it', async () => {
    const { rerender } = render(<ChatPanel />)
    const box = screen.getByTestId('chat-input')
    fireEvent.change(box, { target: { value: 'hello' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    mockSend.mockClear()
    window.dispatchEvent(new CustomEvent('youros:approval-finished', { detail: 'abc123' }))
    await new Promise((r) => setTimeout(r, 20))
    expect(mockApiFetch.mock.calls.some(([url]) => String(url).endsWith('/follow-up'))).toBe(false)

    mockLastMessage = { type: 'token', data: 'Hi.' }
    rerender(<ChatPanel />)
    mockLastMessage = { type: 'done' }
    rerender(<ChatPanel />)
    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1))
    expect(mockSend.mock.calls[0][0]).toMatchObject({ follow_up_of: 'abc123' })
  })

  it('offers Stop while an approved action is running', async () => {
    mockPost.mockResolvedValue({ ok: true, status: 'executing' })
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'make' }, 'abc123')
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    fireEvent.click(await within(screen.getByTestId('tool-approval-card')).findByRole('button', { name: 'Stop' }))
    expect(mockApiFetch).toHaveBeenCalledWith('/api/chat/tool-approvals/abc123/stop', expect.objectContaining({ method: 'POST' }))
  })

  it('stays quiet when another device already carried the chat on', async () => {
    mockApiFetch.mockResolvedValue(reply({ detail: 'already reported' }, 409))
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'rm -rf build' }, 'abc123')
    mockSend.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(screen.getByTestId('tool-approval-card')).toHaveTextContent('Done.'))
    expect(mockSend).not.toHaveBeenCalled()
  })

  it('Deny calls the deny endpoint and tells the model not to run it', async () => {
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'rm -rf build' }, 'abc123')
    mockSend.mockClear()

    fireEvent.click(screen.getByRole('button', { name: 'Deny' }))

    await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1))
    expect(mockPost).toHaveBeenCalledWith('/chat/tool-approvals/abc123/deny')
    const payload = mockSend.mock.calls[0][0] as { messages: { role: string; content: string }[] }
    const last = payload.messages[payload.messages.length - 1]
    expect(last.content.toLowerCase()).toContain('do not run')
    expect(last.content).not.toContain('approval_id=abc123')
    expect(screen.getByTestId('tool-approval-card').textContent).toContain('Denied')
  })

  it('shows an error and sends nothing when the approval has expired', async () => {
    mockPost.mockRejectedValue(new Error('That approval request has expired or does not exist.'))
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'rm -rf build' }, 'abc123')
    mockSend.mockClear()

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))

    await waitFor(() =>
      expect(screen.getByTestId('tool-approval-card').textContent).toContain('expired'),
    )
    expect(mockSend).not.toHaveBeenCalled()
  })

  it('does not use native browser dialogs', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    const alertSpy = vi.spyOn(window, 'alert')
    const { rerender } = render(<ChatPanel />)
    runTurn(rerender, 'run_command', { command: 'ls' }, 'x1')
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(mockPost).toHaveBeenCalled())
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('shows no card for ordinary tool results', () => {
    const { rerender } = render(<ChatPanel />)
    const box = screen.getByTestId('chat-input')
    fireEvent.change(box, { target: { value: 'hi' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    mockLastMessage = { type: 'tool_use', data: { tool: 'read_file', id: 'tu_2', input: { path: '/a' } } }
    rerender(<ChatPanel />)
    mockLastMessage = { type: 'tool_result', data: { id: 'tu_2', result: 'ok' } }
    rerender(<ChatPanel />)
    expect(screen.queryByTestId('tool-approval-card')).toBeNull()
  })
})
