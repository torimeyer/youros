import { test, expect } from '@playwright/test'
import net from 'node:net'

async function getFreePort(): Promise<number> {
  return await new Promise((resolve, reject) => {
    const server = net.createServer()
    server.unref()
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr ? addr.port : 0
      server.close((err) => (err ? reject(err) : resolve(port)))
    })
  })
}

test.use({
  viewport: { width: 390, height: 844 },
  actionTimeout: 20_000,
})

const APPEARS = { timeout: 20_000 }

test.describe('Phone Companion flow (390x844)', () => {
  test('unpaired phone sees Pairing Screen at /, pairs with 6-digit code, sees Home and full approval action, and returns to Pairing Screen on revoke', async ({
    page,
  }) => {
    let paired = false
    let revoked = false
    const expectedCsrf = 'e2e-phone-csrf-token-987'
    let capturedApproveCsrf: string | undefined

    const tailMarker = 'rm -rf /tmp/dangerous-cleanup-target-at-end'
    const longFullAction =
      'echo "inspecting workspace files and verifying deployment artifacts across build folders" && ls -la /tmp/workspace && echo "done checking" && ' +
      tailMarker

    await page.route('**/api/remote-access/session', async (route) => {
      if (!paired || revoked) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            is_remote: true,
            enabled: true,
            authenticated: false,
            device_id: null,
            label: null,
            permission: null,
          }),
        })
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          is_remote: true,
          enabled: true,
          authenticated: true,
          device_id: 'dev-iphone-e2e',
          label: 'Tori iPhone',
          permission: 'control',
          csrf_token: expectedCsrf,
        }),
      })
    })

    await page.route('**/api/remote-access/pair', async (route) => {
      const body = route.request().postDataJSON() as { code?: string; label?: string }
      if (body?.code === '654321') {
        paired = true
        revoked = false
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            authenticated: true,
            device_id: 'dev-iphone-e2e',
            label: body.label || 'Tori iPhone',
            permission: 'control',
            csrf_token: expectedCsrf,
          }),
        })
        return
      }
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Invalid pairing code' }),
      })
    })

    await page.route('**/api/settings**', async (route) => {
      if (revoked) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Device session revoked' }),
        })
        return
      }
      if (!paired) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Remote session required' }),
        })
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          onboarded: true,
          os_name: 'yourOS',
          dark_mode: true,
          accent_color: 'blue',
          enterprise_enabled: false,
        }),
      })
    })

    await page.route('**/api/chat/tool-approvals/pending', async (route) => {
      if (!paired || revoked) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ approvals: [] }),
        })
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          approvals: [
            {
              approval_id: 'appr-e2e-1',
              tool: 'run_command',
              status: 'pending',
              summary: 'Run command: echo "inspecting workspace files..."',
              full_action: longFullAction,
            },
          ],
        }),
      })
    })

    await page.route('**/api/chat/tool-approvals/appr-e2e-1/approve', async (route) => {
      capturedApproveCsrf = route.request().headers()['x-youros-csrf']
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          approval_id: 'appr-e2e-1',
          status: 'executed',
          execution_result: 'Command completed',
        }),
      })
    })

    // 1. Unpaired phone opening `/` sees Pairing Screen, never OnboardingWizard.
    await page.goto('/')
    await expect(page.getByTestId('remote-pairing-screen')).toBeVisible(APPEARS)
    await expect(page.getByText(/Connect your providers/i)).toHaveCount(0)

    // 2. Enter 6-digit code and pair.
    await page.getByLabel('6-digit pairing code').fill('654321')
    await page.getByLabel('Device name').fill('Tori iPhone')
    await page.getByRole('button', { name: 'Pair device' }).click()

    // 3. Paired phone sees main app shell (Home) instead of Pairing Screen.
    await expect(page.getByTestId('main-content')).toBeVisible(APPEARS)
    await expect(page.getByTestId('remote-pairing-screen')).toHaveCount(0)

    // 4. Full untruncated approval action (>150 chars) is visible before Approve,
    // and Approve sends X-YourOS-CSRF header.
    const fullActionBlock = page.getByTestId('approval-full-action')
    await expect(fullActionBlock).toBeVisible(APPEARS)
    await expect(fullActionBlock).toContainText(tailMarker)

    await page.getByRole('button', { name: 'Approve' }).click()
    await expect(page.getByTestId('approval-feedback')).toContainText(
      'Done: Run command: echo',
      APPEARS,
    )
    expect(capturedApproveCsrf).toBe(expectedCsrf)

    // 5. Revoking the device triggers remote-revoked and returns cleanly to Pairing Screen.
    revoked = true
    await page.evaluate(() => {
      window.dispatchEvent(
        new CustomEvent('youros:remote-revoked', {
          detail: { message: 'Device session revoked' },
        }),
      )
    })
    await expect(page.getByTestId('remote-pairing-screen')).toBeVisible(APPEARS)
    await expect(page.getByTestId('remote-pairing-error')).toContainText(
      'Device session revoked',
    )
  })

  test('phone sees disabled message when Phone Access is turned off on the Mac', async ({
    page,
  }) => {
    await page.route('**/api/remote-access/session', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          is_remote: true,
          enabled: false,
          authenticated: false,
        }),
      })
    })

    await page.goto('/')
    await expect(page.getByTestId('remote-access-disabled-screen')).toBeVisible(APPEARS)
    await expect(
      page.getByText('Phone access is turned off on your computer'),
    ).toBeVisible()
    await expect(page.getByText(/Connect your providers/i)).toHaveCount(0)
  })

  test('real remote listener: pairs with a live 6-digit code, loads Home, and clears automatically on revoke without synthetic events', async ({
    page,
    request,
  }) => {
    const apiBase = process.env.E2E_API_BASE_URL || 'http://127.0.0.1:18000'
    const remotePort = await getFreePort()
    const remoteBase = `http://127.0.0.1:${remotePort}`

    // Ensure the isolated test backend is marked onboarded so Home loads after pairing.
    const settingsRes = await request.patch(`${apiBase}/api/settings`, {
      data: { onboarded: true, os_name: 'yourOS' },
    })
    expect(settingsRes.ok()).toBe(true)

    // Enable the real remote listener on an isolated ephemeral port.
    const enableRes = await request.put(`${apiBase}/api/remote-access/config`, {
      data: {
        enabled: true,
        port: remotePort,
        tailscale_host: '127.0.0.1',
      },
    })
    expect(enableRes.ok()).toBe(true)

    try {
      // Wait for the real remote listener to accept connections.
      await expect
        .poll(
          async () => {
            try {
              const res = await request.get(`${remoteBase}/api/remote-access/session`)
              if (!res.ok()) return null
              const data = (await res.json()) as {
                is_remote?: boolean
                authenticated?: boolean
                enabled?: boolean
              }
              return data.is_remote && data.enabled && !data.authenticated
                ? 'ready'
                : 'unexpected'
            } catch {
              return null
            }
          },
          { timeout: 15_000, intervals: [200, 300, 500] },
        )
        .toBe('ready')

      // Check whether the real remote listener is serving the built frontend bundle.
      const rootRes = await request.get(`${remoteBase}/`)
      const rootContentType = rootRes.headers()['content-type'] || ''
      test.skip(
        !rootRes.ok() || !rootContentType.includes('text/html'),
        'Real remote listener UI check requires built app/dist/index.html',
      )

      // Generate a real 6-digit pairing code on the local API.
      const codeRes = await request.post(`${apiBase}/api/remote-access/pairing-code`, {
        data: { label: 'Playwright Real Phone', permission: 'control' },
      })
      expect(codeRes.ok()).toBe(true)
      const codeBody = (await codeRes.json()) as { code: string }
      expect(codeBody.code).toMatch(/^\d{6}$/)

      // 1. Open the real remote listener URL directly with zero route mocking.
      await page.goto(`${remoteBase}/`)
      await expect(page.getByTestId('remote-pairing-screen')).toBeVisible(APPEARS)
      await expect(page.getByText(/Connect your providers/i)).toHaveCount(0)

      // 2. Pair using the real 6-digit code.
      await page.getByLabel('6-digit pairing code').fill(codeBody.code)
      await page.getByLabel('Device name').fill('Playwright Real Phone')
      await page.getByRole('button', { name: 'Pair device' }).click()

      // 3. Verify Home loads on the real remote listener.
      await expect(page.getByTestId('main-content')).toBeVisible(APPEARS)
      await expect(page.getByTestId('remote-pairing-screen')).toHaveCount(0)

      // 4. Find the newly paired device on the local API and revoke it.
      const devicesRes = await request.get(`${apiBase}/api/remote-access/devices`)
      expect(devicesRes.ok()).toBe(true)
      const devicesBody = (await devicesRes.json()) as {
        devices: Array<{ device_id: string; label: string; revoked: boolean }>
      }
      const pairedDevice = devicesBody.devices.find(
        (d) => !d.revoked && d.label === 'Playwright Real Phone',
      )
      expect(pairedDevice).toBeDefined()

      const revokeRes = await request.post(
        `${apiBase}/api/remote-access/devices/${encodeURIComponent(pairedDevice!.device_id)}/revoke`,
      )
      expect(revokeRes.ok()).toBe(true)

      // 5. Verify the phone screen clears back to Pairing Screen automatically
      // WITHOUT manually firing youros:remote-revoked.
      await expect(page.getByTestId('remote-pairing-screen')).toBeVisible(APPEARS)
      await expect(page.getByTestId('main-content')).toHaveCount(0)
    } finally {
      await request
        .put(`${apiBase}/api/remote-access/config`, {
          data: { enabled: false },
        })
        .catch(() => {})
    }
  })
})
