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
let preTestSettingsSnapshot: Record<string, unknown> | null = null

test.beforeEach(async ({ request }) => {
  const snapshotRes = await request.get(`${API_BASE}/api/settings`)
  expect(snapshotRes.ok()).toBeTruthy()
  preTestSettingsSnapshot = (await snapshotRes.json()) as Record<string, unknown>

  const resetRes = await request.patch(`${API_BASE}/api/settings`, {
    data: { onboarded: false },
  })
  expect(resetRes.ok()).toBeTruthy()
})

test.afterEach(async ({ request }) => {
  if (!preTestSettingsSnapshot) return
  const restorePayload: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(preTestSettingsSnapshot)) {
    if (key.startsWith('has_')) continue
    if (typeof value === 'string' && value.startsWith('****')) continue
    restorePayload[key] = value
  }
  await request.patch(`${API_BASE}/api/settings`, { data: restorePayload })
  preTestSettingsSnapshot = null
})

// ---------------------------------------------------------------------------
// Personal onboarding: 3-step happy path (Connect -> Tracking -> Personalize)
// ---------------------------------------------------------------------------

test('personal onboarding happy path', async ({ page }) => {
  await page.goto('/')
  const wizard = page.getByTestId('onboarding-wizard')
  await expect(wizard).toBeVisible()

  // Step 1: Connect (Readiness & ostk trust)
  await expect(page.getByTestId('step-connect')).toBeVisible()
  await page.getByTestId('next-button').click()

  // Step 2: Tracking
  await expect(page.getByTestId('step-tracking')).toBeVisible()
  await page.getByTestId('skip-button').click()

  // Step 3: Personalize (Name your OS + Pick your theme)
  await expect(page.getByTestId('step-personalize')).toBeVisible()
  await page.getByTestId('os-name-input').fill('AlexOS')
  await page.getByTestId('theme-light').click()
  await expect(page.getByTestId('summary-os-name')).toHaveText('AlexOS')
  await expect(page.getByTestId('summary-theme')).toHaveText('Light')
  await page.getByTestId('finish-button').click()

  // Should land on the dashboard
  await expect(wizard).not.toBeVisible()
  await expect(page).toHaveURL('/')
})

// ---------------------------------------------------------------------------
// Skip-through: skippable steps advance cleanly to Personalize
// ---------------------------------------------------------------------------

test('skip-through flow completes without filling anything', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('onboarding-wizard')).toBeVisible()
  await expect(page.getByTestId('step-connect')).toBeVisible()

  const skippableSteps = ['step-connect', 'step-tracking']
  for (const stepId of skippableSteps) {
    await expect(page.getByTestId(stepId)).toBeVisible()
    await page.getByTestId('skip-button').click()
  }

  await expect(page.getByTestId('step-personalize')).toBeVisible()
  await page.getByTestId('finish-button').click()
  await expect(page.getByTestId('onboarding-wizard')).not.toBeVisible()
})

// ---------------------------------------------------------------------------
// Progress dots track the 3 personal steps
// ---------------------------------------------------------------------------

test('progress dots advance with each step', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('onboarding-wizard')).toBeVisible()
  await expect(page.getByTestId('step-connect')).toBeVisible()
  await expect(page.getByTestId('progress-dots')).toBeVisible()

  const dots = page.getByTestId('progress-dots').locator('div')
  const dotCount = await dots.count()
  expect(dotCount).toBe(3)

  const firstDotClasses = await dots.nth(0).getAttribute('class')
  expect(firstDotClasses).toContain('bg-blue-500')

  await page.getByTestId('next-button').click()
  await expect(page.getByTestId('step-tracking')).toBeVisible()

  const secondDotClasses = await dots.nth(1).getAttribute('class')
  expect(secondDotClasses).toContain('bg-blue-500')
})

// ---------------------------------------------------------------------------
// Plain language: no jargon in onboarding steps
// ---------------------------------------------------------------------------

test('onboarding uses plain language throughout', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('onboarding-wizard')).toBeVisible()

  const jargonTerms = [
    'SWR', 'Monte Carlo', 'real return', 'API endpoint',
    'OAuth', 'SSO', 'token refresh', 'webhook',
  ]

  const steps = ['step-connect', 'step-tracking', 'step-personalize']
  for (const stepId of steps) {
    await expect(page.getByTestId(stepId)).toBeVisible()
    const text = await page.getByTestId(stepId).textContent()
    for (const term of jargonTerms) {
      expect(text?.toLowerCase()).not.toContain(term.toLowerCase())
    }
    if (stepId !== 'step-personalize') {
      await page.getByTestId('skip-button').click()
    }
  }
})

// ---------------------------------------------------------------------------
// Back button navigates to the previous step
// ---------------------------------------------------------------------------

test('back button returns to previous step', async ({ page }) => {
  await page.goto('/')

  await expect(page.getByTestId('step-connect')).toBeVisible()
  await page.getByTestId('next-button').click()
  await expect(page.getByTestId('step-tracking')).toBeVisible()

  await page.getByTestId('back-button').click()
  await expect(page.getByTestId('step-connect')).toBeVisible()
})

// ---------------------------------------------------------------------------
// Enter key finishes from OS name input on Personalize
// ---------------------------------------------------------------------------

test('enter key finishes onboarding from OS name input', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('step-connect')).toBeVisible()
  await page.getByTestId('next-button').click()
  await expect(page.getByTestId('step-tracking')).toBeVisible()
  await page.getByTestId('next-button').click()

  await expect(page.getByTestId('step-personalize')).toBeVisible()
  await page.getByTestId('os-name-input').fill('AlexOS')
  await page.getByTestId('os-name-input').press('Enter')

  await expect(page.getByTestId('onboarding-wizard')).not.toBeVisible()
  await expect(page).toHaveURL('/')
})

// ---------------------------------------------------------------------------
// Connect step: provider selection and optional cards
// ---------------------------------------------------------------------------

test('connect step allows provider selection', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('step-connect')).toBeVisible()

  const anthropicBtn = page.getByTestId('provider-Anthropic')
  await expect(anthropicBtn).toBeVisible()
  await expect(anthropicBtn.getByText('Selected')).toBeVisible()

  await page.getByTestId('provider-Google Gemini').click()
  await expect(page.getByTestId('provider-Google Gemini').getByText('Selected')).toBeVisible()
})

// Work mode is off for a new install. OnboardingWizard.test.tsx covers it on.
test('Atlassian setup card stays hidden in personal setup', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('step-connect')).toBeVisible()
  await expect(page.getByTestId('onboarding-github-card')).toBeVisible()
  await expect(page.getByTestId('onboarding-atlassian-card')).toHaveCount(0)
})

test('GitHub setup card is visible in Connect step when not connected', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('step-connect')).toBeVisible()
  await expect(page.getByTestId('onboarding-github-card')).toBeVisible()
})
