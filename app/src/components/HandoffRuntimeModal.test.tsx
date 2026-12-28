import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { HandoffRuntimeModal } from './HandoffRuntimeModal'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

describe('HandoffRuntimeModal theme and accent styling (→3106)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedGet.mockResolvedValue({
      available: false,
      pages: [],
      total_pages: 0,
      total_tokens: 0,
      hot_tokens: 0,
    })
  })

  it('uses accent-bg and !text-white on Confirm Handoff so light mode does not darken button text or clash with accent color', () => {
    document.documentElement.setAttribute('data-theme', 'light')
    document.documentElement.style.setProperty('--color-accent', '#ec4899')

    try {
      render(
        <HandoffRuntimeModal
          isOpen={true}
          onClose={vi.fn()}
          agentName="builder-claude"
          currentModel="claude-sonnet-5-5"
        />
      )

      const confirmBtn = screen.getByTestId('confirm-handoff-btn')
      expect(confirmBtn.className).toContain('accent-bg')
      expect(confirmBtn.className).toContain('!text-white')
      expect(confirmBtn.className).not.toContain('bg-blue-600')
    } finally {
      document.documentElement.removeAttribute('data-theme')
      document.documentElement.style.removeProperty('--color-accent')
    }
  })
})

describe('HandoffRuntimeModal ostk tiered context pages integration (→3114)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('fetches GET /ostk/context-pages on open, default-selects hot pages, and displays tier badges and token counts', async () => {
    mockedGet.mockResolvedValueOnce({
      available: true,
      pages: [
        {
          name: 'atlassian-widget-research',
          tier: 'hot',
          tokens: 2524,
          owner: 'claude-code-p73643',
          pinned: false,
        },
        {
          name: 's015-google-setup-inflight-survey',
          tier: 'warm',
          tokens: 1648,
          owner: 'claude-code-p50248',
          pinned: false,
        },
        {
          name: 'archived-schema-notes',
          tier: 'cold',
          tokens: 410,
          owner: null,
          pinned: true,
        },
      ],
      total_pages: 3,
      total_tokens: 4582,
      hot_tokens: 2524,
    })

    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={vi.fn()}
        agentName="builder-claude"
        taskId="3114"
        currentModel="claude-sonnet-5-5"
      />
    )

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/ostk/context-pages')
      expect(screen.getByTestId('handoff-context-pages-section')).toBeInTheDocument()
    })

    const hotCheckbox = screen.getByTestId(
      'context-page-checkbox-atlassian-widget-research'
    ) as HTMLInputElement
    const warmCheckbox = screen.getByTestId(
      'context-page-checkbox-s015-google-setup-inflight-survey'
    ) as HTMLInputElement
    const coldCheckbox = screen.getByTestId(
      'context-page-checkbox-archived-schema-notes'
    ) as HTMLInputElement

    expect(hotCheckbox.checked).toBe(true)
    expect(warmCheckbox.checked).toBe(false)
    expect(coldCheckbox.checked).toBe(false)

    expect(screen.getByTestId('context-page-tier-atlassian-widget-research')).toHaveTextContent('hot')
    expect(screen.getByTestId('context-page-tier-s015-google-setup-inflight-survey')).toHaveTextContent('warm')
    expect(screen.getByTestId('context-page-tier-archived-schema-notes')).toHaveTextContent('cold')
    expect(screen.getByText(/2,524 tok|2524 tok/)).toBeInTheDocument()
    expect(screen.getByText(/1,648 tok|1648 tok/)).toBeInTheDocument()
    expect(screen.getByText(/410 tok/)).toBeInTheDocument()
  })

  it('triggers inline Restore to hot and Pin actions via /ostk/context-pages endpoints', async () => {
    mockedGet.mockResolvedValueOnce({
      available: true,
      pages: [
        {
          name: 'warm-survey',
          tier: 'warm',
          tokens: 920,
          owner: 'agent-1',
          pinned: false,
        },
      ],
      total_pages: 1,
      total_tokens: 920,
      hot_tokens: 0,
    })
    mockedPost.mockImplementation(async (url: string) => {
      if (url === '/ostk/context-pages/warm-survey/restore') {
        return { ok: true, name: 'warm-survey', tier: 'hot' }
      }
      if (url === '/ostk/context-pages/warm-survey/pin') {
        return { ok: true, name: 'warm-survey', pinned: true, unpin: false }
      }
      return { ok: true }
    })

    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={vi.fn()}
        agentName="builder-claude"
        currentModel="claude-sonnet-5-5"
      />
    )

    await waitFor(() => {
      expect(screen.getByTestId('context-page-restore-warm-survey')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('context-page-restore-warm-survey'))
    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/ostk/context-pages/warm-survey/restore', {})
      expect(screen.getByTestId('context-page-tier-warm-survey')).toHaveTextContent('hot')
    })

    fireEvent.click(screen.getByTestId('context-page-pin-warm-survey'))
    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/ostk/context-pages/warm-survey/pin', { unpin: false })
      expect(screen.getByTestId('context-page-pin-warm-survey')).toHaveTextContent(/Pinned/i)
    })
  })

  it('sends selected context_pages structurally without appending duplicate ostk context-load text to transition_note', async () => {
    const onClose = vi.fn()
    const onHandedOff = vi.fn()
    mockedGet.mockResolvedValueOnce({
      available: true,
      pages: [
        {
          name: 'hot-research',
          tier: 'hot',
          tokens: 1500,
          owner: 'agent-1',
          pinned: false,
        },
        {
          name: 'warm-design',
          tier: 'warm',
          tokens: 800,
          owner: 'agent-2',
          pinned: false,
        },
      ],
      total_pages: 2,
      total_tokens: 2300,
      hot_tokens: 1500,
    })
    mockedPost.mockResolvedValueOnce({ ok: true, to_agent: 'builder-claude-to-codex' })

    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={onClose}
        agentName="builder-claude"
        taskId="3114"
        currentModel="claude-sonnet-5-5"
        onHandedOff={onHandedOff}
      />
    )

    await waitFor(() => {
      expect(screen.getByTestId('context-page-checkbox-warm-design')).toBeInTheDocument()
    })

    // Select warm-design in addition to default-selected hot-research
    fireEvent.click(screen.getByTestId('context-page-checkbox-warm-design'))
    fireEvent.change(screen.getByTestId('handoff-transition-note'), {
      target: { value: 'Switch to Codex for final tests' },
    })
    fireEvent.click(screen.getByTestId('confirm-handoff-btn'))

    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledTimes(1)
    })

    const [calledUrl, calledBody] = mockedPost.mock.calls[0] as [
      string,
      {
        target_runtime: string
        target_model: string
        task_id?: string
        transition_note: string
        context_pages?: string[]
      },
    ]
    expect(calledUrl).toBe('/agents/builder-claude/handoff-runtime')
    expect(calledBody.target_runtime).toBe('codex')
    expect(calledBody.target_model).toBe('gpt-6.3-astra')
    expect(calledBody.task_id).toBe('3114')
    expect(calledBody.context_pages).toEqual(['hot-research', 'warm-design'])
    expect(calledBody.transition_note).toBe('Switch to Codex for final tests')
    expect(calledBody.transition_note).not.toContain('ostk context-load')
    expect(onHandedOff).toHaveBeenCalledWith({ ok: true, to_agent: 'builder-claude-to-codex' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('sends structured context_pages and clean transition_note on task handoff', async () => {
    const onClose = vi.fn()
    mockedGet.mockResolvedValueOnce({
      available: true,
      pages: [
        {
          name: 'task-brief-page',
          tier: 'hot',
          tokens: 640,
          owner: 'agent-1',
          pinned: false,
        },
      ],
      total_pages: 1,
      total_tokens: 640,
      hot_tokens: 640,
    })
    mockedPost.mockResolvedValueOnce({ ok: true, to_agent: 'task-3114-codex' })

    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={onClose}
        taskId="3114"
        currentModel="claude-sonnet-5-5"
      />
    )

    await waitFor(() => {
      expect(screen.getByTestId('context-page-checkbox-task-brief-page')).toBeInTheDocument()
    })

    fireEvent.change(screen.getByTestId('handoff-transition-note'), {
      target: { value: 'Continue task on Codex' },
    })
    fireEvent.click(screen.getByTestId('confirm-handoff-btn'))

    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/tasks/3114/handoff-runtime', {
        target_runtime: 'codex',
        target_model: 'gpt-6.3-astra',
        transition_note: 'Continue task on Codex',
        context_pages: ['task-brief-page'],
      })
    })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('degrades gracefully and never blocks handoff when GET /ostk/context-pages rejects', async () => {
    const onClose = vi.fn()
    mockedGet.mockRejectedValueOnce(new Error('ostk unavailable'))
    mockedPost.mockResolvedValueOnce({ ok: true })

    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={onClose}
        agentName="builder-claude"
        taskId="3114"
        currentModel="claude-sonnet-5-5"
      />
    )

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/ostk/context-pages')
    })
    expect(screen.queryByTestId('handoff-error')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('confirm-handoff-btn'))
    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/agents/builder-claude/handoff-runtime', {
        target_runtime: 'codex',
        target_model: 'gpt-6.3-astra',
        task_id: '3114',
        transition_note: '',
      })
    })
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

describe('HandoffRuntimeModal explains what will happen in plain words', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedGet.mockResolvedValue({ available: false, pages: [] })
  })

  it('says a new agent picks up the work, and never says "runtime"', () => {
    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={vi.fn()}
        agentName="usage-builder"
        currentModel="gemini-3.1-pro"
      />
    )

    const dialog = screen.getByRole('dialog', { name: 'Continue with another AI' })
    expect(dialog).toHaveTextContent('Starts a new agent that picks up where usage-builder left off.')
    expect(dialog).toHaveTextContent('original request')
    expect(screen.getByLabelText('Which AI')).toHaveValue('claude')
    expect(screen.getByLabelText('Model')).toBeInTheDocument()
    expect(screen.getByLabelText('Note for the new agent (optional)')).toBeInTheDocument()
    expect(screen.getByTestId('confirm-handoff-btn')).toHaveTextContent('Start new agent')
    expect(dialog.textContent).not.toMatch(/runtime|needle|hand ?off/i)
    expect(screen.queryByTestId('handoff-still-running-note')).not.toBeInTheDocument()
  })

  it('warns that the current agent keeps going when it is still running', () => {
    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={vi.fn()}
        agentName="usage-builder"
        currentModel="gemini-3.1-pro"
        sourceStillRunning
      />
    )

    expect(screen.getByTestId('handoff-still-running-note')).toHaveTextContent(
      'usage-builder is still running and will not stop on its own.'
    )
  })

  it('describes starting from a task without naming an agent', () => {
    render(<HandoffRuntimeModal isOpen={true} onClose={vi.fn()} taskId="3096" />)

    expect(screen.getByRole('dialog')).toHaveTextContent('Starts a new agent on task 3096.')
  })

  it('offers Claude, Codex, and Gemini and switches defaults cleanly when continuing from Codex', async () => {
    const onClose = vi.fn()
    mockedPost.mockResolvedValueOnce({ ok: true })
    render(
      <HandoffRuntimeModal
        isOpen={true}
        onClose={onClose}
        agentName="builder-codex"
        currentModel="gpt-6.3-astra"
      />
    )

    const aiSelect = screen.getByTestId('handoff-runtime-select') as HTMLSelectElement
    const options = Array.from(aiSelect.options).map((o) => o.value)
    expect(options).toEqual(['claude', 'codex', 'gemini'])
    expect(aiSelect.value).toBe('claude')

    fireEvent.change(aiSelect, { target: { value: 'codex' } })
    expect((screen.getByTestId('handoff-model-select') as HTMLSelectElement).value).toBe('gpt-6.3-astra')

    fireEvent.click(screen.getByTestId('confirm-handoff-btn'))
    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/agents/builder-codex/handoff-runtime', {
        target_runtime: 'codex',
        target_model: 'gpt-6.3-astra',
        task_id: undefined,
        transition_note: '',
      })
    })
  })
})
