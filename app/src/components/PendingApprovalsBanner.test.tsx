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

import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import PendingApprovalsBanner from './PendingApprovalsBanner';
import { REMOTE_CSRF_STORAGE_KEY } from './RemotePairingScreen';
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
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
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
            },
          ],
        });
      }
      if (url === '/api/chat/tool-approvals/appr-1/approve' && init?.method === 'POST') {
        return jsonResponse({
          ok: true,
          approval_id: 'appr-1',
          status: 'executed',
          execution_result: 'Working tree clean',
        });
      }
      return jsonResponse({}, 404);
    });

    const onDecision = vi.fn();
    render(
      <PendingApprovalsBanner pollIntervalMs={0} onDecision={onDecision} />,
    );

    expect(
      await screen.findByText('Run command: git status'),
    ).toBeInTheDocument();
    expect(screen.getByText('run_command')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    expect(await screen.findByTestId('approval-feedback')).toHaveTextContent(
      'Approved: Working tree clean',
    );
    expect(screen.queryByText('Run command: git status')).not.toBeInTheDocument();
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
      'Approved, but execution failed: Permission denied on disk',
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
});
