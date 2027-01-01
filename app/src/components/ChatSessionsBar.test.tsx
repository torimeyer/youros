import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { ChatSessionsBar, type ChatSessionItem } from './ChatSessionsBar'

function makeSessions(): ChatSessionItem[] {
  return [
    {
      id: 'tab-1',
      name: 'New Chat',
      messageCount: 0,
      provider: 'claude',
      status: 'idle',
    },
    {
      id: 'tab-2',
      name: 'Plan weekend hike',
      messageCount: 6,
      provider: 'gemini',
      status: 'working',
    },
    {
      id: 'tab-3',
      name: 'Review budget spreadsheet',
      messageCount: 4,
      provider: 'codex',
      status: 'waiting',
      waitingForName: 'Plan weekend hike',
    },
    {
      id: 'tab-4',
      name: 'Deploy update to server',
      messageCount: 2,
      provider: 'claude',
      status: 'needs_approval',
    },
    {
      id: 'tab-archived',
      name: 'Old grocery list',
      archived: true,
      messageCount: 3,
      provider: 'claude',
      status: 'idle',
    },
  ]
}

describe('ChatSessionsBar', () => {
  it('maps untitled "New Chat" to "Chats" on the trigger to avoid doubled "New chat", shows active count badge, and triggers new chat', () => {
    const onNewSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={vi.fn()}
        onNewSession={onNewSession}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    const trigger = screen.getByTestId('session-switcher-trigger')
    expect(trigger).toHaveTextContent('Chats')
    expect(trigger).not.toHaveTextContent('New Chat')
    expect(trigger).not.toHaveTextContent('New chat')
    expect(screen.getByTestId('session-count-badge')).toHaveTextContent('4')
    expect(screen.queryByTestId('chat-sessions-sheet')).toBeNull()

    fireEvent.click(screen.getByTestId('new-tab-button'))
    expect(onNewSession).toHaveBeenCalledTimes(1)
  })

  it('hides the count badge when only one active session exists', () => {
    render(
      <ChatSessionsBar
        sessions={[
          {
            id: 'only-1',
            name: 'Solo chat',
            messageCount: 1,
            status: 'idle',
          },
        ]}
        activeSessionId="only-1"
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    expect(screen.getByTestId('session-switcher-trigger')).toHaveTextContent(
      'Solo chat',
    )
    expect(screen.queryByTestId('session-count-badge')).toBeNull()
  })

  it('opens the sheet, searches conversations, switches sessions, and closes on Escape', () => {
    const onSelectSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={onSelectSession}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    const sheet = screen.getByTestId('chat-sessions-sheet')
    expect(sheet).toBeInTheDocument()
    expect(sheet).toHaveTextContent('Chats')

    const search = screen.getByTestId('chat-list-search')
    fireEvent.change(search, { target: { value: 'budget' } })
    expect(screen.getByTestId('tab-tab-3')).toBeInTheDocument()
    expect(screen.queryByTestId('tab-tab-2')).toBeNull()

    fireEvent.change(search, { target: { value: 'no-such-thread' } })
    expect(sheet).toHaveTextContent('No matching chats')

    fireEvent.change(search, { target: { value: '' } })
    fireEvent.click(screen.getByTestId('tab-tab-2'))
    expect(onSelectSession).toHaveBeenCalledWith('tab-2')
    expect(screen.queryByTestId('chat-sessions-sheet')).toBeNull()

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.getByTestId('chat-sessions-sheet')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('chat-sessions-sheet')).toBeNull()
  })

  it('renders status labels for Working, Waiting for ..., Needs approval, and provider badges', () => {
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    const workingRow = screen.getByTestId('tab-tab-2')
    expect(workingRow).toHaveTextContent('Plan weekend hike')
    expect(workingRow).toHaveTextContent('Gemini')
    expect(workingRow).toHaveTextContent('Working')

    const waitingRow = screen.getByTestId('tab-tab-3')
    expect(waitingRow).toHaveTextContent('Codex')
    expect(waitingRow).toHaveTextContent('Waiting for Plan weekend hike')

    const approvalRow = screen.getByTestId('tab-tab-4')
    expect(approvalRow).toHaveTextContent('Claude')
    expect(approvalRow).toHaveTextContent('Needs approval')
  })

  it('supports inline rename with Enter to save and Escape to cancel', () => {
    const onRenameSession = vi.fn()
    const onSelectSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={onSelectSession}
        onNewSession={vi.fn()}
        onRenameSession={onRenameSession}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    // Escape cancels rename and keeps the sheet open
    fireEvent.click(screen.getByTestId('chat-row-menu-tab-2'))
    fireEvent.click(screen.getByTestId('rename-session-tab-2'))
    const cancelInput = screen.getByTestId('rename-input-tab-2')
    fireEvent.change(cancelInput, { target: { value: 'Discarded name' } })
    fireEvent.keyDown(cancelInput, { key: 'Escape' })
    expect(onRenameSession).not.toHaveBeenCalled()
    expect(screen.queryByTestId('rename-input-tab-2')).toBeNull()
    expect(screen.getByTestId('chat-sessions-sheet')).toBeInTheDocument()

    // Enter commits rename
    fireEvent.click(screen.getByTestId('chat-row-menu-tab-2'))
    fireEvent.click(screen.getByTestId('rename-session-tab-2'))
    const saveInput = screen.getByTestId('rename-input-tab-2')
    fireEvent.change(saveInput, { target: { value: 'Mountain trail plan' } })
    fireEvent.keyDown(saveInput, { key: 'Enter' })
    expect(onRenameSession).toHaveBeenCalledWith('tab-2', 'Mountain trail plan')
    expect(onSelectSession).not.toHaveBeenCalled()
  })

  it('renders Stop button only for working sessions when onStopSession is provided', () => {
    const onStopSession = vi.fn()
    const onSelectSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={onSelectSession}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onStopSession={onStopSession}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    const stopBtn = screen.getByTestId('stop-session-tab-2')
    expect(stopBtn).toBeInTheDocument()
    expect(screen.queryByTestId('stop-session-tab-1')).toBeNull()
    expect(screen.queryByTestId('stop-session-tab-3')).toBeNull()

    fireEvent.click(stopBtn)
    expect(onStopSession).toHaveBeenCalledWith('tab-2')
    expect(onSelectSession).not.toHaveBeenCalled()
  })

  it('archives an active session, expands archived conversations, and restores an archived session', () => {
    const onArchiveSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={onArchiveSession}
        onDeleteSession={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    fireEvent.click(screen.getByTestId('chat-row-menu-tab-2'))
    fireEvent.click(screen.getByTestId('archive-session-tab-2'))
    expect(onArchiveSession).toHaveBeenCalledWith('tab-2', true)

    expect(screen.queryByTestId('tab-tab-archived')).toBeNull()
    const toggleArchived = screen.getByTestId('toggle-archived-sessions')
    expect(toggleArchived).toHaveTextContent('View archived chats (1)')

    fireEvent.click(toggleArchived)
    const archivedRow = screen.getByTestId('tab-tab-archived')
    expect(archivedRow).toHaveTextContent('Old grocery list')

    fireEvent.click(within(archivedRow).getByTestId('chat-row-menu-tab-archived'))
    const restoreBtn = within(archivedRow).getByRole('menuitem', {
      name: /restore/i,
    })
    fireEvent.click(restoreBtn)
    expect(onArchiveSession).toHaveBeenCalledWith('tab-archived', false)
  })

  it('requires inline confirmation before deleting a session with messages, and deletes empty sessions immediately', () => {
    const onDeleteSession = vi.fn()
    render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-1"
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={onDeleteSession}
      />,
    )

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    // Session with messageCount === 0 deletes immediately
    fireEvent.click(screen.getByTestId('chat-row-menu-tab-1'))
    fireEvent.click(screen.getByTestId('close-tab-tab-1'))
    expect(onDeleteSession).toHaveBeenCalledWith('tab-1')
    expect(onDeleteSession).toHaveBeenCalledTimes(1)

    // Session with messageCount > 0 requires inline confirmation
    fireEvent.click(screen.getByTestId('chat-row-menu-tab-2'))
    fireEvent.click(screen.getByTestId('close-tab-tab-2'))
    expect(onDeleteSession).toHaveBeenCalledTimes(1)

    const confirmBtn = screen.getByTestId('confirm-delete-session-tab-2')
    expect(confirmBtn).toBeInTheDocument()

    // Cancel aborts delete
    fireEvent.click(screen.getByTestId('cancel-delete-session-tab-2'))
    expect(screen.queryByTestId('confirm-delete-session-tab-2')).toBeNull()
    expect(onDeleteSession).toHaveBeenCalledTimes(1)

    // Confirm triggers delete
    fireEvent.click(screen.getByTestId('chat-row-menu-tab-2'))
    fireEvent.click(screen.getByTestId('close-tab-tab-2'))
    fireEvent.click(screen.getByTestId('confirm-delete-session-tab-2'))
    expect(onDeleteSession).toHaveBeenCalledWith('tab-2')
    expect(onDeleteSession).toHaveBeenCalledTimes(2)
  })

  it('shows active-chat delete button on local sessions when deletable, hides it on external chats, and supports controlled open + headerExtra', () => {
    const onDeleteActiveSession = vi.fn()
    const onOpenChange = vi.fn()
    const { rerender } = render(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-2"
        canDeleteActiveSession
        onDeleteActiveSession={onDeleteActiveSession}
        open={false}
        onOpenChange={onOpenChange}
        headerExtra={<button type="button" data-testid="extra-sheet-action">Clear</button>}
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    const deleteBtn = screen.getByTestId('delete-active-chat-button')
    fireEvent.click(deleteBtn)
    expect(onDeleteActiveSession).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(onOpenChange).toHaveBeenCalledWith(true)

    rerender(
      <ChatSessionsBar
        sessions={makeSessions()}
        activeSessionId="tab-2"
        externalChats={[
          {
            key: 'claude:ext-1',
            source: 'claude',
            id: 'ext-1',
            provider: 'claude',
            app: 'Claude Code',
            title: 'External thread',
            project: 'torios',
            last_active_at: new Date().toISOString(),
            age_seconds: 5,
            state: 'open',
            background: false,
          },
        ]}
        selectedExternalChatId="claude:ext-1"
        hideBar
        canDeleteActiveSession
        onDeleteActiveSession={onDeleteActiveSession}
        open
        onOpenChange={onOpenChange}
        headerExtra={<button type="button" data-testid="extra-sheet-action">Clear</button>}
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onRenameSession={vi.fn()}
        onArchiveSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    )

    expect(screen.queryByTestId('tab-bar')).toBeNull()
    expect(screen.queryByTestId('delete-active-chat-button')).toBeNull()
    expect(screen.getByTestId('chat-sessions-sheet')).toBeInTheDocument()
    expect(screen.getByTestId('extra-sheet-action')).toBeInTheDocument()
  })
})
