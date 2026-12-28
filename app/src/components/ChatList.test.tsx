import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import ChatList, { formatDisplayTitle } from './ChatList'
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
      makeTab({ id: 'tab-yesterday', name: 'Yesterday retro', status: 'idle', lastUpdatedAt: '2026-12-27T15:00:00Z' }),
      makeTab({ id: 'tab-earlier', name: 'Last week chat', status: 'idle', lastUpdatedAt: '2026-12-20T10:00:00Z' }),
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
  it('groups yourOS and external chats into Working now, Today, Yesterday, and Earlier with counts and app labels', () => {
    renderList()

    const workingGroup = screen.getByTestId('chat-group-working')
    expect(workingGroup).toHaveTextContent('Working now · 2')
    expect(within(workingGroup).getByText('Live build')).toBeInTheDocument()
    expect(within(workingGroup).getByText('yourOS')).toBeInTheDocument()
    expect(within(workingGroup).getByText('Review PR')).toBeInTheDocument()
    expect(within(workingGroup).getByText('Codex')).toBeInTheDocument()

    // Needs you is omitted when no chat needs user approval
    expect(screen.queryByTestId('chat-group-needs-you')).not.toBeInTheDocument()

    const todayGroup = screen.getByTestId('chat-group-today')
    expect(within(todayGroup).getByText('Today notes')).toBeInTheDocument()
    expect(within(todayGroup).getByText('Design icon')).toBeInTheDocument()
    expect(within(todayGroup).getByText('Antigravity')).toBeInTheDocument()

    const yesterdayGroup = screen.getByTestId('chat-group-yesterday')
    expect(within(yesterdayGroup).getByText('Yesterday retro')).toBeInTheDocument()

    const earlierGroup = screen.getByTestId('chat-group-earlier')
    expect(within(earlierGroup).getByText('Last week chat')).toBeInTheDocument()
  })

  it('places needs_approval chats in Needs you and keeps queued waiting chats out of Needs you', () => {
    renderList({
      tabs: [
        makeTab({ id: 'tab-approval', name: 'Approve deploy', status: 'needs_approval', lastUpdatedAt: '2026-12-28T14:55:00Z' }),
        makeTab({ id: 'tab-queued', name: 'Queued follow-up', status: 'waiting', waitingForName: 'Live build', lastUpdatedAt: '2026-12-28T14:54:00Z' }),
      ],
      externalChats: [],
      activeTabId: 'tab-approval',
    })

    const needsYouGroup = screen.getByTestId('chat-group-needs-you')
    expect(needsYouGroup).toHaveTextContent('Needs you · 1')
    expect(within(needsYouGroup).getByText('Approve deploy')).toBeInTheDocument()
    expect(within(needsYouGroup).queryByText('Queued follow-up')).not.toBeInTheDocument()

    const workingGroup = screen.getByTestId('chat-group-working')
    expect(within(workingGroup).getByText('Queued follow-up')).toBeInTheDocument()
  })

  it('uses subtle column surface, borderless unselected rows, crisp blue selected state without checkmark, and mobile-safe hover actions', () => {
    renderList()

    const root = screen.getByTestId('chat-list')
    expect(root.className).toContain('bg-slate-50/90')
    expect(root.className).toContain('dark:bg-[#101522]')

    const selectedRow = screen.getByTestId('tab-tab-working')
    expect(selectedRow.className).toContain('border-l-2')
    expect(selectedRow.className).toContain('border-l-blue-600')
    expect(selectedRow.className).toContain('dark:border-l-[#60A5FA]')
    expect(selectedRow.className).toContain('bg-blue-500/10')
    expect(selectedRow.className).toContain('dark:bg-blue-500/15')
    expect(within(selectedRow).queryByText('check')).not.toBeInTheDocument()

    const unselectedRow = screen.getByTestId('tab-tab-today')
    expect(unselectedRow.className).toContain('border-l-transparent')
    expect(unselectedRow.className).toContain('bg-transparent')
    expect(unselectedRow.className).toContain('hover:bg-slate-200/50')
    expect(unselectedRow.className).toContain('dark:hover:bg-white/[0.04]')

    // Actions stay visible on mobile and reveal on hover/focus on desktop
    const renameBtn = within(unselectedRow).getByTestId('rename-session-tab-today')
    expect(renameBtn.parentElement?.className).toContain('opacity-100')
    expect(renameBtn.parentElement?.className).toContain('md:opacity-0')
    expect(renameBtn.parentElement?.className).toContain('md:group-hover:opacity-100')
    expect(renameBtn.parentElement?.className).toContain('md:group-focus-within:opacity-100')
  })

  it('strips raw XML/system tags, Claude Code pasted/command tags, markdown prefixes, and excess whitespace from chat titles', () => {
    expect(
      formatDisplayTitle('<USER_REQUEST>\n### Fix   sidebar\n</USER_REQUEST>'),
    ).toBe('Fix sidebar')
    expect(
      formatDisplayTitle('<CONTEXT_SUMMARY>Notes</CONTEXT_SUMMARY> <ADDITIONAL_METADATA>v1</ADDITIONAL_METADATA>'),
    ).toBe('Notes v1')
    expect(
      formatDisplayTitle('[Pasted text #1 +42 lines] > - Clean up chat list'),
    ).toBe('Clean up chat list')
    expect(
      formatDisplayTitle(
        '<ide_opened_file>Opened foo.ts</ide_opened_file><system-reminder>Secret</system-reminder><command-message>cmd</command-message><command-name>/run</command-name><local-command-stdout>ok</local-command-stdout> ** Ship polish',
      ),
    ).toBe('Ship polish')

    renderList({
      tabs: [
        makeTab({
          id: 'tab-raw',
          name: '<USER_REQUEST>\n> ## Clean title\n</USER_REQUEST>',
          lastUpdatedAt: '2026-12-28T12:00:00Z',
        }),
      ],
      externalChats: [
        makeExternal({
          id: 'ext-raw',
          title: '<ide_opened_file>foo.ts</ide_opened_file> [Pasted text #2 +8 lines] External clean title',
          last_active_at: '2026-12-28T12:30:00Z',
        }),
      ],
    })

    expect(screen.getByText('Clean title')).toBeInTheDocument()
    expect(screen.getByText('External clean title')).toBeInTheDocument()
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

  it('uses unified Cyan working-live dots and motion-reduce classes for Working now group and rows', () => {
    renderList()

    const workingGroup = screen.getByTestId('chat-group-working')
    const groupDot = workingGroup.querySelector('h3 span[aria-hidden="true"]')
    expect(groupDot?.className).toContain('bg-cyan-500')
    expect(groupDot?.className).toContain('dark:bg-[#22D3EE]')
    expect(groupDot?.className).toContain('motion-reduce:animate-none')

    const workingRow = screen.getByTestId('tab-tab-working')
    const rowDot = workingRow.querySelector('span[aria-hidden="true"]')
    expect(rowDot?.className).toContain('bg-cyan-500')
    expect(rowDot?.className).toContain('dark:bg-[#22D3EE]')
    expect(rowDot?.className).toContain('motion-reduce:animate-none')

    const externalWorkingRow = screen.getByTestId('external-chat-codex:ext-working')
    const extDot = externalWorkingRow.querySelector('span[aria-hidden="true"]')
    expect(extDot?.className).toContain('bg-cyan-500')
    expect(extDot?.className).toContain('dark:bg-[#22D3EE]')
    expect(extDot?.className).toContain('motion-reduce:animate-none')
  })
})
