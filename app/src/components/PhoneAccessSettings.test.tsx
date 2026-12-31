import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import PhoneAccessSettings from './PhoneAccessSettings';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('PhoneAccessSettings', () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders status, privacy note, setup steps, and paired devices', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: 'my-mac.tail1234.ts.net',
          device_count: 1,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({
          devices: [
            {
              device_id: 'dev-1',
              label: 'Work iPhone',
              permission: 'interact',
              created_at: '2026-04-01T12:00:00Z',
              last_seen_at: '2026-04-02T15:30:00Z',
              expires_at: '2026-05-01T12:00:00Z',
              revoked: false,
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    expect(screen.getByText('Phone & iPad Access')).toBeInTheDocument();
    expect(
      screen.getByText(/Turning on Tailscale HTTPS lists your computer's tailnet name/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/tailscale serve --bg http:\/\/127\.0\.0\.1:8010/),
    ).toBeInTheDocument();

    expect(await screen.findByText('Work iPhone')).toBeInTheDocument();
    expect(screen.getByDisplayValue('my-mac.tail1234.ts.net')).toBeInTheDocument();
    expect(
      screen.getByRole('switch', { name: /enable phone & ipad access/i }),
    ).toHaveAttribute('aria-checked', 'true');
  });

  it('generates a 6-digit pairing code with a 5-minute countdown', async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: 'my-mac.tail1234.ts.net',
          device_count: 0,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({ devices: [] });
      }
      if (url === '/api/remote-access/pairing-code' && init?.method === 'POST') {
        return jsonResponse({
          code: '482913',
          label: 'Tori iPhone',
          permission: 'interact',
          created_at: '2026-04-02T12:00:00Z',
          expires_at: '2026-04-02T12:05:00Z',
          ttl_seconds: 300,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    await screen.findByText('No paired devices yet.');

    const permissionSelect = screen.getByLabelText(
      'New device permission',
    ) as HTMLSelectElement;
    expect(permissionSelect.value).toBe('interact');
    expect(
      Array.from(permissionSelect.options).map((o) => o.textContent),
    ).toEqual([
      'Full control',
      'Interact (chat & tasks, no Mac tools)',
      'View only',
    ]);

    fireEvent.change(screen.getByLabelText('New device label'), {
      target: { value: 'Tori iPhone' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Pair a device' }));

    expect(await screen.findByTestId('pairing-code-value')).toHaveTextContent(
      '482913',
    );
    expect(screen.getByTestId('pairing-code-countdown')).toHaveTextContent(
      'Expires in 5:00',
    );

    const pairingCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/remote-access/pairing-code',
    );
    expect(pairingCall).toBeDefined();
    expect(JSON.parse(String(pairingCall?.[1]?.body))).toEqual({
      label: 'Tori iPhone',
      permission: 'interact',
    });
  });

  it('auto-fills Tailscale hostname from detected_tailscale_host and shows Funnel warning when enabled', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: '',
          detected_tailscale_host: 'auto-mac.tail9876.ts.net',
          funnel_enabled: true,
          device_count: 0,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({ devices: [] });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    expect(
      await screen.findByDisplayValue('auto-mac.tail9876.ts.net'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('tailscale-funnel-warning')).toHaveTextContent(
      'Tailscale Funnel is turned on. Turn it off so yourOS stays private to your devices.',
    );
  });

  it('updates a paired device permission level', async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: '',
          device_count: 1,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({
          devices: [
            {
              device_id: 'dev-42',
              label: 'iPad Mini',
              permission: 'view',
              created_at: '2026-04-01T12:00:00Z',
              last_seen_at: '2026-04-02T12:00:00Z',
              expires_at: '2026-05-01T12:00:00Z',
              revoked: false,
            },
          ],
        });
      }
      if (
        url === '/api/remote-access/devices/dev-42/permission' &&
        init?.method === 'PATCH'
      ) {
        return jsonResponse({
          device_id: 'dev-42',
          label: 'iPad Mini',
          permission: 'control',
          created_at: '2026-04-01T12:00:00Z',
          last_seen_at: '2026-04-02T12:00:00Z',
          expires_at: '2026-05-01T12:00:00Z',
          revoked: false,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    const select = (await screen.findByLabelText(
      'Permission for iPad Mini',
    )) as HTMLSelectElement;
    expect(select.value).toBe('view');

    fireEvent.change(select, { target: { value: 'control' } });

    await waitFor(() => {
      expect(select.value).toBe('control');
    });

    const patchCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/remote-access/devices/dev-42/permission',
    );
    expect(patchCall?.[1]?.method).toBe('PATCH');
    expect(JSON.parse(String(patchCall?.[1]?.body))).toEqual({
      permission: 'control',
    });
  });

  it('revokes a paired device and removes it from the list', async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: '',
          device_count: 1,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({
          devices: [
            {
              device_id: 'dev-99',
              label: 'Old Phone',
              permission: 'interact',
              created_at: '2026-04-01T12:00:00Z',
              last_seen_at: '2026-04-02T12:00:00Z',
              expires_at: '2026-05-01T12:00:00Z',
              revoked: false,
            },
          ],
        });
      }
      if (
        url === '/api/remote-access/devices/dev-99/revoke' &&
        init?.method === 'POST'
      ) {
        return jsonResponse({ revoked: true, device_id: 'dev-99' });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    expect(await screen.findByText('Old Phone')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));

    await waitFor(() => {
      expect(screen.queryByText('Old Phone')).not.toBeInTheDocument();
    });

    const revokeCall = fetchMock.mock.calls.find(
      ([url]) => String(url) === '/api/remote-access/devices/dev-99/revoke',
    );
    expect(revokeCall?.[1]?.method).toBe('POST');
    expect(
      screen.getByText(/cannot erase data already cached on an offline device/i),
    ).toBeInTheDocument();
  });

  it('saves the auto-detected Tailscale host immediately when turning Phone Access on', async () => {
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: false,
          port: 8010,
          tailscale_host: '',
          detected_tailscale_host: 'auto-mac.tail9876.ts.net',
          device_count: 0,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({ devices: [] });
      }
      if (url === '/api/remote-access/config' && init?.method === 'PUT') {
        const parsed = JSON.parse(String(init.body));
        return jsonResponse({
          enabled: parsed.enabled,
          port: 8010,
          tailscale_host: parsed.tailscale_host ?? '',
          detected_tailscale_host: 'auto-mac.tail9876.ts.net',
          listening: true,
          listener_error: null,
          device_count: 0,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    expect(
      await screen.findByDisplayValue('auto-mac.tail9876.ts.net'),
    ).toBeInTheDocument();

    const toggle = screen.getByRole('switch', {
      name: /enable phone & ipad access/i,
    });
    expect(toggle).toHaveAttribute('aria-checked', 'false');

    fireEvent.click(toggle);

    await waitFor(() => {
      expect(toggle).toHaveAttribute('aria-checked', 'true');
    });

    const putCall = fetchMock.mock.calls.find(
      ([url, init]) =>
        String(url) === '/api/remote-access/config' && init?.method === 'PUT',
    );
    expect(putCall).toBeDefined();
    expect(JSON.parse(String(putCall?.[1]?.body))).toEqual({
      enabled: true,
      tailscale_host: 'auto-mac.tail9876.ts.net',
    });
  });

  it('displays a warning banner when Phone Access is enabled but listener failed to bind', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: 'my-mac.tail1234.ts.net',
          listening: false,
          listener_error: 'Address already in use on port 8010',
          device_count: 0,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({ devices: [] });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);

    const warning = await screen.findByTestId('remote-listener-error');
    expect(warning).toHaveTextContent('Address already in use on port 8010');
  });

  it('renders a scannable QR code and Funnel warning when pairing-code returns qr_payload and funnel_public', async () => {
    const qrPayload = JSON.stringify({
      v: 1,
      type: 'youros-pair',
      origin: 'https://my-mac.tail1234.ts.net',
      code: '739201',
      mac: 'my-mac.tail1234.ts.net',
    });

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: 'my-mac.tail1234.ts.net',
          device_count: 0,
        });
      }
      if (url === '/api/remote-access/devices') {
        return jsonResponse({ devices: [] });
      }
      if (url === '/api/remote-access/pairing-code' && init?.method === 'POST') {
        return jsonResponse({
          code: '739201',
          label: 'My iPhone',
          permission: 'control',
          created_at: '2026-04-02T12:00:00Z',
          expires_at: '2026-04-02T12:05:00Z',
          ttl_seconds: 300,
          qr_payload: qrPayload,
          funnel_public: true,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);
    await screen.findByText('No paired devices yet.');

    fireEvent.click(screen.getByRole('button', { name: 'Pair a device' }));

    expect(await screen.findByTestId('pairing-code-value')).toHaveTextContent('739201');
    const qrImg = (await screen.findByTestId('pairing-qr-code')) as HTMLImageElement;
    expect(qrImg.tagName).toBe('IMG');
    expect(qrImg.src).toMatch(/^data:image\/png;base64,/);

    const funnelWarning = screen.getByTestId('pairing-funnel-warning');
    expect(funnelWarning).toHaveTextContent(/Tailscale Funnel is public/i);
    expect(funnelWarning).toHaveTextContent(/Tailscale Serve/i);
  });

  it('clears the QR code and refreshes the device list once the phone pairs', async () => {
    let deviceFetchCount = 0;
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/api/remote-access/status') {
        return jsonResponse({
          enabled: true,
          port: 8010,
          tailscale_host: 'my-mac.tail1234.ts.net',
          device_count: 1,
          listening: true,
        });
      }
      if (url === '/api/remote-access/devices') {
        deviceFetchCount += 1;
        const base = [
          {
            device_id: 'dev_old',
            label: 'Old iPhone',
            permission: 'control',
            created_at: '2026-04-01T10:00:00Z',
            last_seen_at: '2026-04-01T10:00:00Z',
            expires_at: '2027-04-01T10:00:00Z',
            revoked: false,
          },
        ];
        if (deviceFetchCount >= 2) {
          return jsonResponse({
            devices: [
              ...base,
              {
                device_id: 'dev_new',
                label: 'New iPhone',
                permission: 'control',
                created_at: '2026-04-02T12:01:00Z',
                last_seen_at: '2026-04-02T12:01:00Z',
                expires_at: '2027-04-02T12:01:00Z',
                revoked: false,
              },
            ],
          });
        }
        return jsonResponse({ devices: base });
      }
      if (url === '/api/remote-access/pairing-code' && init?.method === 'POST') {
        return jsonResponse({
          code: '745233',
          label: 'New iPhone',
          permission: 'control',
          created_at: '2026-04-02T12:00:00Z',
          expires_at: '2026-04-02T12:05:00Z',
          ttl_seconds: 300,
          qr_payload: 'youros://pair?host=my-mac.tail1234.ts.net&code=745233',
          funnel_public: false,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<PhoneAccessSettings />);
    await screen.findByText('Old iPhone');

    fireEvent.click(screen.getByRole('button', { name: 'Pair a device' }));
    expect(await screen.findByTestId('pairing-code-value')).toHaveTextContent('745233');

    // Wait for the 2s pairing poll to detect the new device
    expect(await screen.findByText('New iPhone', {}, { timeout: 4500 })).toBeInTheDocument();
    expect(screen.queryByTestId('pairing-code-display')).toBeNull();
    expect(screen.getByText('Paired New iPhone!')).toBeInTheDocument();
  });
});
