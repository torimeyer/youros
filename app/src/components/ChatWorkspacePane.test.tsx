import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import {
  ChatWorkspacePane,
  parsePreviewableFilePath,
  type WorkspaceFileTab,
} from './ChatWorkspacePane'
import { api } from '../lib/api'
import * as serverOrigin from '../lib/serverOrigin'
import * as clipboard from '../lib/clipboard'

describe('parsePreviewableFilePath', () => {
  it('parses file:// markdown paths and strips line fragments', () => {
    expect(
      parsePreviewableFilePath('file:///Users/alice/claude/torios/plans/roadmap.md#L12-L40')
    ).toEqual({
      path: '/Users/alice/claude/torios/plans/roadmap.md',
      name: 'roadmap.md',
      kind: 'markdown',
    })
  })

  it('parses file://localhost paths and decodes percent-encoded spaces', () => {
    expect(
      parsePreviewableFilePath('file://localhost/Users/alice/My%20Docs/notes.txt#L3')
    ).toEqual({
      path: '/Users/alice/My Docs/notes.txt',
      name: 'notes.txt',
      kind: 'text',
    })
  })

  it('parses absolute and relative paths across all supported preview kinds', () => {
    expect(parsePreviewableFilePath('/Users/alice/notes.markdown')).toEqual({
      path: '/Users/alice/notes.markdown',
      name: 'notes.markdown',
      kind: 'markdown',
    })
    expect(parsePreviewableFilePath('docs/readme.txt')).toEqual({
      path: 'docs/readme.txt',
      name: 'readme.txt',
      kind: 'text',
    })
    expect(parsePreviewableFilePath('./shots/home.PNG')).toEqual({
      path: './shots/home.PNG',
      name: 'home.PNG',
      kind: 'image',
    })
    expect(parsePreviewableFilePath('/tmp/photo.jpeg')).toEqual({
      path: '/tmp/photo.jpeg',
      name: 'photo.jpeg',
      kind: 'image',
    })
    expect(parsePreviewableFilePath('/tmp/banner.webp')).toEqual({
      path: '/tmp/banner.webp',
      name: 'banner.webp',
      kind: 'image',
    })
    expect(parsePreviewableFilePath('/tmp/clip.gif')).toEqual({
      path: '/tmp/clip.gif',
      name: 'clip.gif',
      kind: 'image',
    })
    expect(parsePreviewableFilePath('/Users/alice/Desktop/demo.mp4')).toEqual({
      path: '/Users/alice/Desktop/demo.mp4',
      name: 'demo.mp4',
      kind: 'video',
    })
    expect(parsePreviewableFilePath('recordings/walkthrough.mov')).toEqual({
      path: 'recordings/walkthrough.mov',
      name: 'walkthrough.mov',
      kind: 'video',
    })
    expect(parsePreviewableFilePath('recordings/clip.webm')).toEqual({
      path: 'recordings/clip.webm',
      name: 'clip.webm',
      kind: 'video',
    })
    expect(parsePreviewableFilePath('/Users/alice/docs/report.pdf#page=2')).toEqual({
      path: '/Users/alice/docs/report.pdf',
      name: 'report.pdf',
      kind: 'pdf',
    })
  })

  it('ignores web URLs, mailto links, anchors, and unsupported extensions', () => {
    expect(parsePreviewableFilePath('https://example.com/plan.md')).toBeNull()
    expect(parsePreviewableFilePath('http://localhost:3000/image.png')).toBeNull()
    expect(parsePreviewableFilePath('mailto:tori@example.com')).toBeNull()
    expect(parsePreviewableFilePath('#section-2')).toBeNull()
    expect(parsePreviewableFilePath('javascript:alert(1)')).toBeNull()
    expect(parsePreviewableFilePath('/Users/alice/app/src/index.tsx')).toBeNull()
    expect(parsePreviewableFilePath('/Users/alice/README')).toBeNull()
    expect(parsePreviewableFilePath('.md')).toBeNull()
    expect(parsePreviewableFilePath('   ')).toBeNull()
  })
})

function makeProps(overrides: Partial<React.ComponentProps<typeof ChatWorkspacePane>> = {}) {
  return {
    open: true,
    onClose: vi.fn(),
    width: 400,
    minWidth: 320,
    maxWidth: 640,
    onResizeWidth: vi.fn(),
    onResetWidth: vi.fn(),
    stepsNode: null,
    hasSteps: false,
    tabs: [] as WorkspaceFileTab[],
    activeTabId: 'steps',
    onSelectTab: vi.fn(),
    onCloseTab: vi.fn(),
    ...overrides,
  }
}

describe('ChatWorkspacePane', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('returns null when open is false', () => {
    const { container } = render(<ChatWorkspacePane {...makeProps({ open: false })} />)
    expect(container.firstChild).toBeNull()
  })

  it('renders Steps empty state when no steps exist and closes when close button is clicked', () => {
    const onClose = vi.fn()
    render(<ChatWorkspacePane {...makeProps({ onClose, hasSteps: false, stepsNode: null })} />)

    expect(screen.getByTestId('chat-workspace-pane')).toHaveAttribute('aria-label', 'Steps & Files')
    expect(screen.getByTestId('workspace-tab-steps')).toBeTruthy()
    expect(screen.queryByTestId('workspace-steps-dot')).toBeNull()
    expect(screen.getByText('No active steps yet')).toBeTruthy()
    expect(
      screen.getByText(
        'Multi-step checklists, plans, docs, images, and videos from this conversation appear here automatically.'
      )
    ).toBeTruthy()

    fireEvent.click(screen.getByTestId('chat-workspace-close'))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('renders active steps dot and stepsNode when hasSteps is true', () => {
    render(
      <ChatWorkspacePane
        {...makeProps({
          hasSteps: true,
          stepsNode: <div data-testid="mock-steps">Checklist content</div>,
        })}
      />
    )

    expect(screen.getByTestId('workspace-steps-dot')).toBeTruthy()
    expect(screen.getByTestId('mock-steps')).toBeTruthy()
  })

  it('renders file tabs with kind icons, selects on click, and closes without selecting', () => {
    const onSelectTab = vi.fn()
    const onCloseTab = vi.fn()
    const tabs: WorkspaceFileTab[] = [
      { id: 't-md', path: '/docs/plan.md', name: 'plan.md', kind: 'markdown' },
      { id: 't-img', path: '/shots/ui.png', name: 'ui.png', kind: 'image' },
      { id: 't-vid', path: '/clips/demo.mp4', name: 'demo.mp4', kind: 'video' },
      { id: 't-pdf', path: '/docs/spec.pdf', name: 'spec.pdf', kind: 'pdf' },
    ]

    render(
      <ChatWorkspacePane
        {...makeProps({
          tabs,
          activeTabId: 'steps',
          onSelectTab,
          onCloseTab,
        })}
      />
    )

    expect(screen.getByTestId('workspace-tab-t-md').textContent).toContain('description')
    expect(screen.getByTestId('workspace-tab-t-img').textContent).toContain('image')
    expect(screen.getByTestId('workspace-tab-t-vid').textContent).toContain('movie')
    expect(screen.getByTestId('workspace-tab-t-pdf').textContent).toContain('picture_as_pdf')

    fireEvent.click(screen.getByTestId('workspace-tab-t-md'))
    expect(onSelectTab).toHaveBeenCalledWith('t-md')

    onSelectTab.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Close plan.md' }))
    expect(onCloseTab).toHaveBeenCalledWith('t-md')
    expect(onSelectTab).not.toHaveBeenCalled()
  })

  it('supports drag resize, double-click reset, and keyboard resize on the left handle', () => {
    const onResizeWidth = vi.fn()
    const onResetWidth = vi.fn()

    render(
      <ChatWorkspacePane
        {...makeProps({
          width: 400,
          minWidth: 320,
          maxWidth: 640,
          onResizeWidth,
          onResetWidth,
        })}
      />
    )

    const handle = screen.getByTestId('chat-workspace-resize-handle')
    expect(handle).toHaveAttribute('role', 'separator')
    expect(handle.className).toContain('cursor-col-resize')

    // Drag left by 50px -> right pane widens to 450
    fireEvent.mouseDown(handle, { clientX: 800 })
    fireEvent.mouseMove(window, { clientX: 750 })
    expect(onResizeWidth).toHaveBeenLastCalledWith(450)

    // Drag far left -> clamps to maxWidth (640)
    fireEvent.mouseMove(window, { clientX: 100 })
    expect(onResizeWidth).toHaveBeenLastCalledWith(640)

    // Drag far right -> clamps to minWidth (320)
    fireEvent.mouseMove(window, { clientX: 1200 })
    expect(onResizeWidth).toHaveBeenLastCalledWith(320)
    fireEvent.mouseUp(window)

    // Double-click resets width
    fireEvent.doubleClick(handle)
    expect(onResetWidth).toHaveBeenCalledTimes(1)

    // Keyboard ArrowLeft widens by 16, ArrowRight narrows by 16
    onResizeWidth.mockClear()
    fireEvent.keyDown(handle, { key: 'ArrowLeft' })
    expect(onResizeWidth).toHaveBeenLastCalledWith(416)
    fireEvent.keyDown(handle, { key: 'ArrowRight' })
    expect(onResizeWidth).toHaveBeenLastCalledWith(384)
  })

  it('loads and renders markdown preview with copy path button and caches across tab switches', async () => {
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
      path: '/Users/alice/plans/launch.md',
      name: 'launch.md',
      kind: 'markdown',
      content: '# Launch Plan\n\n- Ship workspace pane',
    })
    const copySpy = vi.spyOn(clipboard, 'copyTextToClipboard').mockResolvedValue(true)

    const tab: WorkspaceFileTab = {
      id: 'tab-md',
      path: '/Users/alice/plans/launch.md',
      name: 'launch.md',
      kind: 'markdown',
    }

    const props = makeProps({ tabs: [tab], activeTabId: 'tab-md' })
    const { rerender } = render(<ChatWorkspacePane {...props} />)

    expect(screen.getByText('Loading preview...')).toBeTruthy()

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Launch Plan' })).toBeTruthy()
    })
    expect(screen.getByText('Ship workspace pane')).toBeTruthy()
    const breadcrumbs = screen.getByTestId('workspace-path-breadcrumbs')
    expect(breadcrumbs).toHaveAttribute('title', '/Users/alice/plans/launch.md')
    expect(breadcrumbs.textContent).toBe('.../plans/launch.md')
    expect(screen.queryByTestId('workspace-checklist-progress')).toBeNull()
    expect(getSpy).toHaveBeenCalledTimes(1)
    expect(getSpy).toHaveBeenCalledWith(
      '/chat/preview?path=%2FUsers%2Falice%2Fplans%2Flaunch.md'
    )

    // Copy path button copies the file path
    fireEvent.click(screen.getByRole('button', { name: 'Copy file path' }))
    await waitFor(() => {
      expect(copySpy).toHaveBeenCalledWith('/Users/alice/plans/launch.md')
    })

    // Switch to Steps and back to tab-md: uses cache, no second fetch
    rerender(<ChatWorkspacePane {...props} activeTabId="steps" />)
    rerender(<ChatWorkspacePane {...props} activeTabId="tab-md" />)
    expect(screen.getByRole('heading', { name: 'Launch Plan' })).toBeTruthy()
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it('renders plain text, image, video, and PDF previews with server origin prefixing', async () => {
    vi.spyOn(serverOrigin, 'getServerOrigin').mockReturnValue('https://mac.tail.ts.net')
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url.includes('notes.txt')) {
        return { path: '/tmp/notes.txt', kind: 'text', content: 'line one\nline two' }
      }
      if (url.includes('shot.png')) {
        return { path: '/tmp/shot.png', kind: 'image', raw_url: '/api/chat/preview/raw?path=%2Ftmp%2Fshot.png' }
      }
      if (url.includes('demo.mp4')) {
        return { path: '/tmp/demo.mp4', kind: 'video', raw_url: '/api/chat/preview/raw?path=%2Ftmp%2Fdemo.mp4' }
      }
      return { path: '/tmp/spec.pdf', kind: 'pdf', raw_url: '/api/chat/preview/raw?path=%2Ftmp%2Fspec.pdf' }
    })

    const tabs: WorkspaceFileTab[] = [
      { id: 'txt', path: '/tmp/notes.txt', name: 'notes.txt', kind: 'text' },
      { id: 'img', path: '/tmp/shot.png', name: 'shot.png', kind: 'image' },
      { id: 'vid', path: '/tmp/demo.mp4', name: 'demo.mp4', kind: 'video' },
      { id: 'pdf', path: '/tmp/spec.pdf', name: 'spec.pdf', kind: 'pdf' },
    ]

    const baseProps = makeProps({ tabs, activeTabId: 'txt' })
    const { rerender } = render(<ChatWorkspacePane {...baseProps} />)

    await waitFor(() => {
      expect(screen.getByText(/line one/)).toBeTruthy()
    })

    rerender(<ChatWorkspacePane {...baseProps} activeTabId="img" />)
    await waitFor(() => {
      const img = screen.getByRole('img', { name: 'shot.png' }) as HTMLImageElement
      expect(img.getAttribute('src')).toBe(
        'https://mac.tail.ts.net/api/chat/preview/raw?path=%2Ftmp%2Fshot.png'
      )
    })

    rerender(<ChatWorkspacePane {...baseProps} activeTabId="vid" />)
    await waitFor(() => {
      const video = document.querySelector('video')
      expect(video).toBeTruthy()
      expect(video?.getAttribute('src')).toBe(
        'https://mac.tail.ts.net/api/chat/preview/raw?path=%2Ftmp%2Fdemo.mp4'
      )
    })

    rerender(<ChatWorkspacePane {...baseProps} activeTabId="pdf" />)
    await waitFor(() => {
      const iframe = screen.getByTitle('spec.pdf')
      expect(iframe.getAttribute('src')).toBe(
        'https://mac.tail.ts.net/api/chat/preview/raw?path=%2Ftmp%2Fspec.pdf'
      )
    })
  })

  it('renders a plain-language error state when preview fetch fails', async () => {
    vi.spyOn(api, 'get').mockRejectedValue(new Error('Not found'))

    const tab: WorkspaceFileTab = {
      id: 'missing',
      path: '/tmp/missing.md',
      name: 'missing.md',
      kind: 'markdown',
    }

    render(<ChatWorkspacePane {...makeProps({ tabs: [tab], activeTabId: 'missing' })} />)

    await waitFor(() => {
      expect(screen.getByText('Could not open this file.')).toBeTruthy()
    })
  })

  it('uses an elevated pane surface and active blue bottom underline on the selected tab', () => {
    vi.spyOn(api, 'get').mockReturnValue(new Promise(() => {}))
    const tabs: WorkspaceFileTab[] = [
      { id: 't1', path: '/docs/plan.md', name: 'plan.md', kind: 'markdown' },
    ]
    render(<ChatWorkspacePane {...makeProps({ tabs, activeTabId: 't1' })} />)

    const pane = screen.getByTestId('chat-workspace-pane')
    expect(pane.className).toContain('bg-slate-100/75')
    expect(pane.className).toContain('dark:bg-[#131A27]')

    const activeTab = screen.getByTestId('workspace-tab-t1')
    expect(activeTab.className).toContain('border-b-2')
    expect(activeTab.className).toContain('border-blue-600')
    expect(activeTab.className).toContain('dark:border-[#60A5FA]')

    const stepsTab = screen.getByTestId('workspace-tab-steps')
    expect(stepsTab.className).toContain('border-transparent')
  })

  it('disambiguates duplicate tab names with parent folder hints and supports switching via overflow menu', () => {
    vi.spyOn(api, 'get').mockReturnValue(new Promise(() => {}))
    const onSelectTab = vi.fn()
    const tabs: WorkspaceFileTab[] = [
      { id: 'a', path: '/Users/alice/work/feat-a/task.md', name: 'task.md', kind: 'markdown' },
      { id: 'b', path: '/Users/alice/work/feat-b/task.md', name: 'task.md', kind: 'markdown' },
      { id: 'c', path: '/Users/alice/work/plans/roadmap.md', name: 'roadmap.md', kind: 'markdown' },
    ]

    render(<ChatWorkspacePane {...makeProps({ tabs, activeTabId: 'a', onSelectTab })} />)

    expect(screen.getByTestId('workspace-tab-parent-a').textContent).toBe('feat-a')
    expect(screen.getByTestId('workspace-tab-parent-b').textContent).toBe('feat-b')
    expect(screen.queryByTestId('workspace-tab-parent-c')).toBeNull()

    fireEvent.click(screen.getByTestId('workspace-tabs-menu-button'))
    const menu = screen.getByTestId('workspace-tabs-menu')
    expect(menu.textContent).toContain('Steps')
    expect(menu.textContent).toContain('feat-a')
    expect(menu.textContent).toContain('feat-b')
    expect(menu.textContent).toContain('roadmap.md')

    fireEvent.click(screen.getByTestId('workspace-tabs-menu-item-b'))
    expect(onSelectTab).toHaveBeenCalledWith('b')
    expect(screen.queryByTestId('workspace-tabs-menu')).toBeNull()
  })

  it('shows a checklist progress bar above markdown previews containing checklist items', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({
      path: '/Users/alice/work/feat-a/task.md',
      name: 'task.md',
      kind: 'markdown',
      content: [
        '# Checklist',
        '- [x] Design layout',
        '- [X] Build tabs',
        '- [/] Add breadcrumbs',
        '- [ ] Run tests',
      ].join('\n'),
    })

    const tab: WorkspaceFileTab = {
      id: 'task-1',
      path: '/Users/alice/work/feat-a/task.md',
      name: 'task.md',
      kind: 'markdown',
    }

    render(<ChatWorkspacePane {...makeProps({ tabs: [tab], activeTabId: 'task-1' })} />)

    await waitFor(() => {
      expect(screen.getByTestId('workspace-checklist-progress')).toBeTruthy()
    })

    expect(screen.getByText('2 of 4 complete')).toBeTruthy()
    const progressBar = screen.getByRole('progressbar', { name: 'Checklist progress' })
    expect(progressBar).toHaveAttribute('aria-valuenow', '2')
    expect(progressBar).toHaveAttribute('aria-valuemax', '4')
  })
})
