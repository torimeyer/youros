import { test, expect, type Page } from '@playwright/test'

// The Chats list: one small arrow to open and close it, and filters by app and
// by time. The chats are made up here, so no real ones are read.

const HOUR = 3_600_000
const chat = (source: string, app: string, title: string, hoursAgo: number) => ({
  key: `${source}:${title}`, source, id: title.replace(/\s/g, '-'), provider: source === 'antigravity' ? 'gemini' : source, app, title,
  project: 'demo', last_active_at: new Date(Date.now() - hoursAgo * HOUR).toISOString(), age_seconds: hoursAgo * 3600,
  state: 'earlier', background: false,
})
const RECENT = [chat('claude', 'Claude Code', 'Fix the login page', 2), chat('codex', 'Codex', 'Review the plan', 3)]
const OLDER = [...RECENT, chat('antigravity', 'Antigravity', 'Draw the icons', 24 * 5)]

async function openChats(page: Page, width: number, height: number) {
  await page.setViewportSize({ width, height })
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fulfill({ json: {} })
    const response = await route.fetch()
    return route.fulfill({ response, json: { ...(await response.json()), onboarded: true } })
  })
  await page.route('**/api/sessions/chats*', (route) => {
    const days = Number(new URL(route.request().url()).searchParams.get('days') ?? 1)
    return route.fulfill({ json: { chats: days >= 7 ? OLDER : RECENT, unavailable: [] } })
  })
  await page.goto('/chat')
  await expect(page.getByTestId('chat-conversation-column')).toBeVisible({ timeout: 20_000 })
}

for (const [name, width, height] of [['desktop', 1440, 900], ['phone', 390, 844], ['phone on its side', 844, 390]] as const) {
  test(`${name}: one arrow opens and closes the list, and the filters fit`, async ({ page }) => {
    await openChats(page, width, height)
    const compact = width < 1024
    const list = page.getByTestId(compact ? 'mobile-chats-drawer-panel' : 'chat-page-sidebar')
    const open = page.getByTestId(compact ? 'mobile-chat-open-drawer' : 'chat-header-switcher')
    const closeId = compact ? 'mobile-chats-drawer-close' : 'chat-list-close'
    const close = page.getByTestId(closeId)

    if (compact) {
      await expect(list).toBeHidden()
      await expect(open).toHaveAttribute('aria-expanded', 'false')
      await open.click()
    }
    await expect(list).toBeVisible()
    await expect(open).toHaveAttribute('aria-expanded', 'true')

    const inside = (await list.boundingBox())!
    await page.getByTestId('chat-filter-period').selectOption('dates')
    for (const id of ['chat-filter-app', 'chat-filter-period', 'chat-filter-from', 'chat-filter-to', closeId]) {
      const box = (await page.getByTestId(id).boundingBox())!
      expect(box.x, id).toBeGreaterThanOrEqual(inside.x)
      expect(box.x + box.width, id).toBeLessThanOrEqual(inside.x + inside.width + 1)
    }
    if (process.env.CHAT_SHOTS) await page.screenshot({ path: `${process.env.CHAT_SHOTS}/chats-${name.replace(/ /g, '-')}.png` })

    await close.click()
    await expect(list).toBeHidden()
    await expect(open).toHaveAttribute('aria-expanded', 'false')
    await open.click()
    await expect(list).toBeVisible()
    await expect(open).toHaveAttribute('aria-expanded', 'true')
  })
}

test('filters by app, and finds older chats when asked for a longer time', async ({ page }) => {
  await openChats(page, 1440, 900)
  const list = page.getByTestId('chat-page-sidebar')
  await expect(list.getByText('Fix the login page')).toBeVisible()
  await page.getByTestId('chat-filter-app').selectOption('codex')
  await expect(list.getByText('Review the plan')).toBeVisible()
  await expect(list.getByText('Fix the login page')).toBeHidden()
  await page.getByTestId('chat-filter-app').selectOption('antigravity')
  await expect(list.getByText('No matching chats')).toBeVisible()
  await page.getByTestId('chat-filter-period').selectOption('7d')
  await expect(list.getByText('Draw the icons')).toBeVisible()
})

test('Tasks switch between list and board, and Templates keep favorites first', async ({ page }) => {
  await openChats(page, 1440, 900)
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/tasks')
    await page.getByRole('button', { name: 'List view' }).click()
    await expect(page.getByRole('button', { name: 'New Task' })).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('board-view')).toBeHidden()
    if (process.env.CHAT_SHOTS) await page.screenshot({ path: `${process.env.CHAT_SHOTS}/tasks-list-${width}.png` })
    await page.getByRole('button', { name: 'Board view' }).click()
    await expect(page.getByTestId('board-view')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
    if (process.env.CHAT_SHOTS) await page.screenshot({ path: `${process.env.CHAT_SHOTS}/tasks-board-${width}.png` })
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/agents?tab=templates')
  await page.getByRole('button', { name: 'Add Deep Research to favorites' }).click({ timeout: 20_000 })
  await expect(page.getByTestId('templates-favorites').getByText('Deep Research')).toBeVisible()
  if (process.env.CHAT_SHOTS) await page.screenshot({ path: `${process.env.CHAT_SHOTS}/templates.png` })
})
