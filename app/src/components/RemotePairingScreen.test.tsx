import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { RemotePairingScreen } from './RemotePairingScreen'

const mockIsNativeIos = vi.fn<() => boolean>()
const mockSaveNativePairing = vi.fn<(origin: string, token: string) => Promise<void>>()
const mockScanQrCode = vi.fn<() => Promise<string | null>>()
const mockFetchMacCapabilities = vi.fn()
const mockApiFetch = vi.fn()
const mockEnterDemoMode = vi.fn()

vi.mock('../lib/serverOrigin', async () => {
  const actual = await vi.importActual<typeof import('../lib/serverOrigin')>('../lib/serverOrigin')
  return {
    ...actual,
    isNativeIos: () => mockIsNativeIos(),
    saveNativePairing: (origin: string, token: string) => mockSaveNativePairing(origin, token),
  }
})

vi.mock('../lib/nativeBridge', async () => {
  const actual = await vi.importActual<typeof import('../lib/nativeBridge')>('../lib/nativeBridge')
  return {
    ...actual,
    scanQrCode: () => mockScanQrCode(),
  }
})

vi.mock('../lib/remoteCsrf', async () => {
  const actual = await vi.importActual<typeof import('../lib/remoteCsrf')>('../lib/remoteCsrf')
  return {
    ...actual,
    apiFetch: (...args: unknown[]) => mockApiFetch(...args),
    fetchMacCapabilities: (...args: unknown[]) => mockFetchMacCapabilities(...args),
  }
})

vi.mock('../lib/demoMode', async () => {
  const actual = await vi.importActual<typeof import('../lib/demoMode')>('../lib/demoMode')
  return {
    ...actual,
    enterDemoMode: () => mockEnterDemoMode(),
  }
})

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('RemotePairingScreen', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.clearAllMocks()
    mockIsNativeIos.mockReturnValue(false)
    mockSaveNativePairing.mockResolvedValue(undefined)
    mockScanQrCode.mockResolvedValue(null)
    mockFetchMacCapabilities.mockResolvedValue({ status: 'ok', remote_access_enabled: true, native_protocol_version: 1 })
    mockApiFetch.mockResolvedValue(
      jsonResponse({
        authenticated: true,
        device_id: 'dev-web-1',
        label: 'Safari iPhone',
        permission: 'control',
        csrf_token: 'csrf-web-1',
      }),
    )
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('shows PWA Add to Home Screen tip and Try Demo Mode button on remote web, and pairs via apiFetch', async () => {
    const onPaired = vi.fn()
    render(<RemotePairingScreen onPaired={onPaired} />)

    expect(screen.getByText(/Add yourOS to your Home Screen first/i)).toBeInTheDocument()
    expect(screen.queryByTestId('scan-qr-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('mac-origin-input')).not.toBeInTheDocument()
    expect(screen.getByTestId('try-demo-mode-button')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('6-digit pairing code'), { target: { value: '123456' } })
    fireEvent.change(screen.getByLabelText('Device name'), { target: { value: 'Safari iPhone' } })
    fireEvent.click(screen.getByRole('button', { name: 'Pair device' }))

    await waitFor(() => {
      expect(onPaired).toHaveBeenCalledWith(
        expect.objectContaining({ device_id: 'dev-web-1', csrf_token: 'csrf-web-1' }),
      )
    })

    expect(mockApiFetch).toHaveBeenCalledWith(
      '/api/remote-access/pair',
      expect.objectContaining({
        method: 'POST',
        skipAuth: true,
      }),
    )
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('calls enterDemoMode when Try Demo Mode is clicked on web and native iOS', () => {
    const { unmount } = render(<RemotePairingScreen />)
    fireEvent.click(screen.getByTestId('try-demo-mode-button'))
    expect(mockEnterDemoMode).toHaveBeenCalledTimes(1)
    unmount()

    mockIsNativeIos.mockReturnValue(true)
    render(<RemotePairingScreen />)
    fireEvent.click(screen.getByTestId('try-demo-mode-button'))
    expect(mockEnterDemoMode).toHaveBeenCalledTimes(2)
  })

  it('hides the browser PWA tip and shows QR scan + manual host input on native iOS', () => {
    mockIsNativeIos.mockReturnValue(true)
    render(<RemotePairingScreen />)

    expect(screen.queryByText(/Add yourOS to your Home Screen first/i)).not.toBeInTheDocument()
    expect(screen.getByTestId('scan-qr-button')).toBeInTheDocument()
    expect(screen.getByTestId('mac-origin-input')).toBeInTheDocument()
    expect(screen.getByTestId('try-demo-mode-button')).toBeInTheDocument()
  })

  it('shows Mac Host Confirmation Card after QR scan before transmitting code, and saves Keychain pairing before onPaired', async () => {
    mockIsNativeIos.mockReturnValue(true)
    const callOrder: string[] = []
    mockSaveNativePairing.mockImplementation(async () => {
      callOrder.push('saveNativePairing')
    })
    const onPaired = vi.fn(() => {
      callOrder.push('onPaired')
    })

    mockScanQrCode.mockResolvedValue(
      JSON.stringify({
        v: 1,
        type: 'youros-pair',
        origin: 'https://studio-mac.tail4321.ts.net',
        code: '654321',
        mac: 'Studio Mac',
      }),
    )

    fetchMock.mockResolvedValue(
      jsonResponse({
        authenticated: true,
        device_id: 'dev-ios-1',
        label: 'My iPhone',
        permission: 'control',
        csrf_token: 'csrf-ios-1',
        session_token: 'native-secret-token-123',
      }),
    )

    render(<RemotePairingScreen onPaired={onPaired} />)

    fireEvent.click(screen.getByTestId('scan-qr-button'))

    const confirmCard = await screen.findByTestId('qr-confirmation-card')
    expect(confirmCard).toHaveTextContent('Studio Mac')
    expect(confirmCard).toHaveTextContent('https://studio-mac.tail4321.ts.net')
    expect(screen.queryByTestId('non-tailscale-host-warning')).not.toBeInTheDocument()
    // Must not transmit pairing code before user confirms the host.
    expect(mockFetchMacCapabilities).not.toHaveBeenCalled()
    expect(fetchMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('confirm-qr-pair-button'))

    await waitFor(() => {
      expect(onPaired).toHaveBeenCalled()
    })

    expect(mockFetchMacCapabilities).toHaveBeenCalledWith('https://studio-mac.tail4321.ts.net')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('https://studio-mac.tail4321.ts.net/api/remote-access/pair')
    expect(init?.credentials).toBe('omit')
    expect(init?.redirect).toBe('error')
    const headers = (init?.headers ?? {}) as Record<string, string>
    expect(headers.Authorization).toBeUndefined()
    expect(headers.authorization).toBeUndefined()
    const body = JSON.parse(String(init?.body))
    expect(body.code).toBe('654321')
    expect(body.client_type).toBe('native')

    expect(mockSaveNativePairing).toHaveBeenCalledWith(
      'https://studio-mac.tail4321.ts.net',
      'native-secret-token-123',
    )
    expect(callOrder).toEqual(['saveNativePairing', 'onPaired'])
  })

  it('shows explicit non-Tailscale warning on Mac Host Confirmation Card when QR origin is not *.ts.net', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockScanQrCode.mockResolvedValue(
      JSON.stringify({
        v: 1,
        type: 'youros-pair',
        origin: 'https://home.example.com',
        code: '112233',
        mac: 'Custom Mac',
      }),
    )

    render(<RemotePairingScreen />)
    fireEvent.click(screen.getByTestId('scan-qr-button'))

    const confirmCard = await screen.findByTestId('qr-confirmation-card')
    expect(confirmCard).toHaveTextContent('https://home.example.com')
    expect(screen.getByTestId('non-tailscale-host-warning')).toBeInTheDocument()
  })

  it('rejects invalid or non-HTTPS manual Mac origins without making network requests', async () => {
    mockIsNativeIos.mockReturnValue(true)
    render(<RemotePairingScreen />)

    const hostInput = screen.getByTestId('mac-origin-input')
    const codeInput = screen.getByLabelText('6-digit pairing code')
    fireEvent.change(codeInput, { target: { value: '123456' } })

    for (const badOrigin of ['http://mac.tail123.ts.net', '100.64.1.2', 'localhost', 'my-mac.local']) {
      fireEvent.change(hostInput, { target: { value: badOrigin } })
      fireEvent.click(screen.getByRole('button', { name: 'Pair device' }))

      const alert = await screen.findByTestId('remote-pairing-error')
      expect(alert).toBeInTheDocument()
      expect(mockFetchMacCapabilities).not.toHaveBeenCalled()
      expect(fetchMock).not.toHaveBeenCalled()
    }
  })

  it.each([
    [
      'unreachable',
      'Your computer may be asleep, Phone Access may be off, or yourOS on your computer may need an update.',
    ],
    [
      'mac_outdated',
      'Update yourOS on your computer to pair with the iOS app.',
    ],
    [
      'app_outdated',
      'Update the yourOS iOS app from the App Store to match your computer.',
    ],
    [
      'disabled',
      'Turn on Phone Access in Settings on your computer first.',
    ],
  ] as const)(
    'shows exact plain-English capability error for status=%s on native iOS',
    async (status, expectedMessage) => {
      mockIsNativeIos.mockReturnValue(true)
      mockFetchMacCapabilities.mockResolvedValue({ status })

      render(<RemotePairingScreen />)
      fireEvent.change(screen.getByTestId('mac-origin-input'), {
        target: { value: 'my-mac.tail1234.ts.net' },
      })
      fireEvent.change(screen.getByLabelText('6-digit pairing code'), {
        target: { value: '998877' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Pair device' }))

      expect(await screen.findByTestId('remote-pairing-error')).toHaveTextContent(expectedMessage)
      expect(fetchMock).not.toHaveBeenCalled()
    },
  )

  it('shows exact plain-English error on HTTP 401 from native /api/remote-access/pair', async () => {
    mockIsNativeIos.mockReturnValue(true)
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Invalid code' }, 401))

    render(<RemotePairingScreen />)
    fireEvent.change(screen.getByTestId('mac-origin-input'), {
      target: { value: 'https://my-mac.tail1234.ts.net' },
    })
    fireEvent.change(screen.getByLabelText('6-digit pairing code'), {
      target: { value: '123456' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Pair device' }))

    expect(await screen.findByTestId('remote-pairing-error')).toHaveTextContent(
      'That pairing code is invalid or expired. Generate a new code on your computer.',
    )
    expect(mockSaveNativePairing).not.toHaveBeenCalled()
  })

  it('shows camera permission guidance when scanQrCode rejects with CAMERA_DENIED', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockScanQrCode.mockRejectedValueOnce(new Error('CAMERA_DENIED'))

    render(<RemotePairingScreen />)
    fireEvent.click(screen.getByTestId('scan-qr-button'))

    expect(await screen.findByTestId('remote-pairing-error')).toHaveTextContent(
      'Allow camera access for yourOS in iOS Settings to scan QR codes, or enter your code manually below.',
    )
  })
})
