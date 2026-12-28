import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import ReviewGate, { type ReviewRecord } from './ReviewGate'
import Agents from '../pages/Agents'
import Specs from '../pages/Specs'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>()
  return {
    ...actual,
    apiFetch: vi.fn(),
    api: {
      get: vi.fn(),
      post: vi.fn(),
      put: vi.fn(),
      patch: vi.fn(),
      delete: vi.fn(),
    },
  }
})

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

import { api, apiFetch } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)
const mockedApiFetch = vi.mocked(apiFetch)

function makeRecord(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    id: 'rev-1',
    repo_path: '/tmp/repo',
    branch_name: 'feat/test-branch',
    task_id: '42',
    spec_path: 'docs/spec/test.md',
    state: 'approved',
    reason: null,
    revisions_used: 0,
    max_revisions: 2,
    reviewer_runtime: 'codex',
    builder_runtime: 'claude',
    same_provider: false,
    rounds: [
      {
        head_sha: 'abc1234',
        merge_base_sha: 'base000',
        builder_agent: 'builder-42',
        reviewer_runtime: 'codex',
        requirements_hash: 'hash1',
        requirements: [
          {
            id: 'req-1',
            text: 'All tests pass',
            result: 'met',
            evidence: 'app/src/foo.test.ts:12',
          },
          {
            id: 'req-2',
            text: 'Error state is visible',
            result: 'not_met',
            evidence: 'app/src/foo.tsx:44',
          },
          {
            id: 'req-3',
            text: 'Mobile layout does not zoom',
            result: 'cannot_tell',
            evidence: 'app/src/foo.tsx:88',
          },
        ],
        findings: [
          {
            blocking: true,
            file: 'app/src/foo.tsx',
            line: 44,
            message: 'Missing inline error message when save fails.',
          },
          {
            blocking: false,
            file: 'app/src/foo.tsx',
            line: null,
            message: 'Consider renaming helper for clarity.',
          },
        ],
        outcome: 'approved',
        reason: null,
        created_at: '2026-12-27T12:00:00Z',
      },
    ],
    override: null,
    updated_at: '2026-12-27T12:01:00Z',
    ...overrides,
  }
}

describe('ReviewGate', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders nothing and reports null when GET /agents/{name}/review returns null, empty object, or rejects', async () => {
    const onState = vi.fn()
    mockedApiGet.mockResolvedValueOnce(null)

    const { container, rerender } = render(
      <ReviewGate agentName="builder-1" onReviewStateChange={onState} />
    )

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/agents/builder-1/review')
    })
    expect(container.firstChild).toBeNull()
    expect(onState).toHaveBeenCalledWith(null)

    mockedApiGet.mockResolvedValueOnce({})
    rerender(<ReviewGate agentName="builder-2" onReviewStateChange={onState} />)
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/agents/builder-2/review')
    })
    expect(container.firstChild).toBeNull()

    mockedApiGet.mockRejectedValueOnce(new Error('network error'))
    rerender(<ReviewGate agentName="builder-3" onReviewStateChange={onState} />)
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/agents/builder-3/review')
    })
    expect(container.firstChild).toBeNull()
  })

  it('renders reviewing state with reviewer name, same-provider badge, and polls every 4s until resolved', async () => {
    vi.useFakeTimers()
    const reviewing = makeRecord({
      state: 'reviewing',
      reviewer_runtime: 'codex',
      same_provider: true,
      rounds: [],
    })
    const approved = makeRecord({
      state: 'approved',
      reviewer_runtime: 'codex',
      same_provider: true,
    })
    mockedApiGet
      .mockResolvedValueOnce(reviewing)
      .mockResolvedValueOnce(approved)

    render(<ReviewGate agentName="builder-42" />)

    await act(async () => {
      await Promise.resolve()
    })

    expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Being reviewed by Codex')
    expect(screen.getByTestId('review-gate-same-provider')).toHaveTextContent('Same AI, fresh session')
    expect(screen.getByTestId('review-gate-merge-anyway-btn')).toBeInTheDocument()

    await act(async () => {
      vi.advanceTimersByTime(4000)
      await Promise.resolve()
    })

    expect(mockedApiGet).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Approved')

    // No further polling once approved
    await act(async () => {
      vi.advanceTimersByTime(12000)
      await Promise.resolve()
    })
    expect(mockedApiGet).toHaveBeenCalledTimes(2)
  })

  it('renders revising status in plain language', async () => {
    mockedApiGet.mockResolvedValueOnce(
      makeRecord({ state: 'revising', reviewer_runtime: 'gemini', rounds: [] })
    )

    render(<ReviewGate agentName="builder-42" />)

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent(
        'Changes needed. Sending back to builder'
      )
    })
  })

  it('renders needs_you with reason, requirements with Met/Not met/Could not tell, findings with Blocking label, and Run review again', async () => {
    const needsYou = makeRecord({
      state: 'needs_you',
      reason: 'Reached max automatic revisions (2 of 2).',
    })
    const rerunResult = makeRecord({
      state: 'reviewing',
      reviewer_runtime: 'claude',
      rounds: [],
    })
    mockedApiGet.mockResolvedValueOnce(needsYou)
    mockedApiPost.mockResolvedValueOnce(rerunResult)

    const onState = vi.fn()
    render(<ReviewGate agentName="builder-42" onReviewStateChange={onState} />)

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Needs you')
    })
    expect(screen.getByTestId('review-gate-reason')).toHaveTextContent(
      'Reached max automatic revisions (2 of 2).'
    )

    const reqList = screen.getByTestId('review-gate-requirements')
    expect(reqList).toHaveTextContent('Met')
    expect(reqList).toHaveTextContent('Not met')
    expect(reqList).toHaveTextContent('Could not tell')
    expect(reqList).toHaveTextContent('All tests pass')
    expect(reqList).toHaveTextContent('app/src/foo.test.ts:12')
    expect(reqList).toHaveTextContent('app/src/foo.tsx:44')

    const findingsList = screen.getByTestId('review-gate-findings')
    expect(findingsList).toHaveTextContent('Blocking')
    expect(findingsList).toHaveTextContent('app/src/foo.tsx:44')
    expect(findingsList).toHaveTextContent('Missing inline error message when save fails.')
    expect(findingsList).toHaveTextContent('Consider renaming helper for clarity.')

    const rerunBtn = screen.getByTestId('review-gate-rerun-btn')
    fireEvent.click(rerunBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/agents/builder-42/review', {})
    })
    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Being reviewed by Claude')
    })
  })

  it('requires a non-empty reason in Merge anyway override form and posts to /agents/{name}/review/override', async () => {
    const needsYou = makeRecord({
      state: 'needs_you',
      reason: 'One requirement could not be verified.',
    })
    const overridden = makeRecord({
      state: 'needs_you',
      override: {
        head_sha: 'abc1234',
        reason: 'Verified manually on iOS Simulator',
        actor: 'user',
        created_at: '2026-12-27T12:05:00Z',
      },
    })
    mockedApiGet.mockResolvedValueOnce(needsYou)
    mockedApiPost.mockResolvedValueOnce(overridden)

    const onOverrideRecorded = vi.fn()
    const onState = vi.fn()
    render(
      <ReviewGate
        agentName="builder-42"
        onReviewStateChange={onState}
        onOverrideRecorded={onOverrideRecorded}
      />
    )

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-merge-anyway-btn')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('review-gate-merge-anyway-btn'))

    const textarea = screen.getByTestId('review-gate-override-reason')
    expect(textarea.className).toContain('text-base')

    const submitBtn = screen.getByTestId('review-gate-override-submit')
    expect(submitBtn).toBeDisabled()

    fireEvent.change(textarea, { target: { value: '   ' } })
    expect(submitBtn).toBeDisabled()

    fireEvent.change(textarea, { target: { value: 'Verified manually on iOS Simulator' } })
    expect(submitBtn).not.toBeDisabled()

    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/agents/builder-42/review/override', {
        reason: 'Verified manually on iOS Simulator',
      })
    })
    await waitFor(() => {
      expect(screen.getByTestId('review-gate-override')).toHaveTextContent('Override recorded')
    })
    expect(screen.getByTestId('review-gate-override')).toHaveTextContent(
      'Verified manually on iOS Simulator'
    )
    expect(screen.getByTestId('review-gate-override')).toHaveTextContent('user')
    expect(onOverrideRecorded).toHaveBeenCalledWith(overridden)
    expect(screen.queryByTestId('review-gate-merge-anyway-btn')).not.toBeInTheDocument()
  })

  it('displays merged state cleanly without Merge anyway button', async () => {
    mockedApiGet.mockResolvedValueOnce(makeRecord({ state: 'merged', rounds: [] }))

    render(<ReviewGate agentName="builder-42" />)

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Merged')
    })
    expect(screen.queryByTestId('review-gate-merge-anyway-btn')).not.toBeInTheDocument()
  })

  it('expands inline diff hunk when clicking a finding or requirement location, supports Browse all changed files, and surfaces secret-paused notice', async () => {
    const rec = makeRecord({ state: 'needs_you', reason: 'Blocking issue found.' })
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/agents/builder-42/review') {
        return Promise.resolve(rec)
      }
      if (path === '/agents/builder-42/review/diff?file=app%2Fsrc%2Ffoo.tsx&line=44') {
        return Promise.resolve({
          head_sha: 'abc1234',
          merge_base_sha: 'base000',
          files: [
            {
              path: 'app/src/foo.tsx',
              hunks: [
                {
                  header: '@@ -42,3 +42,4 @@',
                  old_start: 42,
                  new_start: 42,
                  diff: '@@ -42,3 +42,4 @@\n const save = () => {\n-  return false\n+  return showError()\n }',
                },
              ],
            },
          ],
        })
      }
      if (path === '/agents/builder-42/review/diff?file=app%2Fsrc%2Ffoo.test.ts&line=12') {
        return Promise.resolve({
          head_sha: 'abc1234',
          merge_base_sha: 'base000',
          files: [
            {
              path: 'app/src/foo.test.ts',
              hunks: [
                {
                  header: '@@ -10,2 +10,3 @@',
                  old_start: 10,
                  new_start: 10,
                  diff: '@@ -10,2 +10,3 @@\n+expect(ok).toBe(true)',
                },
              ],
            },
          ],
        })
      }
      if (path === '/agents/builder-42/review/diff') {
        return Promise.resolve({
          head_sha: 'abc1234',
          merge_base_sha: 'base000',
          blocked_secret_files: ['.env.local'],
          files: [
            {
              path: 'app/src/foo.tsx',
              hunks: [
                {
                  header: '@@ -42,3 +42,4 @@',
                  old_start: 42,
                  new_start: 42,
                  diff: '@@ -42,3 +42,4 @@\n+  return showError()',
                },
              ],
            },
          ],
        })
      }
      return Promise.resolve({})
    })

    render(<ReviewGate agentName="builder-42" />)

    const findingToggle = await screen.findByTestId('review-gate-diff-toggle-finding-0')
    fireEvent.click(findingToggle)

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith(
        '/agents/builder-42/review/diff?file=app%2Fsrc%2Ffoo.tsx&line=44',
      )
    })
    const inlineDiffBox = await screen.findByTestId('review-gate-inline-diff')
    expect(inlineDiffBox).toHaveTextContent('+  return showError()', { normalizeWhitespace: false })

    // Verify light-mode readable diff styling (no dark-only bg-green-950 without dark: prefix)
    const diffLines = inlineDiffBox.querySelectorAll('[data-testid="inline-diff"] > div')
    const addedLine = Array.from(diffLines).find((el) => el.textContent?.includes('+  return showError()'))
    expect(addedLine?.className).toContain('bg-green-100')
    expect(addedLine?.className).toContain('dark:bg-green-950/60')

    // Click requirement evidence file:line
    const reqToggle = screen.getByTestId('review-gate-diff-toggle-req-req-1')
    fireEvent.click(reqToggle)
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith(
        '/agents/builder-42/review/diff?file=app%2Fsrc%2Ffoo.test.ts&line=12',
      )
    })

    // Browse all changed files + secret-paused notice
    const allFilesBtn = screen.getByTestId('review-gate-all-files-btn')
    fireEvent.click(allFilesBtn)
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/agents/builder-42/review/diff')
    })
    expect(await screen.findByTestId('review-gate-diff-secret-warning')).toHaveTextContent(/possible secret/i)
    expect(screen.getByTestId('review-gate-all-files')).toHaveTextContent('app/src/foo.tsx')
  })

  it('hides Confirm check when not_met or blocking findings exist, and lets user confirm cannot_tell when eligible', async () => {
    // 1. Ineligible: has not_met + blocking finding
    const blockedRecord = makeRecord({
      state: 'needs_you',
      reason: 'Blocking issues remain.',
    })
    mockedApiGet.mockResolvedValueOnce(blockedRecord)
    const { rerender } = render(<ReviewGate agentName="builder-42" />)
    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Needs you')
    })
    expect(screen.queryByTestId('review-gate-confirm-req-req-3')).not.toBeInTheDocument()

    // 2. Eligible: state === needs_you, zero not_met, zero blocking findings
    const eligibleRecord = makeRecord({
      state: 'needs_you',
      reason: 'One visual requirement needs your confirmation.',
      rounds: [
        {
          head_sha: 'abc1234',
          merge_base_sha: 'base000',
          builder_agent: 'builder-42',
          reviewer_runtime: 'codex',
          requirements_hash: 'hash-visual-1',
          requirements: [
            {
              id: 'req-1',
              text: 'All tests pass',
              result: 'met',
              evidence: 'app/src/foo.test.ts:12',
            },
            {
              id: 'req-3',
              text: 'Mobile layout does not zoom',
              result: 'cannot_tell',
              evidence: 'app/src/foo.tsx:88',
              human_confirmation: null,
            },
          ],
          findings: [
            {
              blocking: false,
              file: 'app/src/foo.tsx',
              line: 88,
              message: 'Double-check text size on iPhone.',
            },
          ],
          outcome: 'needs_you',
          reason: 'One visual requirement needs your confirmation.',
        },
      ],
    })
    const approvedAfterConfirm = makeRecord({
      state: 'approved',
      reason: null,
      rounds: [
        {
          ...eligibleRecord.rounds[0],
          outcome: 'approved',
          reason: null,
          requirements: [
            eligibleRecord.rounds[0].requirements[0],
            {
              ...eligibleRecord.rounds[0].requirements[1],
              human_confirmation: {
                confirmed_by: 'local request',
                confirmed_at: '2026-12-27T12:10:00Z',
                note: 'Checked at 390px, no auto-zoom.',
                head_sha: 'abc1234',
              },
            },
          ],
        },
      ],
    })

    mockedApiGet.mockResolvedValueOnce(eligibleRecord)
    mockedApiPost.mockResolvedValueOnce(approvedAfterConfirm)

    rerender(<ReviewGate agentName="builder-42" refreshKey={1} />)

    const confirmBtn = await screen.findByTestId('review-gate-confirm-req-req-3')
    fireEvent.click(confirmBtn)

    const noteInput = screen.getByTestId('review-gate-confirm-note-req-3')
    expect(noteInput.className).toContain('text-base')
    const submitBtn = screen.getByTestId('review-gate-confirm-submit-req-3')
    expect(submitBtn).toBeDisabled()

    fireEvent.change(noteInput, { target: { value: 'Checked at 390px, no auto-zoom.' } })
    expect(submitBtn).not.toBeDisabled()
    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/agents/builder-42/review/confirm-requirement',
        {
          requirement_id: 'req-3',
          note: 'Checked at 390px, no auto-zoom.',
          head_sha: 'abc1234',
          requirements_hash: 'hash-visual-1',
          round_index: 0,
          confirm: true,
        },
        {
          headers: { 'X-YourOS-Confirm': '1' },
        },
      )
    })

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Approved')
    })
    expect(screen.getByTestId('review-gate-confirmed-req-req-3')).toHaveTextContent('Confirmed by you')
    expect(screen.getByTestId('review-gate-requirements')).toHaveTextContent('Checked at 390px, no auto-zoom.')
  })

  it('renders embedded data_url previews without network calls and loads server previews via apiFetch with object URL revocation', async () => {
    const createObjectUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-preview-1')
    const revokeObjectUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

    try {
      const recordWithPreviews = makeRecord({
        state: 'needs_you',
        rounds: [
          {
            ...makeRecord().rounds[0],
            previews: [
              {
                filename: 'desktop.png',
                viewport: 'Desktop 1280x800',
                commit_sha: 'abcdef1234567890',
                verified_commit: true,
                data_url: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII=',
              },
              {
                filename: 'mobile.png',
                viewport: 'Mobile 390x844',
                commit_sha: 'abcdef1234567890',
                verified_commit: false,
              },
            ],
          },
        ],
      })

      mockedApiGet.mockResolvedValueOnce(recordWithPreviews)
      mockedApiFetch.mockResolvedValueOnce({
        ok: true,
        status: 200,
        blob: async () => new Blob(['fake-png'], { type: 'image/png' }),
      } as unknown as Response)

      const { unmount } = render(<ReviewGate agentName="builder-42" />)

      const gallery = await screen.findByTestId('review-gate-previews')
      expect(gallery).toHaveTextContent('Desktop 1280x800')
      expect(gallery).toHaveTextContent('Reviewed commit')
      expect(gallery).toHaveTextContent('Mobile 390x844')
      expect(gallery).toHaveTextContent('Local preview server')

      await waitFor(() => {
        expect(mockedApiFetch).toHaveBeenCalledTimes(1)
        expect(mockedApiFetch).toHaveBeenCalledWith(
          '/api/agents/builder-42/review/screenshots/abcdef123456/mobile.png',
        )
      })
      await waitFor(() => {
        const imgs = gallery.querySelectorAll('img')
        expect(imgs).toHaveLength(2)
        expect(imgs[0].getAttribute('src')).toContain('data:image/png;base64,')
        expect(imgs[1].getAttribute('src')).toBe('blob:mock-preview-1')
      })

      unmount()
      expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:mock-preview-1')
    } finally {
      createObjectUrlSpy.mockRestore()
      revokeObjectUrlSpy.mockRestore()
    }
  })
})

describe('Agents and Specs review gate integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    window.sessionStorage.clear()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  afterEach(() => {
    delete (globalThis as { EventSource?: unknown }).EventSource
  })

  it('shows compact review status pill and ReviewGate on expanded Agents card even when receipt is null, and refreshes on agent.review_* SSE event', async () => {
    class FakeEventSource {
      static instances: FakeEventSource[] = []
      url: string
      onmessage: ((event: MessageEvent) => void) | null = null
      close = vi.fn()
      constructor(url: string) {
        this.url = url
        FakeEventSource.instances.push(this)
      }
      emit(payload: unknown) {
        this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }))
      }
    }
    ;(globalThis as { EventSource?: unknown }).EventSource = FakeEventSource

    window.sessionStorage.setItem(
      'myos.agents.activeExpanded.v1',
      JSON.stringify({ 'worker-no-receipt': true })
    )

    let reviewState: ReviewRecord['state'] = 'reviewing'
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/agents' || path.startsWith('/agents?')) {
        return Promise.resolve({
          daemon_running: true,
          status: 'ok',
          active: ['worker-no-receipt'],
          agents: [
            {
              name: 'worker-no-receipt',
              status: 'running',
              source: 'claude-code',
              model: 'claude-sonnet-5-5',
              task: 'Build feature without receipt yet',
              spawned_at: new Date(Date.now() - 10_000).toISOString(),
              last_heartbeat_at: new Date(Date.now() - 5_000).toISOString(),
            },
          ],
        })
      }
      if (path === '/agents/worker-no-receipt/review') {
        return Promise.resolve(
          makeRecord({ state: reviewState, reviewer_runtime: 'codex', rounds: [] })
        )
      }
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByTestId('agent-review-pill-worker-no-receipt')).toHaveTextContent(
        'Being reviewed by Codex'
      )
    })
    expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Being reviewed by Codex')

    // Simulate SSE agent.review_updated event transitioning to approved
    reviewState = 'approved'
    expect(FakeEventSource.instances.length).toBeGreaterThanOrEqual(1)
    act(() => {
      FakeEventSource.instances[0].emit({
        type: 'agent.review_updated',
        data: { agent: 'worker-no-receipt', state: 'approved' },
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('agent-review-pill-worker-no-receipt')).toHaveTextContent('Approved')
    })
  })

  it('mounts ReceiptPanel and ReviewGate on an in-progress Spec when an open task builder has a review record', async () => {
    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/reviewing-build.md',
              filename: 'reviewing-build.md',
              title: 'Reviewing Build Spec',
              spec_id: 'S099',
              status: 'in-progress',
              created_at: '2026-12-25T10:00:00Z',
              promoted_at: '2026-12-25T10:05:00Z',
              body: '- [ ] Ship feature cleanly',
              task_ids: ['t-open-99'],
              task_summary: { total: 1, open: 1, closed: 0 },
            },
          ],
        })
      }
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks') && !reqPath.includes('/receipt')) {
        return Promise.resolve({
          tasks: [
            { id: 't-open-99', title: 'Task 99', status: 'open', assigned_agent: 'builder-99' },
          ],
        })
      }
      if (reqPath === '/agents/builder-99/review') {
        return Promise.resolve(
          makeRecord({ state: 'reviewing', reviewer_runtime: 'codex', rounds: [] })
        )
      }
      if (reqPath.includes('/receipt')) {
        return Promise.resolve({
          verified: true,
          commits: [
            {
              sha: 'abc123456789',
              short_sha: 'abc12345',
              subject: 'feat: implement feature',
              timestamp: '2026-12-27T10:00:00Z',
            },
          ],
          diff_stat: '1 file changed',
          changed_files: ['app/src/foo.tsx'],
          trace_linked: true,
          test_runs: [{ command: 'vitest run', exit_code: 0, timestamp: '2026-12-27T10:01:00Z' }],
          missing_reasons: [],
          agent_name: 'builder-99',
        })
      }
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <Specs />
      </MemoryRouter>
    )

    const card = await screen.findByText('Reviewing Build Spec')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    await waitFor(() => {
      expect(screen.getByTestId('review-gate-status')).toHaveTextContent('Being reviewed by Codex')
    })
    expect(screen.getByTestId('receipt-status-verified')).toHaveTextContent('Verified')
    expect(screen.getByTestId('receipt-merge-reap-btn')).toBeDisabled()
  })
})
