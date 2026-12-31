import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import SpecDeliveryPanel, { type SpecDeliveryDoc } from './SpecDeliveryPanel'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)
const mockedApiPatch = vi.mocked(api.patch)
const mockedApiDelete = vi.mocked(api.delete)

const basePromotedDoc: SpecDeliveryDoc = {
  path: '/Users/dev/.youros/specs/2026-12-25-sync.md',
  title: 'Cross-session spec sync',
  spec_id: 'S042',
  status: 'in-progress',
  project_id: 'repo-abc1234567',
  repo_path: '/Users/dev/code/storefront',
  target_branch: 'main',
  spec_revision: 3,
  delivery_state: 'in_progress',
}

const sampleCriteria = [
  { text: 'Repo selector saves canonical path', checked: false },
  { text: 'Copied handoff includes bearer token', checked: false },
]

describe('SpecDeliveryPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: vi.fn().mockResolvedValue(undefined),
      },
    })

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [],
          active_tokens: [],
        })
      }
      if (path === '/projects/repos') {
        return Promise.resolve({
          repos: [
            {
              name: 'storefront',
              path: '/Users/dev/code/storefront',
              canonical_repo_path: '/Users/dev/code/storefront',
              branch: 'main',
              target_branch: 'main',
            },
            {
              name: 'storefront-wt',
              path: '/Users/dev/code/storefront-wt',
              canonical_repo_path: '/Users/dev/code/storefront',
              branch: 'feat/x',
              target_branch: 'main',
            },
            {
              name: 'web-app',
              path: '/Users/dev/code/web-app',
              canonical_repo_path: '/Users/dev/code/web-app',
              branch: 'main',
              target_branch: 'main',
            },
          ],
          active_repo_path: '/Users/dev/code/web-app',
        })
      }
      return Promise.resolve({})
    })
  })

  it('shows disabled promote-first note for draft specs without spec_id and skips receipts fetch', () => {
    const draftDoc: SpecDeliveryDoc = {
      path: 'docs/draft/new-idea.md',
      title: 'New Idea',
      status: 'draft',
    }
    render(<SpecDeliveryPanel doc={draftDoc} criteria={sampleCriteria} />)

    expect(screen.getByTestId('handoff-draft-note')).toHaveTextContent(
      'Promote this draft first to get a Spec ID and copy an agent handoff.'
    )
    expect(screen.queryByTestId('copy-agent-handoff-button')).not.toBeInTheDocument()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('fetches receipts and deduplicated repos, and saves inline repo and target branch via PATCH', async () => {
    const onUpdated = vi.fn()
    mockedApiPatch.mockResolvedValue({ ok: true })

    render(
      <SpecDeliveryPanel
        doc={basePromotedDoc}
        criteria={sampleCriteria}
        onUpdated={onUpdated}
      />
    )

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs/by-id/S042/receipts')
      expect(mockedApiGet).toHaveBeenCalledWith('/projects/repos')
    })

    const repoSelect = screen.getByTestId('spec-repo-select') as HTMLSelectElement
    // Duplicate worktree pointing to same canonical_repo_path should be deduplicated
    const optionValues = Array.from(repoSelect.options).map((o) => o.value)
    expect(optionValues).toContain('/Users/dev/code/storefront')
    expect(optionValues).toContain('/Users/dev/code/web-app')
    expect(optionValues).not.toContain('/Users/dev/code/storefront-wt')

    fireEvent.change(repoSelect, { target: { value: '/Users/dev/code/web-app' } })
    const branchInput = screen.getByTestId('spec-target-branch-input') as HTMLInputElement
    fireEvent.change(branchInput, { target: { value: 'release' } })

    fireEvent.click(screen.getByTestId('save-repo-link-button'))

    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith('/specs/by-id/S042/repo', {
        repo_path: '/Users/dev/code/web-app',
        target_branch: 'release',
      })
    })
    expect(onUpdated).toHaveBeenCalled()
  })

  it('mints scoped handoff token, copies full self-contained prompt with live origin, and shows Copied handoff feedback', async () => {
    mockedApiPost.mockResolvedValue({
      token: 'yos_spec_secret_token_123',
      token_id: 'tok_abcdef01',
      spec_id: 'S042',
      role: 'implement',
      expires_at: '2026-12-31T00:00:00Z',
    })

    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

    const copyBtn = await screen.findByTestId('copy-agent-handoff-button')
    fireEvent.click(copyBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/by-id/S042/handoff-token', {
        role: 'implement',
      })
    })

    await waitFor(() => {
      expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(1)
    })

    const copiedText = vi.mocked(navigator.clipboard.writeText).mock.calls[0][0]
    expect(copiedText).toContain('S042')
    expect(copiedText).toContain('Cross-session spec sync')
    expect(copiedText).toContain('/Users/dev/.youros/specs/2026-12-25-sync.md')
    expect(copiedText).toContain('/Users/dev/code/storefront')
    expect(copiedText).toContain('main')
    expect(copiedText).toContain('3')
    expect(copiedText).toContain('ac_1')
    expect(copiedText).toContain('ac_2')
    expect(copiedText).toContain('yos_spec_secret_token_123')
    expect(copiedText).toContain(`${window.location.origin}/api/specs/by-id/S042/report`)
    expect(copiedText).toContain('Authorization: Bearer yos_spec_secret_token_123')
    expect(copiedText).toContain('Closes S042')
    expect(copiedText).toMatch(/worktree/i)
    expect(copiedText).toMatch(/never merge, push, deploy, or restart/i)
    expect(copiedText).toMatch(/unreachable/i)

    expect(screen.getByText(/Copied handoff/i)).toBeInTheDocument()
  })

  it('renders chronological delivery timeline with short SHA, branch, source, evidence pills, test results, criteria chips, Confirm Complete, and Revoke tokens', async () => {
    const onUpdated = vi.fn()
    mockedApiPost.mockResolvedValue({ ok: true, status: 'complete' })
    mockedApiDelete.mockResolvedValue({ revoked: 2 })

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'ready_for_review',
          spec_revision: 3,
          active_tokens: [
            { token_id: 'tok_1', role: 'implement', created_at: '2026-12-25T10:00:00Z' },
            { token_id: 'tok_2', role: 'review', created_at: '2026-12-25T11:00:00Z' },
          ],
          receipts: [
            {
              receipt_id: 'rcpt_2',
              commit_sha: 'abcdef1234567890abcdef1234567890abcdef12',
              branch: 'feat/spec-sync',
              source: 'claude-code',
              role: 'implement',
              reported_at: '2026-12-25T12:00:00Z',
              summary: 'Implemented delivery panel and unit tests',
              test_results: '18 passed, 0 failed',
              evidence_source: 'agent_reported',
              delivery_event: 'implementation_reported',
              criteria_reported: [
                { criterion_id: 'ac_1', passed: true, evidence: 'SpecDeliveryPanel.test.tsx green' },
              ],
            },
            {
              receipt_id: 'rcpt_1',
              commit_sha: '1122334455667788990011223344556677889900',
              branch: 'feat/spec-sync',
              source: 'git-scanner',
              reported_at: '2026-12-25T11:00:00Z',
              summary: 'Initial commit detected',
              evidence_source: 'git_detected',
              delivery_event: 'progress',
              criteria_reported: [],
            },
          ],
        })
      }
      if (path === '/projects/repos') {
        return Promise.resolve({ repos: [] })
      }
      return Promise.resolve({})
    })

    render(
      <SpecDeliveryPanel
        doc={{ ...basePromotedDoc, delivery_state: 'ready_for_review' }}
        criteria={sampleCriteria}
        onUpdated={onUpdated}
      />
    )

    const items = await screen.findAllByTestId('delivery-receipt-item')
    expect(items).toHaveLength(2)

    // Chronological order: 11:00 (rcpt_1) comes before 12:00 (rcpt_2)
    expect(items[0].textContent).toContain('1122334')
    expect(items[0].textContent).toContain('Git detected')
    expect(items[1].textContent).toContain('abcdef1')
    expect(items[1].textContent).toContain('Agent reported')
    expect(items[1].textContent).toContain('feat/spec-sync')
    expect(items[1].textContent).toContain('claude-code')
    expect(items[1].textContent).toContain('Implemented delivery panel and unit tests')
    expect(items[1].textContent).toContain('18 passed, 0 failed')
    expect(items[1].textContent).toContain('ac_1')

    // Confirm Complete button calls POST /specs/{encodedPath}/complete
    const confirmBtn = screen.getByTestId('confirm-complete-button')
    expect(confirmBtn).toHaveTextContent('Confirm Complete')
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/specs//Users/dev/.youros/specs/2026-12-25-sync.md/complete',
        { archive: false }
      )
    })
    expect(onUpdated).toHaveBeenCalled()

    // Revoke handoff tokens (2)
    const revokeBtn = screen.getByTestId('revoke-handoff-tokens-button')
    expect(revokeBtn).toHaveTextContent('Revoke handoff tokens (2)')
    fireEvent.click(revokeBtn)

    await waitFor(() => {
      expect(mockedApiDelete).toHaveBeenCalledWith('/specs/by-id/S042/handoff-tokens')
    })

    await waitFor(() => {
      expect(screen.queryByTestId('revoke-handoff-tokens-button')).not.toBeInTheDocument()
    })
  })

  it('hides Copy agent handoff and Confirm Complete when spec is already complete', async () => {
    render(
      <SpecDeliveryPanel
        doc={{ ...basePromotedDoc, status: 'complete', delivery_state: 'complete' }}
        criteria={sampleCriteria}
      />
    )

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs/by-id/S042/receipts')
    })

    expect(screen.queryByTestId('copy-agent-handoff-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('confirm-complete-button')).not.toBeInTheDocument()
  })

  it('saves an unsaved repository choice before minting, so the handoff matches the linked repo', async () => {
    const order: string[] = []
    mockedApiPatch.mockImplementation(() => {
      order.push('link')
      return Promise.resolve({ ok: true })
    })
    mockedApiPost.mockImplementation(() => {
      order.push('mint')
      return Promise.resolve({
        token: 'yos_spec_t',
        spec_revision: 4,
        repo_path: '/Users/dev/code/web-app',
        target_branch: 'main',
      })
    })
    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)
    const select = await screen.findByTestId('spec-repo-select')
    await waitFor(() => expect((select as HTMLSelectElement).options.length).toBeGreaterThan(2))
    fireEvent.change(select, { target: { value: '/Users/dev/code/web-app' } })
    fireEvent.click(screen.getByTestId('copy-agent-handoff-button'))

    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(1))
    expect(order).toEqual(['link', 'mint'])
    expect(mockedApiPatch).toHaveBeenCalledWith('/specs/by-id/S042/repo', {
      repo_path: '/Users/dev/code/web-app',
      target_branch: 'main',
    })
    const copied = vi.mocked(navigator.clipboard.writeText).mock.calls[0][0]
    expect(copied).toContain('Canonical repository: /Users/dev/code/web-app')
    expect(copied).not.toContain('storefront')
  })

  it('tells the agent how to recover from a revision conflict', async () => {
    mockedApiPost.mockResolvedValue({ token: 'yos_spec_t', spec_revision: 3 })
    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)
    fireEvent.click(await screen.findByTestId('copy-agent-handoff-button'))
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(1))
    expect(mockedApiPatch).not.toHaveBeenCalled()
    const copied = vi.mocked(navigator.clipboard.writeText).mock.calls[0][0]
    expect(copied).toMatch(/409/)
    expect(copied).toMatch(/current_revision/)
    expect(copied).toMatch(/receipt_id/)
  })

  it('says when progress could not be read instead of looking unstarted', async () => {
    mockedApiGet.mockImplementation((path: string) =>
      Promise.resolve(
        path === '/projects/repos'
          ? { repos: [] }
          : { delivery_state: 'unstarted', receipts: [], progress_unavailable: true }
      )
    )
    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)
    expect(await screen.findByText('Some progress for this plan could not be read')).toBeInTheDocument()
    expect(screen.queryByText('No delivery activity recorded yet.')).not.toBeInTheDocument()
  })
})
