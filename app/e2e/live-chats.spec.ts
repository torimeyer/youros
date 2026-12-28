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

async function seed(page: Page) {
  await page.route('**/api/settings', (route) => route.fulfill({
    json: { onboarded: true, os_name: 'yourOS', dark_mode: true, accent_color: 'blue' },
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

for (const [size, viewport] of Object.entries({
  desktop: { width: 1440, height: 900 },
  phone: { width: 390, height: 844 },
  sideways: { width: 844, height: 390 },
})) {
  test(`all three AIs show in Active Sessions and each chat opens (${size})`, async ({ page }) => {
    await page.setViewportSize(viewport)
    await seed(page)
    await page.goto('/agents')
    const section = page.getByTestId('live-chats')
    await expect(section.getByTestId('live-chat-claude')).toContainText('Working')
    await expect(section.getByTestId('live-chat-codex')).toContainText('Quiet for 4m')
    await expect(section.getByTestId('live-chat-antigravity')).toContainText('Gemini')
    await section.scrollIntoViewIfNeeded()
    if (SHOTS_DIR) {
      fs.mkdirSync(SHOTS_DIR, { recursive: true })
      await page.screenshot({ path: path.join(SHOTS_DIR, `${size}-list.png`) })
    }

    for (const [source, name] of [['claude', 'Claude'], ['codex', 'Codex'], ['antigravity', 'Gemini']]) {
      await section.getByTestId(`live-chat-${source}`).click()
      const panel = page.getByTestId('live-chat-panel')
      await expect(panel.getByText(`${source} message 21.`)).toBeInViewport()
      await expect(panel.getByText(name, { exact: true }).first()).toBeVisible()

      const box = (await panel.boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(Math.round(box.x + box.width)).toBeLessThanOrEqual(viewport.width)
      expect(Math.round(box.y + box.height)).toBeLessThanOrEqual(viewport.height)
      const scroll = panel.getByTestId('live-chat-scroll')
      expect(await scroll.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
      const close = panel.getByRole('button', { name: 'Close chat' })
      const closeBox = (await close.boundingBox())!
      expect(Math.min(closeBox.width, closeBox.height)).toBeGreaterThanOrEqual(44)
      if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, `${size}-${source}.png`) })
      await close.click()
      await expect(panel).toBeHidden()
    }
  })
}

test('earlier messages load above without moving what you were reading', async ({ page }) => {
  await seed(page)
  await page.goto('/sessions')
  await page.getByTestId('live-chat-codex').click()
  const scroll = page.getByTestId('live-chat-scroll')
  await expect(scroll.getByText('codex message 21.')).toBeInViewport()
  await scroll.evaluate((el) => { el.scrollTop = 0 })
  const first = scroll.getByText('codex message 10.')
  const before = (await first.boundingBox())!.y
  await scroll.getByRole('button', { name: 'Show earlier messages' }).click()
  await expect(scroll.getByText('codex message 0.')).toBeAttached()
  // The button above it goes away, so allow for its height.
  expect(Math.abs((await first.boundingBox())!.y - before)).toBeLessThan(70)
})
