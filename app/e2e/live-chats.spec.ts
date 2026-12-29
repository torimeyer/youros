import { test, expect, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'

const SHOTS_DIR = process.env.LIVE_CHATS_SHOTS_DIR || ''

const row = (source: string, provider: string, app: string, title: string, state: string, age: number) => ({
  key: `${source}:sample-${source}`, source, id: `sample-${source}`, provider, app, title, project: 'checkout-app',
  last_active_at: new Date(Date.now() - age * 1000).toISOString(), age_seconds: age, state, background: false,
})
const CHATS = [
  row('claude', 'claude', 'Claude Code', 'Fix the discount code on the checkout page', 'working', 4),
  row('codex', 'codex', 'Codex', 'Review the checkout plan', 'open', 240),
  row('antigravity', 'gemini', 'Antigravity', 'Design the order confirmation screen for phones', 'open', 900),
  row('gemini-cli', 'gemini', 'Gemini CLI', 'Summarize the release notes', 'earlier', 9000),
]
const messages = (name: string, from: number, count: number) =>
  Array.from({ length: count }, (_, i) => ({
    key: `${from + i}`,
    role: (from + i) % 2 ? 'assistant' : 'user',
    text: `${name} message ${from + i}. ${'The discount applies before tax. '.repeat(4)}\n\n\`a-very-long-unbroken-file-name-${'x'.repeat(90)}.ts\``,
    steps: (from + i) % 2 ? ['Ran a command', 'Ran a command', 'Edited a file'] : [],
    timestamp: new Date(Date.UTC(2026, 11, 27, 18, from + i)).toISOString(),
  }))

async function seed(page: Page, dark = true) {
  await page.addInitScript((on) => localStorage.setItem('myos-dark-mode', String(on)), dark)
  await page.route('**/api/settings', (route) => route.fulfill({
    json: { onboarded: true, os_name: 'yourOS', dark_mode: dark, accent_color: 'blue' },
  }))
  await page.route('**/api/sessions/chats', (route) => route.fulfill({ json: { chats: CHATS, unavailable: [] } }))
  await page.route('**/api/sessions/chats/*/*', (route) => {
    const url = new URL(route.request().url())
    const name = url.pathname.split('/').at(-2) || ''
    return route.fulfill({
      json: url.searchParams.has('before')
        ? { messages: messages(name, 0, 10), earlier: null }
        : { messages: messages(name, 10, 12), earlier: 500 },
    })
  })
}

async function openChatList(page: Page, width: number) {
  // The chats list stays beside the conversation from 1024px up.
  if (width >= 1024) {
    const sidebarList = page.getByTestId('chat-list').first()
    await expect(sidebarList).toBeVisible({ timeout: 15_000 })
    return sidebarList
  }
  const switcher = page.getByTestId('session-switcher-trigger')
  await expect(switcher).toBeVisible({ timeout: 15_000 })
  await switcher.click()
  const sheet = page.getByTestId('chat-sessions-sheet')
  await expect(sheet).toBeVisible({ timeout: 10_000 })
  return sheet
}

for (const [size, viewport] of Object.entries({
  wide1512: { width: 1512, height: 900 },
  desktop1440: { width: 1440, height: 900 },
  laptop1280: { width: 1280, height: 800 },
  compact1024: { width: 1024, height: 768 },
  phone390: { width: 390, height: 844 },
  sideways844: { width: 844, height: 390 },
})) {
  test(`unified /chat list opens outside chats with Continue here (${size})`, async ({ page }) => {
    await page.setViewportSize(viewport)
    await seed(page, size !== 'desktop1440')
    await page.goto('/chat')

    const list = await openChatList(page, viewport.width)
    await expect(list).toContainText('Fix the discount code on the checkout page')
    await expect(list).toContainText('Review the checkout plan')
    await expect(list).toContainText('Design the order confirmation screen for phones')

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    )
    expect(overflow, 'page does not scroll sideways').toBeLessThanOrEqual(1)

    if (SHOTS_DIR) {
      fs.mkdirSync(SHOTS_DIR, { recursive: true })
      await page.screenshot({ path: path.join(SHOTS_DIR, `${size}-list.png`) })
    }

    await list.getByText('Review the checkout plan').first().click()
    const scroll = page.getByTestId('live-chat-scroll')
    await expect(scroll.getByText('codex message 21.')).toBeVisible({ timeout: 15_000 })
    expect(await scroll.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await expect(page.getByRole('button', { name: /Continue/i }).first()).toBeVisible()

    if (SHOTS_DIR) {
      await page.screenshot({ path: path.join(SHOTS_DIR, `${size}-codex.png`) })
    }
  })
}

test('earlier messages load above without moving what you were reading on /chat', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await seed(page, true)
  await page.goto('/chat')
  const list = await openChatList(page, 1440)
  await list.getByText('Review the checkout plan').first().click()
  const scroll = page.getByTestId('live-chat-scroll')
  await expect(scroll.getByText('codex message 21.')).toBeInViewport()
  await scroll.evaluate((el) => { el.scrollTop = 0 })
  const first = scroll.getByText('codex message 10.')
  const before = (await first.boundingBox())!.y
  await scroll.getByRole('button', { name: 'Show earlier messages' }).click()
  await expect(scroll.getByText('codex message 0.')).toBeAttached()
  expect(Math.abs((await first.boundingBox())!.y - before)).toBeLessThan(70)
})

test('/sessions redirects to /agents', async ({ page }) => {
  await seed(page, true)
  await page.goto('/sessions')
  await expect(page).toHaveURL(/\/agents$/)
})
