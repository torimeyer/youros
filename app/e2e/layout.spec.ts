import { test, expect } from '@playwright/test'
import { existsSync } from 'node:fs'
import { join } from 'node:path'

function resolveApiBase(): string {
  if (process.env.E2E_API_BASE_URL) {
    return process.env.E2E_API_BASE_URL.replace(/\/+$/, '')
  }
  if (process.env.E2E_BASE_URL) {
    const parsed = new URL(process.env.E2E_BASE_URL)
    if (process.env.E2E_API_PORT) {
      return `${parsed.protocol}//${parsed.hostname}:${process.env.E2E_API_PORT}`
    }
    return parsed.origin
  }
  const apiPort = Number(process.env.E2E_API_PORT || 18000)
  const yourosHome = process.env.YOUROS_HOME
  const hasCerts = Boolean(
    yourosHome &&
      existsSync(join(yourosHome, 'localhost.key')) &&
      existsSync(join(yourosHome, 'localhost.crt')),
  )
  const scheme = hasCerts ? 'https' : 'http'
  return `${scheme}://127.0.0.1:${apiPort}`
}

const API_BASE = resolveApiBase()

// The dashboard keeps checking for updates, so the network never goes idle.
// Wait for the footer itself.
test.use({ actionTimeout: 20_000 })
const appears = { timeout: 20_000 }

test.beforeEach(async ({ request }) => {
  const res = await request.patch(`${API_BASE}/api/settings`, {
    data: { onboarded: true },
  })
  expect(res.ok()).toBeTruthy()
})

// ---------------------------------------------------------------------------
// Global footer: present on every authenticated route
// ---------------------------------------------------------------------------

test('footer is visible on the dashboard', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('footer')).toBeVisible(appears)
  await expect(page.getByTestId('footer-link-about')).toBeVisible()
  await expect(page.getByTestId('footer-link-privacy')).toBeVisible()
})

test('footer About link points to /about', async ({ page }) => {
  await page.goto('/')
  const aboutLink = page.getByTestId('footer-link-about')
  await expect(aboutLink).toHaveAttribute('href', '/about', appears)
})

test('footer Privacy link points to /privacy', async ({ page }) => {
  await page.goto('/')
  const privacyLink = page.getByTestId('footer-link-privacy')
  await expect(privacyLink).toHaveAttribute('href', '/privacy', appears)
})
