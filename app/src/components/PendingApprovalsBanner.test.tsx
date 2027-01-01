import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
}));

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: (name: string) => {
    if (name === 'Keychain') {
      return {
        get: async ({ key }: { key: string }) => ({
          value: capMock.keychainStore.get(key) ?? null,
        }),
        set: async ({ key, value }: { key: string; value: string }) => {
          capMock.keychainStore.set(key, value);
        },
        delete: async ({ key }: { key: string }) => {
          capMock.keychainStore.delete(key);
        },
      };
    }
    return {};
  },
}));

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import PendingApprovalsBanner from './PendingApprovalsBanner';
import { REMOTE_CSRF_STORAGE_KEY } from './RemotePairingScreen';
import { resetHostPlatformCacheForTests } from '../lib/hostPlatformCopy';
import { setRemoteSessionActive } from '../lib/remoteCsrf';
import { resetNativeAuthForTests, saveNativePairing } from '../lib/serverOrigin';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('PendingApprovalsBanner', () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    sessionStorage.clear();
    resetHostPlatformCacheForTests();
    setRemoteSessionActive(false);
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    resetHostPlatformCacheForTests();
    setRemoteSessionActive(false);
    vi.unstubAllGlobals();
  });

  it('renders nothing when there are no pending approvals', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ approvals: [] }));

    const { container } = render(<PendingApprovalsBanner pollIntervalMs={0} />);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/chat/tool-approvals/pending',
        expect.objectContaining({ method: 'GET' }),
      );
    });

    expect(container.firstChild).toBeNull();
  });

  it('renders pending approvals and approves with continue_execution and CSRF header', async () => {
    sessionStorage.setItem(REMOTE_CSRF_STORAGE_KEY, 'csrf-secret-123');

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({
          approvals: [
            {
              approval_id: 'appr-1',
              tool: 'run_command',
              status: 'pending',
              summary: 'Run command: git status',
              full_action: 'git status',
              purpose: 'Check for changes',
            },
          ],
        });
      }
      if (url === '/api/chat/tool-approvals/appr-1/approve' && init?.method === 'POST') {
        return jsonResponse({
          ok: true,
          approval_id: 'appr-1',
          status: 'completed',
          succeeded: true,
          execution_result: 'On branch main\nnothing to commit, working tree clean\nExit code: 0',
        });
      }
      return jsonResponse({}, 404);
    });

    const onDecision = vi.fn();
    render(
      <PendingApprovalsBanner pollIntervalMs={0} onDecision={onDecision} />,
    );

    expect(
      await screen.findByText('Check for changes'),
    ).toBeInTheDocument();
    // The plain words never stand in for the real command.
    expect(screen.getByTestId('approval-full-action')).toHaveTextContent('git status');

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    expect(await screen.findByTestId('approval-feedback')).toHaveTextContent(
      'Done: Check for changes',
    );
    expect(screen.queryByText(/working tree clean/)).not.toBeInTheDocument();
    expect(screen.queryByTestId('approval-full-action')).not.toBeInTheDocument();
    expect(onDecision).toHaveBeenCalledWith('appr-1', 'approved');

    const approveCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/chat/tool-approvals/appr-1/approve',
    );
    expect(approveCall).toBeDefined();
    expect(JSON.parse(String(approveCall?.[1]?.body))).toEqual({
      continue_execution: true,
    });
    expect(approveCall?.[1]?.headers).toMatchObject({
      'Content-Type': 'application/json',
      'X-YourOS-CSRF': 'csrf-secret-123',
    });
  });

  it('denies a pending approval and removes it from the list', async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({
          approvals: [
            {
              approval_id: 'appr-2',
              tool: 'send_email',
              status: 'pending',
              summary: 'Send email to team@example.com: Weekly update',
            },
          ],
        });
      }
      if (url === '/api/chat/tool-approvals/appr-2/deny' && init?.method === 'POST') {
        return jsonResponse({
          ok: true,
          approval_id: 'appr-2',
          status: 'denied',
        });
      }
      return jsonResponse({}, 404);
    });

    const onDecision = vi.fn();
    render(
      <PendingApprovalsBanner
        pollIntervalMs={0}
        csrfToken="prop-csrf-token"
        onDecision={onDecision}
      />,
    );

    expect(
      await screen.findByText('Send email to team@example.com: Weekly update'),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Deny' }));

    expect(await screen.findByTestId('approval-feedback')).toHaveTextContent(
      'Action denied.',
    );
    expect(
      screen.queryByText('Send email to team@example.com: Weekly update'),
    ).not.toBeInTheDocument();
    expect(onDecision).toHaveBeenCalledWith('appr-2', 'denied');

    const denyCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/chat/tool-approvals/appr-2/deny',
    );
    expect(denyCall?.[1]?.method).toBe('POST');
    expect(denyCall?.[1]?.headers).toMatchObject({
      'X-YourOS-CSRF': 'prop-csrf-token',
    });
  });

  it('prevents double-tapping while an approval request is in flight', async () => {
    let resolveApprove: ((res: Response) => void) | null = null;

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({
          approvals: [
            {
              approval_id: 'appr-3',
              tool: 'write_file',
              status: 'pending',
              summary: 'Write file: notes.md',
            },
          ],
        });
      }
      if (url === '/api/chat/tool-approvals/appr-3/approve' && init?.method === 'POST') {
        return new Promise<Response>((resolve) => {
          resolveApprove = resolve;
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PendingApprovalsBanner pollIntervalMs={0} />);

    const approveBtn = await screen.findByRole('button', { name: 'Approve' });
    fireEvent.click(approveBtn);
    fireEvent.click(approveBtn);

    expect(screen.getByRole('button', { name: 'Approving...' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled();

    const approveCalls = fetchMock.mock.calls.filter(
      ([url]) => String(url) === '/api/chat/tool-approvals/appr-3/approve',
    );
    expect(approveCalls).toHaveLength(1);

    resolveApprove?.(
      jsonResponse({
        ok: true,
        approval_id: 'appr-3',
        status: 'executed',
        execution_error: 'Permission denied on disk',
      }),
    );

    expect(await screen.findByTestId('approval-feedback')).toHaveTextContent(
      "That didn't work: Write file: notes.md. Permission denied on disk",
    );
  });

  it('displays the complete untruncated full_action for long commands (>150 chars) before Approve', async () => {
    const tailMarker = 'rm -rf /tmp/dangerous-end-of-command-target';
    const longCommand =
      'echo "checking workspace status and inspecting build artifacts across directories" && ls -la /tmp/workspace && echo "done checking" && ' +
      tailMarker;
    expect(longCommand.length).toBeGreaterThan(150);

    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({
          approvals: [
            {
              approval_id: 'appr-long-1',
              tool: 'run_command',
              status: 'pending',
              summary: 'Run command: echo "checking workspace status..."',
              full_action: longCommand,
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PendingApprovalsBanner pollIntervalMs={0} />);

    const fullActionBlock = await screen.findByTestId('approval-full-action');
    expect(fullActionBlock).toHaveTextContent(tailMarker);
    expect(fullActionBlock.textContent).toBe(longCommand);
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument();
  });

  it('routes pending approvals through apiFetch with Bearer auth on native iOS', async () => {
    resetNativeAuthForTests();
    capMock.isNativePlatform = true;
    capMock.keychainStore.clear();
    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-approvals-1');

    fetchMock.mockResolvedValueOnce(jsonResponse({ approvals: [] }));

    try {
      render(<PendingApprovalsBanner pollIntervalMs={0} />);

      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith(
          'https://mac-a.tail123.ts.net/api/chat/tool-approvals/pending',
          expect.objectContaining({
            method: 'GET',
            credentials: 'omit',
            redirect: 'error',
            headers: expect.objectContaining({
              Authorization: 'Bearer tok-approvals-1',
            }),
          }),
        );
      });
    } finally {
      capMock.isNativePlatform = false;
      capMock.keychainStore.clear();
      resetNativeAuthForTests();
    }
  });

  const oneWaiting = { approval_id: 'a1', tool: 'run_command', status: 'pending', summary: 'Run command: x', purpose: 'Build the app' };

  it('goes away by itself after it worked, and stays when it did not', async () => {
    for (const [answer, stays] of [[{ status: 'completed', succeeded: true }, false], [{ status: 'failed', succeeded: false, execution_error: 'no' }, true]] as const) {
      fetchMock.mockImplementation(async (input) =>
        String(input).endsWith('/pending') ? jsonResponse({ approvals: [oneWaiting] }) : jsonResponse({ ok: true, ...answer }));
      const { unmount } = render(<PendingApprovalsBanner pollIntervalMs={0} />);
      const approve = await screen.findByRole('button', { name: 'Approve' });
      vi.useFakeTimers();
      try {
        fireEvent.click(approve);
        await act(async () => { await vi.advanceTimersByTimeAsync(10); });
        expect(screen.getByTestId('approval-feedback')).toBeInTheDocument();
        await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
        expect(Boolean(screen.queryByTestId('approval-feedback'))).toBe(stays);
      } finally {
        vi.useRealTimers();
        unmount();
      }
    }
  });

  it('follows a long action through a lost connection to its real end', async () => {
    let asked = 0;
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith('/pending')) return jsonResponse({ approvals: [oneWaiting] });
      if (url.endsWith('/approve')) return jsonResponse({ ok: true, status: 'executing' });
      asked += 1;
      if (asked === 1) throw new TypeError('offline');
      return jsonResponse(asked === 2 ? { status: 'executing' } : { status: 'failed', succeeded: false, execution_error: 'Out of space' });
    });
    render(<PendingApprovalsBanner pollIntervalMs={0} />);
    const approve = await screen.findByRole('button', { name: 'Approve' });
    vi.useFakeTimers();
    try {
      fireEvent.click(approve);
      await act(async () => { await vi.advanceTimersByTimeAsync(10); });
      expect(screen.getByTestId('approval-running')).toHaveTextContent('Running: Build the app');
      await act(async () => { await vi.advanceTimersByTimeAsync(6100); });
      expect(screen.getByTestId('approval-feedback')).toHaveTextContent('Out of space');
    } finally {
      vi.useRealTimers();
    }
  });

  it('leaves out an approval that is already a card in the open chat', async () => {
    fetchMock.mockImplementation(async () => jsonResponse({ approvals: [oneWaiting] }));
    const { showApprovalInChat } = await import('../lib/approvals');
    render(<PendingApprovalsBanner pollIntervalMs={0} />);
    await screen.findByText('Build the app');
    let hide = () => {};
    act(() => { hide = showApprovalInChat('a1'); });
    expect(screen.queryByText('Build the app')).not.toBeInTheDocument();
    act(() => hide());
    expect(screen.getByText('Build the app')).toBeInTheDocument();
  });

  it('displays pending_limit_raise from active workflow runs with unknown cost fallback and 44px Approve on Mac button', async () => {
    sessionStorage.setItem(REMOTE_CSRF_STORAGE_KEY, 'csrf-mac-limit');

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({ approvals: [] });
      }
      if (url === '/api/workflows/active-runs') {
        return jsonResponse({
          runs: [
            {
              run_id: 'run-42',
              workflow_id: 'wf-friends',
              workflow_name: 'Friends review',
              spec_title: 'Resume Work',
              status: 'limit_reached',
              active_elapsed_seconds: 3600,
              max_active_minutes: 60,
              starts_used: 10,
              max_starts: 10,
              repairs_used: 1,
              max_repair_rounds: 2,
              pending_limit_raise: {
                request_id: 'req-99',
                field: 'max_active_minutes',
                old_value: 60,
                new_value: 90,
                likely_extra_cost: '',
              },
            },
          ],
        });
      }
      if (url === '/api/remote-access/session') {
        return jsonResponse({ is_remote: false, authenticated: true });
      }
      if (url === '/api/health') {
        return jsonResponse({
          status: 'ok',
          platform_label: 'Mac',
        });
      }
      if (url === '/api/secrets/approval/status') {
        return jsonResponse({ detail: 'Forbidden' }, 403);
      }
      if (url === '/api/workflows/runs/run-42/approve-limit-raise' && init?.method === 'POST') {
        return jsonResponse({ ok: true, run_id: 'run-42' });
      }
      return jsonResponse({}, 404);
    });

    const onDecision = vi.fn();
    render(<PendingApprovalsBanner pollIntervalMs={0} onDecision={onDecision} />);

    const card = await screen.findByTestId('pending-limit-raise-run-42');
    expect(card).toHaveTextContent('Friends review');
    expect(card).toHaveTextContent('Resume Work');
    expect(card).toHaveTextContent('60m to 90m');
    expect(card).toHaveTextContent(/unknown/i);

    const approveBtn = await screen.findByRole('button', { name: 'Approve on Mac' });
    expect(approveBtn.className).toContain('min-h-[44px]');
    expect(
      fetchMock.mock.calls.some(([url]) => String(url) === '/api/secrets/approval/status'),
    ).toBe(false);

    fireEvent.click(approveBtn);

    expect(await screen.findByTestId('approval-feedback')).toHaveTextContent(
      'Approved limit raise for Friends review',
    );
    expect(screen.queryByTestId('pending-limit-raise-run-42')).not.toBeInTheDocument();
    expect(onDecision).toHaveBeenCalledWith('req-99', 'approved');

    const postCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/workflows/runs/run-42/approve-limit-raise',
    );
    expect(postCall).toBeDefined();
    expect(postCall?.[1]?.method).toBe('POST');
    expect(postCall?.[1]?.headers).toMatchObject({
      'Content-Type': 'application/json',
      'X-YourOS-CSRF': 'csrf-mac-limit',
    });
  });

  it('shows Waiting for approval on your Mac instead of Approve on Mac on a remote phone', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({ approvals: [] });
      }
      if (url === '/api/workflows/active-runs') {
        return jsonResponse({
          runs: [
            {
              run_id: 'run-phone-7',
              workflow_id: 'wf-build',
              workflow_name: 'Build and check',
              status: 'limit_reached',
              active_elapsed_seconds: 1800,
              max_active_minutes: 30,
              starts_used: 10,
              max_starts: 10,
              repairs_used: 0,
              max_repair_rounds: 2,
              pending_limit_raise: {
                request_id: 'req-phone-7',
                field: 'max_starts',
                old_value: 10,
                new_value: 15,
                likely_extra_cost: 'Included in your subscription',
                requested_by: 'iPhone',
              },
            },
          ],
        });
      }
      if (url === '/api/remote-access/session') {
        return jsonResponse({
          is_remote: true,
          authenticated: true,
          permission: 'control',
          platform_label: 'Mac',
        });
      }
      if (url === '/api/secrets/approval/status') {
        return jsonResponse({ detail: 'Forbidden' }, 403);
      }
      return jsonResponse({}, 404);
    });

    setRemoteSessionActive(true);
    render(<PendingApprovalsBanner pollIntervalMs={0} />);

    const card = await screen.findByTestId('pending-limit-raise-run-phone-7');
    expect(card).toHaveTextContent('Build and check');
    expect(card).toHaveTextContent('10 to 15');
    expect(card).toHaveTextContent('Included in your subscription');
    expect(await screen.findByText('Waiting for approval on your Mac')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve on Mac' })).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([url]) => String(url) === '/api/secrets/approval/status'),
    ).toBe(false);
  });

  it('ignores 404 on /api/workflows/active-runs and renders 44px tool approval buttons', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/chat/tool-approvals/pending') {
        return jsonResponse({ approvals: [oneWaiting] });
      }
      return jsonResponse({ detail: 'Not Found' }, 404);
    });

    render(<PendingApprovalsBanner pollIntervalMs={0} />);

    const approveBtn = await screen.findByRole('button', { name: 'Approve' });
    const denyBtn = screen.getByRole('button', { name: 'Deny' });
    expect(approveBtn.className).toContain('min-h-[44px]');
    expect(denyBtn.className).toContain('min-h-[44px]');
  });

  it.each([
    ['Windows', 'Approve on Windows', 'Waiting for approval on your Windows PC'],
    ['Linux', 'Approve on Linux', 'Waiting for approval on your Linux computer'],
    [null, 'Approve on this computer', 'Waiting for approval on this computer'],
  ] as const)(
    'uses honest platform copy for limit raises when platform_label=%s',
    async (platformLabel, expectedButton, expectedRemoteText) => {
      const sampleRun = {
        run_id: 'run-plat-1',
        workflow_id: 'wf-build',
        workflow_name: 'Build and check',
        status: 'limit_reached',
        active_elapsed_seconds: 1800,
        max_active_minutes: 30,
        starts_used: 10,
        max_starts: 10,
        repairs_used: 0,
        max_repair_rounds: 2,
        pending_limit_raise: {
          request_id: 'req-plat-1',
          field: 'max_starts',
          old_value: 10,
          new_value: 15,
          likely_extra_cost: 'Included',
        },
      };

      const makeFetch = (isRemote: boolean) => async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === '/api/chat/tool-approvals/pending') {
          return jsonResponse({ approvals: [] });
        }
        if (url === '/api/workflows/active-runs') {
          return jsonResponse({ runs: [sampleRun] });
        }
        if (url === '/api/remote-access/session') {
          return jsonResponse({
            is_remote: isRemote,
            authenticated: true,
            permission: 'control',
            ...(isRemote && platformLabel !== null ? { platform_label: platformLabel } : {}),
          });
        }
        if (url === '/api/health') {
          return jsonResponse({
            status: 'ok',
            ...(!isRemote && platformLabel !== null ? { platform_label: platformLabel } : {}),
          });
        }
        if (url === '/api/secrets/approval/status') {
          return jsonResponse({ detail: 'Forbidden' }, 403);
        }
        return jsonResponse({}, 404);
      };

      resetHostPlatformCacheForTests();
      setRemoteSessionActive(false);
      fetchMock.mockImplementation(makeFetch(false));
      const { unmount } = render(<PendingApprovalsBanner pollIntervalMs={0} />);
      expect(await screen.findByRole('button', { name: expectedButton })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Approve on Mac' })).not.toBeInTheDocument();
      expect(
        fetchMock.mock.calls.some(([url]) => String(url) === '/api/secrets/approval/status'),
      ).toBe(false);
      unmount();

      fetchMock.mockClear();
      resetHostPlatformCacheForTests();
      setRemoteSessionActive(true);
      fetchMock.mockImplementation(makeFetch(true));
      render(<PendingApprovalsBanner pollIntervalMs={0} />);
      expect(await screen.findByText(expectedRemoteText)).toBeInTheDocument();
      expect(screen.queryByText(/your Mac/i)).not.toBeInTheDocument();
      expect(
        fetchMock.mock.calls.some(([url]) => String(url) === '/api/secrets/approval/status'),
      ).toBe(false);
    },
  );
});
