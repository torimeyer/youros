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
import { resetHostPlatformCacheForTests } from '../lib/hostPlatformCopy'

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
    resetHostPlatformCacheForTests()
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

  it('renders unified next_step card, task_counts, and 44px action buttons from server receipts', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [
            {
              receipt_id: 'r1',
              source: 'Claude',
              role: 'implement',
              summary: 'Built practice isolation',
              test_results: '12 of 12 passed',
              reported_at: '2026-12-31T10:00:00Z',
            },
          ],
          active_tokens: [],
          task_counts: {
            total: 3,
            completed: 2,
            open: 1,
            has_linked_tasks: true,
            label: '2 of 3',
          },
          next_step: {
            row: 5,
            kind: 'review_finding',
            status_label: 'Needs attention',
            summary: "resolve the reviewer's finding and rerun the affected checks.",
            actions: ['resume_work', 'choose_ai', 'view_evidence'],
          },
          delivery_report: {
            title: 'Cross-session spec sync',
            spec_id: 'S042',
            goal: 'Keep plan progress in sync across tools.',
            status_label: 'Needs attention',
            generated_at: '2026-12-31T10:05:00Z',
            checks: [
              { id: 'ac_1', text: 'Repo selector saves canonical path', status: 'verified', evidence: '12 of 12 passed' },
            ],
            findings: [{ summary: 'Missing null guard on reload', status: 'open' }],
            repairs: [],
            open_items: ['ac_2'],
          },
        })
      }
      if (path === '/projects/repos') {
        return Promise.resolve({ repos: [] })
      }
      return Promise.resolve({})
    })

    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

    const card = await screen.findByTestId('spec-next-step-card')
    expect(card).toHaveTextContent('Needs attention')
    expect(card).toHaveTextContent("Next: resolve the reviewer's finding and rerun the affected checks.")
    expect(screen.getByTestId('spec-task-counts')).toHaveTextContent('2 of 3')

    const resumeBtn = screen.getByTestId('resume-work-button')
    const chooseAiBtn = screen.getByTestId('choose-ai-button')
    const evidenceBtn = screen.getByTestId('view-evidence-button')
    expect(resumeBtn.className).toContain('min-h-[44px]')
    expect(chooseAiBtn.className).toContain('min-h-[44px]')
    expect(evidenceBtn.className).toContain('min-h-[44px]')
  })

  it('shows No linked tasks when task_counts total is zero and shows active owner instead of Resume when someone owns the work', async () => {
    const onOpenAgent = vi.fn()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [],
          task_counts: {
            total: 0,
            completed: 0,
            open: 0,
            has_linked_tasks: false,
            label: 'No linked tasks',
          },
          next_step: {
            row: 3,
            kind: 'active_owner',
            status_label: 'In progress',
            summary: 'builder-claude-1 is working on this plan.',
            actions: ['open_owner', 'view_evidence'],
            active_owner: 'builder-claude-1',
          },
        })
      }
      if (path === '/projects/repos') return Promise.resolve({ repos: [] })
      return Promise.resolve({})
    })

    render(
      <SpecDeliveryPanel
        doc={basePromotedDoc}
        criteria={sampleCriteria}
        onOpenAgent={onOpenAgent}
      />
    )

    expect(await screen.findByTestId('spec-task-counts')).toHaveTextContent('No linked tasks')
    expect(screen.queryByTestId('resume-work-button')).not.toBeInTheDocument()
    const openOwnerBtn = screen.getByTestId('open-active-owner-button')
    expect(openOwnerBtn).toHaveTextContent('builder-claude-1')
    fireEvent.click(openOwnerBtn)
    expect(onOpenAgent).toHaveBeenCalledWith('builder-claude-1')
  })

  it('keeps progress and next_step visible when /projects/repos is refused with 403, and shows Continue on Mac on view/interact phones', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [],
          next_step: {
            row: 6,
            kind: 'interrupted',
            status_label: 'Interrupted',
            summary: 'Resume in the same folder.',
            actions: ['resume_work', 'choose_ai', 'view_evidence'],
          },
        })
      }
      if (path === '/projects/repos') {
        const err = Object.assign(new Error('Forbidden'), { status: 403 })
        return Promise.reject(err)
      }
      if (path === '/remote-access/session') {
        return Promise.resolve({
          is_remote: true,
          authenticated: true,
          permission: 'view',
          platform_label: 'Mac',
        })
      }
      return Promise.resolve({})
    })

    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

    const card = await screen.findByTestId('spec-next-step-card')
    expect(card).toHaveTextContent('Interrupted')
    expect(card).toHaveTextContent('Next: Resume in the same folder.')
    expect(screen.getByTestId('continue-on-mac-notice')).toHaveTextContent('Continue on Mac')
    expect(screen.queryByTestId('resume-work-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('choose-ai-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('copy-agent-handoff-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('save-repo-link-button')).not.toBeInTheDocument()
    expect(screen.getByTestId('view-evidence-button')).toBeInTheDocument()
  })

  it.each([
    ['Windows', 'Continue on Windows'],
    ['Linux', 'Continue on Linux'],
    [null, 'Continue on this computer'],
  ] as const)(
    'shows honest Continue on host notice on read-only phones when platform_label=%s',
    async (platformLabel, expectedNotice) => {
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/specs/by-id/S042/receipts') {
          return Promise.resolve({
            spec_id: 'S042',
            delivery_state: 'in_progress',
            spec_revision: 3,
            receipts: [],
            next_step: {
              row: 6,
              kind: 'interrupted',
              status_label: 'Interrupted',
              summary: 'Resume in the same folder.',
              actions: ['resume_work', 'choose_ai', 'view_evidence'],
            },
          })
        }
        if (path === '/projects/repos') {
          const err = Object.assign(new Error('Forbidden'), { status: 403 })
          return Promise.reject(err)
        }
        if (path === '/remote-access/session') {
          return Promise.resolve({
            is_remote: true,
            authenticated: true,
            permission: 'view',
            ...(platformLabel !== null ? { platform_label: platformLabel } : {}),
          })
        }
        return Promise.resolve({})
      })

      render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

      const notice = await screen.findByTestId('continue-on-mac-notice')
      expect(notice).toHaveTextContent(expectedNotice)
      expect(notice).not.toHaveTextContent(/Continue on Mac/i)
      expect(mockedApiGet).not.toHaveBeenCalledWith('/secrets/approval/status')
    },
  )

  it('clears old next_step immediately when switching plans and ignores late replies from the previous plan', async () => {
    let resolveFirstPlan!: (v: unknown) => void
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return new Promise((r) => {
          resolveFirstPlan = r
        })
      }
      if (path === '/specs/by-id/S099/receipts') {
        return Promise.resolve({
          spec_id: 'S099',
          delivery_state: 'ready_for_review',
          spec_revision: 1,
          receipts: [],
          next_step: {
            row: 10,
            kind: 'ready_to_accept',
            status_label: 'Ready to accept',
            summary: 'Look over the evidence and accept.',
            actions: ['view_evidence'],
          },
        })
      }
      return Promise.resolve({ repos: [] })
    })

    const { rerender } = render(
      <SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />
    )

    const secondDoc: SpecDeliveryDoc = {
      ...basePromotedDoc,
      path: '/Users/dev/.youros/specs/2026-12-31-second.md',
      title: 'Second plan',
      spec_id: 'S099',
    }
    rerender(<SpecDeliveryPanel doc={secondDoc} criteria={sampleCriteria} />)

    expect(await screen.findByText(/Look over the evidence and accept\./)).toBeInTheDocument()

    // Late reply from S042 arrives after S099 is already rendered: must be ignored.
    resolveFirstPlan({
      spec_id: 'S042',
      delivery_state: 'in_progress',
      spec_revision: 3,
      receipts: [],
      next_step: {
        row: 5,
        kind: 'review_finding',
        status_label: 'Stale advice from S042',
        summary: 'Old S042 finding must never appear on S099.',
        actions: ['resume_work'],
      },
    })

    await waitFor(() => {
      expect(screen.getByText(/Look over the evidence and accept\./)).toBeInTheDocument()
    })
    expect(screen.queryByText(/Old S042 finding/)).not.toBeInTheDocument()
  })

  it('displays outside work (uncommitted files, unlinked commits with Link/Unlink, reported tests, and fresh review offer)', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [
            {
              receipt_id: 'rcpt-human-1',
              commit_sha: '9988776655443322110099887766554433221100',
              summary: 'Hand-linked fix',
              evidence_source: 'human_linked',
              reported_at: '2026-12-31T09:00:00Z',
            },
          ],
          outside_work: {
            uncommitted_changes: {
              count: 2,
              files: [
                { path: 'src/practice.ts', status: 'modified' },
                { path: 'src/practice.test.ts', status: 'untracked' },
              ],
            },
            unlinked_commits: [
              {
                sha: '1234567890abcdef1234567890abcdef12345678',
                short_sha: '1234567',
                message: 'Fix practice isolation edge case',
              },
            ],
            reported_tests: [],
            needs_fresh_review: true,
            latest_review_agent: 'reviewer-codex-1',
          },
        })
      }
      return Promise.resolve({ repos: [] })
    })
    mockedApiPost.mockResolvedValue({ ok: true })

    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

    const outside = await screen.findByTestId('outside-work-section')
    expect(outside).toHaveTextContent('2 uncommitted files')
    expect(outside).toHaveTextContent('src/practice.ts')
    expect(outside).toHaveTextContent('Found, not linked')
    expect(outside).toHaveTextContent('Fix practice isolation edge case')
    expect(screen.getByTestId('fresh-review-banner')).toBeInTheDocument()

    // Link commit without marking criteria verified
    fireEvent.click(screen.getByTestId('link-commit-1234567'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/by-id/S042/commits/link', {
        commit_sha: '1234567890abcdef1234567890abcdef12345678',
      })
    })

    // Unlink human-linked commit
    fireEvent.click(screen.getByTestId('unlink-commit-9988776'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/by-id/S042/commits/unlink', {
        commit_sha: '9988776655443322110099887766554433221100',
      })
    })

    // Report tests run in Terminal
    fireEvent.click(screen.getByTestId('report-tests-button'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/by-id/S042/reported-tests', {
        note: 'I ran the tests',
      })
    })
  })

  it('Resume work opens running agent without starting another when already_running is true, and stops for confirmation when worktree is missing', async () => {
    const onOpenAgent = vi.fn()
    let previewMode: 'running' | 'missing_folder' = 'running'

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 4,
          receipts: [],
          next_step: {
            row: 6,
            kind: 'interrupted',
            status_label: 'Interrupted',
            summary: 'Resume in the same folder.',
            actions: ['resume_work', 'choose_ai', 'view_evidence'],
          },
        })
      }
      if (path.startsWith('/specs/by-id/S042/resume-preview')) {
        if (previewMode === 'running') {
          return Promise.resolve({
            already_running: true,
            active_agent: 'builder-still-active',
          })
        }
        return Promise.resolve({
          already_running: false,
          worktree_missing: true,
          last_known_commit: 'cafe1234',
          goal: 'Finish spec sync',
          spec_revision: 4,
          open_findings: ['Handle missing folder cleanly'],
          outstanding_checks: ['ac_2: Copied handoff includes bearer token'],
          uncommitted_files: [{ path: 'src/sync.ts', status: 'modified' }],
        })
      }
      return Promise.resolve({ repos: [] })
    })
    mockedApiPost.mockResolvedValue({ ok: true, agent: 'resumed-agent-1' })

    render(
      <SpecDeliveryPanel
        doc={basePromotedDoc}
        criteria={sampleCriteria}
        onOpenAgent={onOpenAgent}
      />
    )

    const resumeBtn = await screen.findByTestId('resume-work-button')
    fireEvent.click(resumeBtn)

    await waitFor(() => {
      expect(onOpenAgent).toHaveBeenCalledWith('builder-still-active')
    })
    expect(screen.queryByTestId('handoff-runtime-modal')).not.toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()

    // Now test missing folder: must warn, show last commit, and block start until user confirms
    previewMode = 'missing_folder'
    fireEvent.click(resumeBtn)

    const warning = await screen.findByTestId('worktree-missing-warning')
    expect(warning).toHaveTextContent('cafe1234')
    expect(screen.getByTestId('resume-context-preview')).toHaveTextContent('src/sync.ts')

    const confirmBtn = screen.getByTestId('confirm-handoff-btn')
    expect(confirmBtn).toBeDisabled()

    fireEvent.click(screen.getByTestId('confirm-missing-worktree-checkbox'))
    expect(confirmBtn).not.toBeDisabled()
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/specs/by-id/S042/resume',
        expect.objectContaining({
          preview: false,
          confirm_recreate_from_commit: true,
          approved_new_ai_context: true,
          request_id: expect.any(String),
        })
      )
    })
  })

  it('View evidence opens private delivery report and strips keys and private folder paths from saved local copy', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'ready_for_review',
          spec_revision: 3,
          active_tokens: [{ token_id: 'tok_secret', role: 'implement' }],
          repo_path: '/Users/alex/private-repo/storefront',
          receipts: [],
          next_step: {
            row: 10,
            kind: 'ready_to_accept',
            status_label: 'Ready to accept',
            summary: 'Look over the evidence and accept.',
            actions: ['view_evidence'],
          },
          delivery_report: {
            title: 'Cross-session spec sync',
            spec_id: 'S042',
            goal: 'Sync progress in /Users/alex/private-repo/storefront with Bearer yos_secret_handoff_999',
            status_label: 'Ready to accept',
            generated_at: '2026-12-31T12:00:00Z',
            checks: [
              {
                id: 'ac_1',
                text: 'Repo selector works',
                status: 'verified',
                evidence: `Ran vitest in /Users/alex/private-repo/storefront with key ${'sk-' + 'ant-secret12345'}`,
              },
              {
                id: 'ac_2',
                text: 'Terminal note check',
                status: 'unverified',
                evidence: 'Reported in Terminal',
              },
            ],
            findings: [{ summary: 'Resolved null check', status: 'resolved' }],
            repairs: [{ agent: 'claude-repair-1', summary: 'Added guard' }],
            open_items: ['Final human sign-off'],
            secret_token_leak: 'yos_should_never_be_copied',
          },
        })
      }
      return Promise.resolve({ repos: [] })
    })

    let capturedBlobText = ''
    const OriginalBlob = globalThis.Blob
    const blobSpy = vi.spyOn(globalThis, 'Blob').mockImplementation(function (
      parts?: BlobPart[],
      options?: BlobPropertyBag
    ) {
      if (Array.isArray(parts)) {
        capturedBlobText = parts.map((p) => String(p)).join('')
      }
      return new OriginalBlob(parts, options)
    } as unknown as typeof Blob)

    const origCreateObjectURL = URL.createObjectURL
    const origRevokeObjectURL = URL.revokeObjectURL
    URL.createObjectURL = vi.fn(() => 'blob:mock-report')
    URL.revokeObjectURL = vi.fn()

    try {
      render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

      // Cannot save before opening the report first
      expect(screen.queryByTestId('save-delivery-report-button')).not.toBeInTheDocument()

      fireEvent.click(await screen.findByTestId('view-evidence-button'))

      const drawer = await screen.findByTestId('delivery-report-drawer')
      expect(drawer).toHaveTextContent('Unverified')
      expect(drawer).toHaveTextContent('Resolved null check')
      expect(drawer).toHaveTextContent('Added guard')
      expect(drawer).toHaveTextContent('Final human sign-off')
      expect(drawer.textContent).not.toContain('/Users/alex')
      expect(drawer.textContent).not.toContain('yos_secret_handoff_999')
      expect(drawer.textContent).not.toContain('sk-' + 'ant-secret12345')

      fireEvent.click(screen.getByTestId('save-delivery-report-button'))

      expect(capturedBlobText).toContain('Cross-session spec sync')
      expect(capturedBlobText).toContain('Unverified')
      expect(capturedBlobText).not.toContain('/Users/alex')
      expect(capturedBlobText).not.toContain('yos_secret_handoff_999')
      expect(capturedBlobText).not.toContain('yos_should_never_be_copied')
      expect(capturedBlobText).not.toContain('sk-' + 'ant-secret12345')
      expect(capturedBlobText).not.toContain('/Users/dev/code/storefront')
    } finally {
      blobSpy.mockRestore()
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevokeObjectURL
    }
  })

  it('Choose AI asks again before sending project context to a different AI and posts to /resume', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/by-id/S042/receipts') {
        return Promise.resolve({
          spec_id: 'S042',
          delivery_state: 'in_progress',
          spec_revision: 3,
          receipts: [
            {
              receipt_id: 'r-claude',
              source: 'claude-code',
              role: 'implement',
              summary: 'Started implementation',
              reported_at: '2026-12-31T09:00:00Z',
            },
          ],
          next_step: {
            row: 6,
            kind: 'interrupted',
            status_label: 'Interrupted',
            summary: 'Resume in the same folder.',
            actions: ['resume_work', 'choose_ai', 'view_evidence'],
          },
        })
      }
      if (path.startsWith('/specs/by-id/S042/resume-preview')) {
        return Promise.resolve({
          already_running: false,
          worktree_missing: false,
          goal: 'Cross-session spec sync',
          spec_revision: 3,
          open_findings: [],
          outstanding_checks: ['ac_1'],
        })
      }
      return Promise.resolve({ repos: [] })
    })
    mockedApiPost.mockResolvedValue({ ok: true, agent: 'codex-resumed-1' })

    render(<SpecDeliveryPanel doc={basePromotedDoc} criteria={sampleCriteria} />)

    fireEvent.click(await screen.findByTestId('choose-ai-button'))

    const dialog = await screen.findByTestId('handoff-runtime-modal')
    expect(dialog).toBeInTheDocument()
    expect(dialog.textContent).not.toMatch(/runtime|needle|hand ?off/i)

    const confirmBtn = screen.getByTestId('confirm-handoff-btn')
    expect(confirmBtn).toBeDisabled()

    fireEvent.click(screen.getByTestId('approve-new-ai-context-checkbox'))
    expect(confirmBtn).not.toBeDisabled()
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/specs/by-id/S042/resume',
        expect.objectContaining({
          preview: false,
          target_runtime: 'codex',
          approved_new_ai_context: true,
        })
      )
    })
  })
})
