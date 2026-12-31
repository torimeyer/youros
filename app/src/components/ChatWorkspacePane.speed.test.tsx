import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import LiveChatView, {
  clearLiveChatCache,
  prefetchLiveChat,
} from './LiveChatView'
import ChatWorkspacePane, {
  clearPreviewCache,
  seedPreviewCache,
  type WorkspaceFileTab,
} from './ChatWorkspacePane'
import { api } from '../lib/api'
import type { LiveChat } from '../lib/liveChats'

const CHAT_A: LiveChat = {
  key: 'claude:chat-a',
  source: 'claude',
  id: 'chat-a',
  provider: 'claude',
  title: 'Chat A',
  project: 'torios',
  state: 'quiet',
  age_seconds: 120,
}

describe('LiveChatView & ChatWorkspacePane instant loading', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    clearLiveChatCache()
    clearPreviewCache()
  })

  it('renders cached LiveChatView messages immediately when switching back to a visited chat', async () => {
    let callCount = 0
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/sessions/chats/claude/chat-a') {
        callCount += 1
        if (callCount === 1) {
          return {
            messages: [
              {
                key: 'm1',
                role: 'assistant',
                text: 'Cached answer from first visit',
                steps: [],
                timestamp: '2026-12-31T10:00:00Z',
              },
            ],
            earlier: null,
          }
        }
        // Second visit returns a pending promise so we can prove cached text renders immediately.
        return new Promise(() => {})
      }
      return { messages: [], earlier: null }
    })

    const first = render(<LiveChatView chat={CHAT_A} />)
    await screen.findByText('Cached answer from first visit')
    first.unmount()

    // Re-mounting the same chat should show the cached message synchronously with zero blank wait.
    render(<LiveChatView chat={CHAT_A} />)
    expect(screen.getByText('Cached answer from first visit')).toBeTruthy()
  })

  it('prefetchLiveChat warms the cache so first open renders immediately', async () => {
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
      messages: [
        {
          key: 'p1',
          role: 'assistant',
          text: 'Prefetched before click',
          steps: [],
          timestamp: '2026-12-31T10:01:00Z',
        },
      ],
      earlier: null,
    })

    await prefetchLiveChat('claude', 'chat-a')
    expect(getSpy).toHaveBeenCalledTimes(1)

    // Keep subsequent poll pending so we prove the prefetched message is shown immediately.
    getSpy.mockImplementation(() => new Promise(() => {}))
    render(<LiveChatView chat={CHAT_A} />)
    expect(screen.getByText('Prefetched before click')).toBeTruthy()
  })

  it('renders seeded ChatWorkspacePane previews immediately without a Loading preview flash', async () => {
    const path = '/Users/alice/.gemini/antigravity/brain/conv-fast/task.md'
    seedPreviewCache(path, {
      path,
      name: 'task.md',
      kind: 'markdown',
      content: '# Instant Task\n\n- [x] Ready right away',
    })

    const getSpy = vi.spyOn(api, 'get').mockImplementation(() => new Promise(() => {}))
    const tab: WorkspaceFileTab = {
      id: `file:${path}`,
      path,
      name: 'task.md',
      kind: 'markdown',
    }

    render(
      <ChatWorkspacePane
        open={true}
        onClose={vi.fn()}
        width={400}
        onResizeWidth={vi.fn()}
        onResetWidth={vi.fn()}
        stepsNode={null}
        hasSteps={false}
        tabs={[tab]}
        activeTabId={tab.id}
        onSelectTab={vi.fn()}
        onCloseTab={vi.fn()}
      />,
    )

    expect(screen.queryByText('Loading preview...')).toBeNull()
    expect(screen.getByRole('heading', { name: 'Instant Task' })).toBeTruthy()
    expect(getSpy).not.toHaveBeenCalled()
  })

  it('seeds ChatWorkspacePane preview cache when antigravity-artifacts returns inline content', async () => {
    const taskPath = '/Users/alice/.gemini/antigravity/brain/conv-inline-1/task.md'
    const getSpy = vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/chat/antigravity-artifacts?session_id=conv-inline-1&include_content=true') {
        return {
          artifacts: [
            {
              path: taskPath,
              name: 'task.md',
              label: 'Task',
              kind: 'markdown',
              content: '# Inline Task\n\n- [x] Loaded in one round trip',
              truncated: false,
            },
          ],
        }
      }
      return { messages: [], earlier: null }
    })

    const agChat: LiveChat = {
      key: 'antigravity:conv-inline-1',
      source: 'antigravity',
      id: 'conv-inline-1',
      provider: 'gemini',
      title: 'Inline Artifact Chat',
      project: 'torios',
      state: 'quiet',
      age_seconds: 60,
    }

    const onArtifactsChange = vi.fn()
    render(<LiveChatView chat={agChat} onArtifactsChange={onArtifactsChange} />)

    await waitFor(() => {
      expect(onArtifactsChange).toHaveBeenCalledWith(
        expect.arrayContaining([expect.objectContaining({ path: taskPath })]),
      )
    })

    // Opening ChatWorkspacePane for that task.md should render immediately without calling /chat/preview.
    getSpy.mockClear()
    const tab: WorkspaceFileTab = {
      id: `file:${taskPath}`,
      path: taskPath,
      name: 'task.md',
      kind: 'markdown',
    }
    render(
      <ChatWorkspacePane
        open={true}
        onClose={vi.fn()}
        width={400}
        onResizeWidth={vi.fn()}
        onResetWidth={vi.fn()}
        stepsNode={null}
        hasSteps={false}
        tabs={[tab]}
        activeTabId={tab.id}
        onSelectTab={vi.fn()}
        onCloseTab={vi.fn()}
      />,
    )
    expect(screen.queryByText('Loading preview...')).toBeNull()
    expect(screen.getByRole('heading', { name: 'Inline Task' })).toBeTruthy()
    expect(getSpy).not.toHaveBeenCalled()
  })
})
