import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import ChatList from './ChatList'
import type { ChatSessionItem } from './ChatSessionsBar'
import type { LiveChat } from '../lib/liveChats'

const NOW = new Date('2026-12-28T15:00:00Z')

const makeTab = (over: Partial<ChatSessionItem> = {}): ChatSessionItem => ({
  id: 'tab-1',
  name: 'Plan the release',
  messageCount: 4,
  lastUpdatedAt: '2026-12-28T14:30:00Z',
  provider: 'claude',
  status: 'idle',
  ...over,
})

const makeExternal = (over: Partial<LiveChat> = {}): LiveChat => ({
  key: `${over.source ?? 'claude'}:${over.id ?? 'ext-1'}`,
  source: 'claude',
  id: 'ext-1',
  provider: 'claude',
  app: 'Claude Code',
  title: 'Fix login bug',
  project: 'torios',
  last_active_at: '2026-12-28T14:55:00Z',
  age_seconds: 300,
  state: 'open',
  background: false,
  ...over,
})

function renderList(overrides: Partial<React.ComponentProps<typeof ChatList>> = {}) {
  const props: React.ComponentProps<typeof ChatList> = {
    tabs: [
      makeTab({ id: 'tab-working', name: 'Live build', status: 'working', lastUpdatedAt: '2026-12-28T14:59:00Z' }),
      makeTab({ id: 'tab-today', name: 'Today notes', status: 'idle', lastUpdatedAt: '2026-12-28T10:00:00Z' }),
      makeTab({ id: 'tab-older', name: 'Last week chat', status: 'idle', lastUpdatedAt: '2026-12-20T10:00:00Z' }),
    ],
    activeTabId: 'tab-working',
    externalChats: [
      makeExternal({ id: 'ext-working', source: 'codex', provider: 'codex', app: 'Codex', title: 'Review PR', state: 'working', last_active_at: '2026-12-28T14:58:00Z' }),
      makeExternal({ id: 'ext-today', source: 'antigravity', provider: 'gemini', app: 'Antigravity', title: 'Design icon', state: 'open', last_active_at: '2026-12-28T11:00:00Z' }),
      makeExternal({ id: 'ext-bg', source: 'gemini-cli', provider: 'gemini', app: 'Gemini CLI', title: 'Auto index job', state: 'earlier', background: true, last_active_at: '2026-12-28T09:00:00Z' }),
    ],
    onSelectTab: vi.fn(),
    onSelectExternalChat: vi.fn(),
    onNewChat: vi.fn(),
    onRenameTab: vi.fn(),
    onStopTab: vi.fn(),
    onArchiveTab: vi.fn(),
    onDeleteTab: vi.fn(),
    now: NOW,
    ...overrides,
  }
  return {
    props,
    ...render(
      <MemoryRouter>
        <ChatList {...props} />
      </MemoryRouter>,
    ),
  }
}

describe('ChatList', () => {
  it('groups yourOS and external chats into Working now, Today, and Older with app labels', () => {
    renderList()

    const workingGroup = screen.getByTestId('chat-group-working')
    expect(within(workingGroup).getByText('Live build')).toBeInTheDocument()
    expect(within(workingGroup).getByText('yourOS')).toBeInTheDocument()
    expect(within(workingGroup).getByText('Review PR')).toBeInTheDocument()
    expect(within(workingGroup).getByText('Codex')).toBeInTheDocument()

    const todayGroup = screen.getByTestId('chat-group-today')
    expect(within(todayGroup).getByText('Today notes')).toBeInTheDocument()
    expect(within(todayGroup).getByText('Design icon')).toBeInTheDocument()
    expect(within(todayGroup).getByText('Antigravity')).toBeInTheDocument()

    const olderGroup = screen.getByTestId('chat-group-older')
    expect(within(olderGroup).getByText('Last week chat')).toBeInTheDocument()
  })

  it('folds background chats under a single collapsible row', () => {
    renderList()
    expect(screen.queryByText('Auto index job')).not.toBeInTheDocument()

    const toggle = screen.getByTestId('toggle-background-chats')
    expect(toggle).toHaveTextContent('Background chats (1)')
    fireEvent.click(toggle)
    expect(screen.getByText('Auto index job')).toBeInTheDocument()
    expect(screen.getByText('Gemini CLI')).toBeInTheDocument()
  })

  it('uses mobile-safe text-base lg:text-sm on search input and filters both yourOS and external chats', () => {
    renderList()
    const input = screen.getByTestId('chat-list-search')
    expect(input.className).toContain('text-base')
    expect(input.className).toContain('lg:text-sm')

    fireEvent.change(input, { target: { value: 'Design' } })
    expect(screen.getByText('Design icon')).toBeInTheDocument()
    expect(screen.queryByText('Live build')).not.toBeInTheDocument()

    fireEvent.change(input, { target: { value: 'Last week' } })
    expect(screen.getByText('Last week chat')).toBeInTheDocument()
    expect(screen.queryByText('Design icon')).not.toBeInTheDocument()
  })

  it('keeps rename, archive, stop, and delete actions for yourOS chats only', () => {
    const { props } = renderList()

    // yourOS working tab has stop, rename, archive, delete
    const workingTab = screen.getByTestId('tab-tab-working')
    expect(within(workingTab).getByTestId('stop-session-tab-working')).toBeInTheDocument()
    expect(within(workingTab).getByTestId('rename-session-tab-working')).toBeInTheDocument()
    expect(within(workingTab).getByTestId('archive-session-tab-working')).toBeInTheDocument()
    expect(within(workingTab).getByTestId('close-tab-tab-working')).toBeInTheDocument()

    // External chat has none of those action buttons
    const externalRow = screen.getByTestId('external-chat-codex:ext-working')
    expect(within(externalRow).queryByLabelText(/Rename/i)).not.toBeInTheDocument()
    expect(within(externalRow).queryByLabelText(/Archive/i)).not.toBeInTheDocument()
    expect(within(externalRow).queryByLabelText(/Delete/i)).not.toBeInTheDocument()

    fireEvent.click(externalRow)
    expect(props.onSelectExternalChat).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'codex:ext-working' }),
    )
  })

  it('links Search older chats to /transcripts and keeps New chat touch target', () => {
    const { props } = renderList()
    const olderLink = screen.getByTestId('search-older-chats-link')
    expect(olderLink).toHaveTextContent('Search older chats')
    expect(olderLink).toHaveAttribute('href', '/transcripts')

    const newBtn = screen.getByTestId('chat-list-new-button')
    expect(newBtn.className).toContain('min-h-[44px]')
    fireEvent.click(newBtn)
    expect(props.onNewChat).toHaveBeenCalledTimes(1)
  })
})
