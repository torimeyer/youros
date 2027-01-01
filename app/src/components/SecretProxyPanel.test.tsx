import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SecretProxyPanel from './SecretProxyPanel'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

function mockApprovalStatus(status: Record<string, unknown>) {
  mockedGet.mockImplementation(async (path: string) => {
    if (path === '/secrets/approval/status') return status
    if (path === '/secret-proxy/rules') return { rules: [] }
    if (path === '/secrets') return { secrets: [] }
    return {}
  })
}

describe('SecretProxyPanel approval copy', () => {
  beforeEach(() => {
    vi.resetAllMocks()
  })

  it('renders Mac approvals copy when platform_label is Mac', async () => {
    mockApprovalStatus({
      supported: true,
      action: null,
      seconds: 0,
      platform_label: 'Mac',
      auth_method_label: 'Touch ID or your Mac password',
    })

    render(<SecretProxyPanel />)

    expect(await screen.findByRole('heading', { name: 'Mac approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require Touch ID or your Mac password\./),
    ).toBeInTheDocument()
  })

  it('renders Windows approvals copy when platform_label is Windows', async () => {
    mockApprovalStatus({
      supported: true,
      action: null,
      seconds: 0,
      platform_label: 'Windows',
      auth_method_label: 'Windows Hello or your Windows password',
    })

    render(<SecretProxyPanel />)

    expect(await screen.findByRole('heading', { name: 'Windows approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require Windows Hello or your Windows password\./),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Touch ID/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Mac approvals/)).not.toBeInTheDocument()
  })

  it('renders Linux approvals copy when platform_label is Linux', async () => {
    mockApprovalStatus({
      supported: true,
      action: null,
      seconds: 0,
      platform_label: 'Linux',
      auth_method_label: 'your Linux account password',
    })

    render(<SecretProxyPanel />)

    expect(await screen.findByRole('heading', { name: 'Linux approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require your Linux account password\./),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Touch ID/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Mac approvals/)).not.toBeInTheDocument()
  })

  it.each([
    ['Mac', 'macOS owner verification'],
    ['Windows', 'Windows owner verification'],
    ['Linux', 'Linux owner verification'],
    [null, 'owner verification on this computer'],
  ] as const)(
    'renders unsupported host banner honestly for platform_label=%s',
    async (platformLabel, expectedVerification) => {
      mockApprovalStatus({
        supported: false,
        action: null,
        seconds: 0,
        ...(platformLabel !== null ? { platform_label: platformLabel } : {}),
      })

      render(<SecretProxyPanel />)

      const banner = await screen.findByRole('status')
      expect(banner).toHaveTextContent(
        `Sensitive changes require ${expectedVerification}. This host cannot approve changes to credentials, tool servers, review settings, webhooks or trust files.`,
      )
      if (platformLabel !== 'Mac') {
        expect(banner).not.toHaveTextContent(/macOS/i)
      }
    },
  )

  it('renders neutral wording when platform metadata is missing', async () => {
    mockApprovalStatus({
      supported: true,
      action: null,
      seconds: 0,
    })

    render(<SecretProxyPanel />)

    expect(await screen.findByRole('heading', { name: 'Owner approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require owner verification on this computer\./),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Mac approvals/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Touch ID/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/your Mac/i)).not.toBeInTheDocument()
  })

  it('preserves platform heading and description after Grant and Revoke when response omits platform metadata', async () => {
    mockApprovalStatus({
      supported: true,
      action: null,
      seconds: 0,
      platform_label: 'Windows',
      auth_method_label: 'Windows Hello or your Windows password',
    })
    mockedPost.mockImplementation(async (path: string) => {
      if (path === '/secrets/approval/grant') {
        return { action: 'secret.save', seconds: 300 }
      }
      if (path === '/secrets/approval/revoke') {
        return { action: null, seconds: 0 }
      }
      return {}
    })

    render(<SecretProxyPanel />)

    expect(await screen.findByRole('heading', { name: 'Windows approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require Windows Hello or your Windows password\./),
    ).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Action to allow once'), {
      target: { value: 'secret.save' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))

    expect(await screen.findByLabelText('Approval exception')).toHaveTextContent(
      'Save or replace a secret allowed once.',
    )
    expect(screen.getByRole('heading', { name: 'Windows approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require Windows Hello or your Windows password\./),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Owner approvals' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Revoke exception' }))

    await waitFor(() => {
      expect(screen.queryByLabelText('Approval exception')).not.toBeInTheDocument()
    })
    expect(screen.getByRole('heading', { name: 'Windows approvals' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sensitive changes require Windows Hello or your Windows password\./),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Owner approvals' })).not.toBeInTheDocument()
  })
})
