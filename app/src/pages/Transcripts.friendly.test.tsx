import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Transcripts, { formatFriendlyTranscript, formatTranscriptDate } from './Transcripts'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)

function renderTranscripts() {
  return render(
    <MemoryRouter>
      <Transcripts />
    </MemoryRouter>
  )
}

describe('Human-friendly Transcripts formatting helpers', () => {
  it('strips Locks and Repo prefixes and avoids repeating the title in preview', () => {
    const result = formatFriendlyTranscript({
      name: 'Locks: [/tmp/auto-fix-catalog-sizes-and-beds.log] Repo: Tree',
      first_message:
        'Locks: [/tmp/auto-fix-catalog-sizes-and-beds.log] Repo: Treehouse Hideaway\nResize bed sprites cleanly. Keep room proportions accurate.',
    })

    expect(result.title).toBe('Resize bed sprites cleanly.')
    expect(result.preview).toBe('Keep room proportions accurate.')
    expect(result.title).not.toContain('Locks:')
    expect(result.title).not.toContain('/tmp/')
    expect(result.preview).not.toContain('Locks:')
  })

  it('recovers clean title from first_message when name was cut off inside Locks path', () => {
    const result = formatFriendlyTranscript({
      name: 'Locks: [/Users/torimeyer/.youros/roundtable/torios-2026-12-1',
      first_message:
        'Locks: [/Users/torimeyer/.youros/roundtable/torios-2026-12-19/features.md] Review the transcripts list for launch polish.',
    })

    expect(result.title).toBe('Review the transcripts list for launch polish.')
    expect(result.preview).toBe('')
    expect(result.title).not.toContain('/Users/')
    expect(result.title).not.toContain('Locks:')
  })

  it('leaves normal user prompts untouched with empty duplicate preview', () => {
    const result = formatFriendlyTranscript({
      name: 'Help me plan my week',
      first_message: 'Help me plan my week',
    })

    expect(result.title).toBe('Help me plan my week')
    expect(result.preview).toBe('')
  })

  it('formats recent dates as relative time and older dates as short dates', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-25T20:00:00Z'))

    expect(formatTranscriptDate('2026-12-25 18:00', '2026-12-25T18:00:00Z')).toBe('2h ago')
    expect(formatTranscriptDate('2026-12-25 19:59', '2026-12-25T19:59:40Z')).toBe('Just now')
    expect(formatTranscriptDate('2026-12-24 15:00', '2026-12-24T15:00:00Z')).toBe('Yesterday')
    expect(formatTranscriptDate('2026-12-19 12:00', '2026-12-19T12:00:00Z')).toMatch(/Dec\s+19/)

    vi.useRealTimers()
  })
})

describe('Transcripts page human-friendly cards', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date('2026-12-25T20:00:00Z'))
    useAppStore.setState({ chatOpen: false, osName: 'yourOS', darkMode: true })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders cleaned titles without Locks prefix and shows relative dates instead of raw file sizes', async () => {
    mockedApiGet.mockResolvedValue({
      transcripts: [
        {
          session_id: 'sess-locks-1',
          name: 'Locks: [/tmp/auto-fix-decorator-camera-framing-bug.log] Fix a camera bug',
          project: 'pepper-runway',
          cwd: '/tmp/pepper-runway',
          started_at: '2026-12-25 18:00',
          started_at_iso: '2026-12-25T18:00:00Z',
          kind: 'task',
          entrypoint: 'agent',
          first_message:
            'Locks: [/tmp/auto-fix-decorator-camera-framing-bug.log] Fix a camera bug. Check compact viewports too.',
          message_counts: { user: 3, assistant: 7, tool_calls: 4 },
          file_size_bytes: 652492,
        },
        {
          session_id: 'sess-older-2',
          name: 'Help me plan my week',
          friendly_title: 'Help me plan my week',
          friendly_preview: '',
          project: 'torios',
          cwd: '/tmp/torios',
          started_at: '2026-12-19 14:00',
          started_at_iso: '2026-12-19T14:00:00Z',
          kind: 'interactive',
          entrypoint: 'claude',
          first_message: 'Help me plan my week',
          message_counts: { user: 4, assistant: 4, tool_calls: 0 },
          file_size_bytes: 15938355,
        },
      ],
      total: 2,
    })

    renderTranscripts()

    await waitFor(() => {
      expect(screen.getByText('Fix a camera bug.')).toBeInTheDocument()
    })

    // Preview shows continuation, never duplicates title or leaks Locks
    expect(screen.getByText('Check compact viewports too.')).toBeInTheDocument()
    expect(screen.queryByText(/Locks:/)).not.toBeInTheDocument()
    expect(screen.queryByText(/\/tmp\//)).not.toBeInTheDocument()

    // Normal chat session appears once as title, no duplicate subtitle
    expect(screen.getAllByText('Help me plan my week')).toHaveLength(1)

    // Relative / friendly dates shown clearly
    expect(screen.getByText('2h ago')).toBeInTheDocument()
    expect(screen.getByText(/Dec\s+19/)).toBeInTheDocument()

    // Raw file sizes do not clutter the card metadata row
    expect(screen.queryByText(/637\.2 KB/)).not.toBeInTheDocument()
    expect(screen.queryByText(/15\.2 MB/)).not.toBeInTheDocument()
  })
})
