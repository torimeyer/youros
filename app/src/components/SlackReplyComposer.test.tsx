import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SlackReplyComposer from './SlackReplyComposer'

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return {
    ...actual,
    api: {
      get: vi.fn(),
      post: vi.fn(),
    },
  }
})

import { api } from '../lib/api'

const mockedApiPost = vi.mocked(api.post)

function renderComposer(props?: Partial<React.ComponentProps<typeof SlackReplyComposer>>) {
  return render(
    <MemoryRouter>
      <SlackReplyComposer
        channelId="C123"
        ts="1234567890.000100"
        onCancel={vi.fn()}
        onSent={vi.fn()}
        {...props}
      />
    </MemoryRouter>
  )
}

describe('SlackReplyComposer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders the composer with draft and send buttons, high-contrast button text, and thread-only caption', () => {
    renderComposer()
    expect(screen.getByTestId('slack-reply-composer')).toBeInTheDocument()
    const draftBtn = screen.getByTestId('slack-draft-button')
    const sendBtn = screen.getByTestId('slack-send-button')
    expect(draftBtn).toBeInTheDocument()
    expect(sendBtn).toBeInTheDocument()
    expect(draftBtn.className).toContain('text-white')
    expect(sendBtn.className).toContain('text-white')
    expect(screen.getByTestId('slack-cancel-button')).toBeInTheDocument()
    expect(
      screen.getByText(
        'Only this Slack thread is sent to your default AI provider to draft a reply. Nothing is sent to Slack until you click Send.',
      ),
    ).toBeInTheDocument()
  })

  it('calls /slack/draft_reply with the right args and fills the textarea', async () => {
    mockedApiPost.mockImplementation((path: string) => {
      if (path.includes('/slack/draft_reply')) {
        return Promise.resolve({ ok: true, draft: 'Sounds great, thanks for the heads up.' })
      }
      return Promise.resolve({})
    })

    renderComposer()

    fireEvent.click(screen.getByTestId('slack-draft-button'))

    await waitFor(() => {
      const textarea = screen.getByLabelText('Reply body') as HTMLTextAreaElement
      expect(textarea.value).toBe('Sounds great, thanks for the heads up.')
    })

    expect(mockedApiPost).toHaveBeenCalledWith('/slack/draft_reply', {
      channel_id: 'C123',
      ts: '1234567890.000100',
    })
  })

  it('calls /slack/reply with the typed body then fires onSent', async () => {
    mockedApiPost.mockImplementation((path: string) => {
      if (path.includes('/slack/reply')) {
        return Promise.resolve({ ok: true })
      }
      return Promise.resolve({})
    })

    const onSent = vi.fn()
    renderComposer({ onSent })

    const textarea = screen.getByLabelText('Reply body') as HTMLTextAreaElement
    fireEvent.change(textarea, { target: { value: 'On it, will circle back shortly.' } })

    fireEvent.click(screen.getByTestId('slack-send-button'))

    await waitFor(() => {
      expect(onSent).toHaveBeenCalledTimes(1)
    })

    expect(mockedApiPost).toHaveBeenCalledWith('/slack/reply', {
      channel_id: 'C123',
      ts: '1234567890.000100',
      text: 'On it, will circle back shortly.',
    })
  })

  it('shows the connect AI account message and disables the draft button when no AI provider is connected', async () => {
    mockedApiPost.mockImplementation((path: string) => {
      if (path.includes('/slack/draft_reply')) {
        return Promise.resolve({
          ok: false,
          error: 'Connect an AI account in Settings to draft Slack replies.',
          needs_ai: true,
          needs_gemini: true,
        })
      }
      return Promise.resolve({})
    })

    renderComposer()

    fireEvent.click(screen.getByTestId('slack-draft-button'))

    await waitFor(() => {
      expect(screen.getByTestId('slack-needs-gemini-message')).toBeInTheDocument()
    })

    expect(screen.getByTestId('slack-needs-gemini-message').textContent).toContain(
      'Connect an AI account in Settings to enable Slack drafts.'
    )

    expect(screen.getByTestId('slack-draft-button')).toBeDisabled()
  })

  it('fires onCancel when Cancel is clicked', () => {
    const onCancel = vi.fn()
    renderComposer({ onCancel })
    fireEvent.click(screen.getByTestId('slack-cancel-button'))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })
})
