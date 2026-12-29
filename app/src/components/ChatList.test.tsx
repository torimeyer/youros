import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import ChatList, { formatDisplayTitle } from './ChatList'
import type { ChatSessionItem } from './ChatSessionsBar'
import { api } from '../lib/api'
import type { LiveChat } from '../lib/liveChats'

vi.mock('../lib/api', () => ({ api: { get: vi.fn().mockResolvedValue({ hits: [] }) } }))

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

    // Menu button stays visible on mobile and reveals on hover/focus on desktop
    const menuBtn = within(unselectedRow).getByTestId('chat-row-menu-tab-today')
    expect(menuBtn).toHaveAttribute('aria-label', 'Chat actions')
    expect(menuBtn.className).toContain('opacity-100')
    expect(menuBtn.className).toContain('md:opacity-0')
    expect(menuBtn.className).toContain('md:group-hover:opacity-100')
    expect(menuBtn.className).toContain('md:group-focus-within:opacity-100')

    // Action items are collapsed until the menu is opened
    expect(within(unselectedRow).queryByRole('menu')).not.toBeInTheDocument()
    fireEvent.click(menuBtn)
    expect(within(unselectedRow).getByRole('menu')).toBeInTheDocument()
    expect(menuBtn.className).toContain('opacity-100')
    expect(menuBtn.className).not.toContain('md:opacity-0')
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
    // The row says which app it came from, beside the app filter's own entry.
    expect(screen.getByText('Gemini CLI', { ignore: 'option' })).toBeInTheDocument()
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

  it('keeps inline stop and overflow menu actions for yourOS chats only', () => {
    const { props } = renderList()

    // yourOS working tab has inline stop button and compact ... menu button
    const workingTab = screen.getByTestId('tab-tab-working')
    expect(within(workingTab).getByTestId('stop-session-tab-working')).toBeInTheDocument()
    const menuBtn = within(workingTab).getByTestId('chat-row-menu-tab-working')
    expect(menuBtn).toBeInTheDocument()

    // Rename, archive, and delete live inside the popover menu
    expect(within(workingTab).queryByTestId('rename-session-tab-working')).not.toBeInTheDocument()
    fireEvent.click(menuBtn)
    const menu = within(workingTab).getByRole('menu')
    expect(within(menu).getByTestId('rename-session-tab-working')).toBeInTheDocument()
    expect(within(menu).getByTestId('archive-session-tab-working')).toBeInTheDocument()
    expect(within(menu).getByTestId('close-tab-tab-working')).toBeInTheDocument()
    expect(props.onSelectTab).not.toHaveBeenCalled()

    // External chat has none of those action buttons
    const externalRow = screen.getByTestId('external-chat-codex:ext-working')
    expect(within(externalRow).queryByLabelText('Chat actions')).not.toBeInTheDocument()
    expect(within(externalRow).queryByLabelText(/Rename/i)).not.toBeInTheDocument()
    expect(within(externalRow).queryByLabelText(/Archive/i)).not.toBeInTheDocument()
    expect(within(externalRow).queryByLabelText(/Delete/i)).not.toBeInTheDocument()

    fireEvent.click(externalRow)
    expect(props.onSelectExternalChat).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'codex:ext-working' }),
    )
  })

  it('closes the row actions menu on Escape or outside click and triggers Rename, Archive, Restore, and Delete without switching chats', () => {
    const { props } = renderList({
      tabs: [
        makeTab({ id: 'tab-active', name: 'Active chat', messageCount: 3, provider: 'gemini' }),
        makeTab({ id: 'tab-archived', name: 'Old archived chat', archived: true, messageCount: 0, provider: null }),
      ],
      externalChats: [],
      activeTabId: 'tab-active',
    })

    const activeRow = screen.getByTestId('tab-tab-active')
    const menuBtn = within(activeRow).getByTestId('chat-row-menu-tab-active')

    // Escape closes menu
    fireEvent.click(menuBtn)
    expect(within(activeRow).getByRole('menu')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(within(activeRow).queryByRole('menu')).not.toBeInTheDocument()

    // Outside click closes menu
    fireEvent.click(menuBtn)
    expect(within(activeRow).getByRole('menu')).toBeInTheDocument()
    fireEvent.mouseDown(document.body)
    expect(within(activeRow).queryByRole('menu')).not.toBeInTheDocument()

    // Archive from menu does not switch chats
    fireEvent.click(menuBtn)
    fireEvent.click(within(activeRow).getByTestId('archive-session-tab-active'))
    expect(props.onArchiveTab).toHaveBeenCalledWith('tab-active', true)
    expect(props.onSelectTab).not.toHaveBeenCalled()
    expect(within(activeRow).queryByRole('menu')).not.toBeInTheDocument()

    // Rename from menu opens inline editor
    fireEvent.click(menuBtn)
    fireEvent.click(within(activeRow).getByTestId('rename-session-tab-active'))
    const renameInput = within(activeRow).getByTestId('rename-input-tab-active')
    fireEvent.change(renameInput, { target: { value: 'Renamed chat' } })
    fireEvent.keyDown(renameInput, { key: 'Enter' })
    expect(props.onRenameTab).toHaveBeenCalledWith('tab-active', 'Renamed chat')
    expect(props.onSelectTab).not.toHaveBeenCalled()

    // Delete on non-empty chat shows inline confirmation
    fireEvent.click(within(activeRow).getByTestId('chat-row-menu-tab-active'))
    fireEvent.click(within(activeRow).getByTestId('close-tab-tab-active'))
    expect(within(activeRow).getByTestId('confirm-delete-session-tab-active')).toBeInTheDocument()
    fireEvent.click(within(activeRow).getByTestId('confirm-delete-session-tab-active'))
    expect(props.onDeleteTab).toHaveBeenCalledWith('tab-active')

    // Archived row shows Restore instead of Archive and Rename
    fireEvent.click(screen.getByTestId('toggle-archived-sessions'))
    const archivedRow = screen.getByTestId('tab-tab-archived')
    fireEvent.click(within(archivedRow).getByTestId('chat-row-menu-tab-archived'))
    expect(within(archivedRow).queryByTestId('rename-session-tab-archived')).not.toBeInTheDocument()
    expect(within(archivedRow).queryByTestId('archive-session-tab-archived')).not.toBeInTheDocument()
    fireEvent.click(within(archivedRow).getByTestId('restore-session-tab-archived'))
    expect(props.onArchiveTab).toHaveBeenCalledWith('tab-archived', false)
  })

  it('renders clean 2-line metadata with zero gray dots on idle rows and keeps message count in the tooltip', () => {
    renderList({
      tabs: [
        makeTab({
          id: 'tab-gemini',
          name: 'Gemini idle chat',
          provider: 'gemini',
          messageCount: 18,
          status: 'idle',
          lastUpdatedAt: '2026-12-28T14:00:00Z',
        }),
        makeTab({
          id: 'tab-no-provider',
          name: 'Plain idle chat',
          provider: null,
          messageCount: 1,
          status: 'idle',
          lastUpdatedAt: '2026-12-28T14:00:00Z',
        }),
        makeTab({
          id: 'tab-approval',
          name: 'Approval chat',
          provider: 'claude',
          messageCount: 2,
          status: 'needs_approval',
          lastUpdatedAt: '2026-12-28T14:55:00Z',
        }),
      ],
      externalChats: [],
      activeTabId: 'tab-gemini',
    })

    const geminiRow = screen.getByTestId('tab-tab-gemini')
    expect(geminiRow).toHaveAttribute('title', 'Gemini idle chat (18 messages)')
    expect(geminiRow.querySelectorAll('span.rounded-full')).toHaveLength(0)
    const geminiMeta = screen.getByTestId('chat-row-meta-tab-gemini')
    expect(geminiMeta).toHaveTextContent(/^yourOS · Gemini · /)
    expect(geminiMeta).not.toHaveTextContent('18 messages')

    const plainRow = screen.getByTestId('tab-tab-no-provider')
    expect(plainRow).toHaveAttribute('title', 'Plain idle chat (1 message)')
    expect(plainRow.querySelectorAll('span.rounded-full')).toHaveLength(0)
    const plainMeta = screen.getByTestId('chat-row-meta-tab-no-provider')
    expect(plainMeta).toHaveTextContent(/^yourOS · /)
    expect(plainMeta).not.toHaveTextContent('Gemini')
    expect(plainMeta).not.toHaveTextContent('1 message')

    // Needs approval row still renders the Amber status dot
    const approvalRow = screen.getByTestId('tab-tab-approval')
    const approvalDots = approvalRow.querySelectorAll('span.rounded-full')
    expect(approvalDots).toHaveLength(1)
    expect(approvalDots[0].className).toContain('bg-amber-500')
    expect(approvalDots[0].className).toContain('dark:bg-[#FBBF24]')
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

describe('ChatList filters', () => {
  const pick = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } })

  it.each([
    ['youros', ['Live build', 'Today notes'], ['Review PR', 'Design icon']],
    ['codex', ['Review PR'], ['Live build', 'Design icon']],
    ['antigravity', ['Design icon'], ['Live build', 'Review PR']],
  ])('shows only %s chats', (app, shown, hidden) => {
    renderList()
    pick('chat-filter-app', app)
    for (const title of shown) expect(screen.getByText(title)).toBeInTheDocument()
    for (const title of hidden) expect(screen.queryByText(title)).not.toBeInTheDocument()
  })

  it('filters by time and asks for the older chats it needs', () => {
    const onNeedDays = vi.fn()
    renderList({ onNeedDays })
    pick('chat-filter-period', '24h')
    expect(screen.getByText('Today notes')).toBeInTheDocument()
    expect(screen.queryByText('Last week chat')).not.toBeInTheDocument()
    pick('chat-filter-period', '30d')
    expect(screen.getByText('Last week chat')).toBeInTheDocument()
    expect(onNeedDays).toHaveBeenLastCalledWith(30)
  })

  it('takes two dates, and clears everything when nothing matches', () => {
    renderList()
    expect(screen.queryByTestId('chat-filter-from')).not.toBeInTheDocument()
    pick('chat-filter-period', 'dates')
    pick('chat-filter-from', '2026-12-19')
    pick('chat-filter-to', '2026-12-21')
    expect(screen.getByText('Last week chat')).toBeInTheDocument()
    expect(screen.queryByText('Today notes')).not.toBeInTheDocument()
    pick('chat-filter-app', 'codex')
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(screen.getByText('Today notes')).toBeInTheDocument()
    expect(screen.getByTestId('chat-filter-app')).toHaveValue('all')
  })

  it('closes from its own small arrow', () => {
    const onCollapse = vi.fn()
    renderList({ onCollapse })
    fireEvent.click(screen.getByRole('button', { name: 'Hide chats' }))
    expect(onCollapse).toHaveBeenCalledOnce()
  })
})

describe('ChatList search inside chats', () => {
  it('finds what was said in a chat, not only its title', async () => {
    vi.mocked(api.get).mockResolvedValue({ hits: [{ session_id: 's 1', title: 'Old planning chat', snippet: 'we picked the blue kite', date: '' }] })
    renderList()
    fireEvent.change(screen.getByTestId('chat-list-search'), { target: { value: 'ki' } })
    fireEvent.change(screen.getByTestId('chat-list-search'), { target: { value: 'blue kite' } })
    const found = await screen.findByTestId('chat-words-found')
    expect(within(found).getByRole('link')).toHaveAttribute('href', '/transcripts?session=s%201')
    expect(found).toHaveTextContent('we picked the blue kite')
    expect(api.get).toHaveBeenCalledTimes(1)
    expect(api.get).toHaveBeenCalledWith('/search/recall?limit=50&q=blue+kite')
    fireEvent.change(screen.getByTestId('chat-list-search'), { target: { value: '' } })
    expect(screen.queryByTestId('chat-words-found')).not.toBeInTheDocument()
  })

  it('asks the computer for the chosen app and time, so old matches are not crowded out', async () => {
    vi.mocked(api.get).mockClear()
    vi.mocked(api.get).mockResolvedValue({ hits: [{ session_id: 's', title: 'Found', snippet: 'kite', date: '', app: 'claude' }] })
    renderList()
    fireEvent.change(screen.getByTestId('chat-list-search'), { target: { value: 'kite' } })
    await screen.findByTestId('chat-words-found')
    fireEvent.change(screen.getByTestId('chat-filter-app'), { target: { value: 'claude' } })
    // What was found for the old filter never shows for the new one.
    expect(screen.queryByTestId('chat-words-found')).not.toBeInTheDocument()
    fireEvent.change(screen.getByTestId('chat-filter-period'), { target: { value: 'dates' } })
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-01-05' } })
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-01-06' } })
    await screen.findByTestId('chat-words-found')
    const params = new URLSearchParams(String(vi.mocked(api.get).mock.lastCall![0]).split('?')[1])
    expect(params.get('app')).toBe('claude')
    expect(params.get('since')).toBe(new Date(2026, 0, 5).toISOString())
    expect(params.get('until')).toBe(new Date(2026, 0, 7).toISOString())
    fireEvent.change(screen.getByTestId('chat-filter-app'), { target: { value: 'codex' } })
    expect(screen.queryByTestId('chat-words-found')).not.toBeInTheDocument()
    expect(screen.getByText(/search covers chat titles only/)).toBeInTheDocument()
  })
})
