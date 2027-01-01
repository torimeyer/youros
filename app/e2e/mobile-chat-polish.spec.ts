import { test, expect } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'

const SHOTS_DIR = process.env.MOBILE_POLISH_SHOTS_DIR || ''

async function maybeShot(page: import('@playwright/test').Page, name: string) {
  if (!SHOTS_DIR) return
  fs.mkdirSync(SHOTS_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOTS_DIR, name), fullPage: false })
}

async function seedAppRoutes(page: import('@playwright/test').Page) {
  let memoryContent = '# Memory\n\n## Facts\n- Prefers plain language\n- Uses Codex and Claude together\n'
  const longAssistantText =
    'Here is the complete breakdown of the discount code audit across both repositories. ' +
    'Every endpoint now validates promo code syntax, checks expiration timestamps in UTC, enforces single-use redemption atomically inside a transaction, ' +
    'and returns clear plain-language banners when a code is expired or maxed out. ' +
    'TAIL_MARKER_FULL_COPY_VERIFIED_9912'

  await page.route('**/api/settings**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        onboarded: true,
        os_name: 'yourOS',
        dark_mode: false,
        accent_color: 'blue',
        enterprise_enabled: false,
        default_model: 'codex',
        codex_model: 'gpt-6.3-astra',
      }),
    })
  })

  await page.route('**/api/chat/models', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        models: [
          { key: 'claude', label: 'Claude', state: 'ready' },
          { key: 'gemini', label: 'Gemini', state: 'ready' },
          { key: 'codex', label: 'Codex', state: 'ready' },
        ],
      }),
    })
  })

  await page.route('**/api/models/chat-options', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        claude: {
          default_model: 'claude-sonnet-4-6',
          models: [{ id: 'claude-sonnet-4-6', label: 'Sonnet 4.6' }],
        },
        gemini: {
          default_model: 'gemini-3.1-pro',
          models: [{ id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro' }],
        },
        codex: {
          default_model: 'gpt-6.3-astra',
          models: [{ id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra' }],
        },
      }),
    })
  })

  await page.route('**/api/chat/history', async (route) => {
    if (route.request().method() === 'PUT') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true }) })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        active_tab_id: 'tab-e2e-1',
        tabs: [
          {
            id: 'tab-e2e-1',
            name: 'Discount audit',
            messages: [
              {
                id: 'u-1',
                role: 'user',
                content: 'Audit the checkout discount code changes and summarize.',
                timestamp: '2026-12-26T17:00:00.000Z',
              },
              {
                id: 'a-1',
                role: 'assistant',
                model: 'codex',
                model_id: 'gpt-6.3-astra',
                model_label: 'GPT-6.3-Astra',
                execution_providers: ['codex', 'claude'],
                content: longAssistantText,
                toolCalls: [
                  {
                    id: 'tc-1',
                    tool: 'read_file',
                    input: { path: 'api/pricing.py' },
                    result: 'ok',
                    actor: 'codex',
                  },
                  {
                    id: 'tc-2',
                    tool: 'delegate_to_model',
                    input: { target: 'claude', task: 'Verify frontend error banners' },
                    result: 'Verified banners',
                    actor: 'claude',
                    delegatedBy: 'codex',
                  },
                ],
                timestamp: '2026-12-26T17:01:00.000Z',
              },
            ],
          },
        ],
      }),
    })
  })

  await page.route('**/api/memory/count', async (route) => {
    const bulletCount = memoryContent.split('\n').filter((l) => l.trim().startsWith('- ')).length
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ bullet_count: bulletCount, file_exists: true }),
    })
  })

  await page.route('**/api/memory', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ content: memoryContent }),
      })
      return
    }
    await route.continue()
  })

  await page.route('**/api/memory/bullet', async (route) => {
    const body = route.request().postDataJSON() as { section?: string; text?: string }
    const text = (body.text || '').trim()
    memoryContent = `${memoryContent.trimEnd()}\n- ${text}\n`
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, section: body.section || 'Facts', text, redacted_secrets: false }),
    })
  })

  await page.route('**/api/memory/user/remove-bullet', async (route) => {
    const body = route.request().postDataJSON() as { bullet_text?: string; line_index?: number }
    const lines = memoryContent.split('\n')
    let removed = body.bullet_text || ''
    if (typeof body.line_index === 'number' && lines[body.line_index]?.trim().startsWith('- ')) {
      removed = lines[body.line_index].trim().slice(2)
      lines.splice(body.line_index, 1)
    } else {
      const idx = lines.findIndex((l) => l.trim() === `- ${body.bullet_text}`)
      if (idx !== -1) lines.splice(idx, 1)
    }
    memoryContent = lines.join('\n')
    const bulletCount = lines.filter((l) => l.trim().startsWith('- ')).length
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, bullet_count: bulletCount, removed, section: 'Facts' }),
    })
  })

  const decisionsState: {
    active: Array<Record<string, unknown>>
    superseded: Array<Record<string, unknown>>
    retired: Array<Record<string, unknown>>
  } = {
    active: [
      {
        id: 'e2e-dec-1',
        key: 'Promo expiration',
        normalized_key: 'promo-expiration',
        value: 'Always validate promo timestamps in UTC',
        status: 'active',
        pinned: true,
        revision: 1,
        source_provider: 'codex',
        timestamp: '2026-12-26T17:01:00.000Z',
      },
    ],
    superseded: [],
    retired: [],
  }

  await page.route('**/api/decisions/ledger', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        active: decisionsState.active,
        superseded: decisionsState.superseded,
        retired: decisionsState.retired,
        active_count: decisionsState.active.length,
        superseded_count: decisionsState.superseded.length,
        retired_count: decisionsState.retired.length,
        history_count: decisionsState.superseded.length + decisionsState.retired.length,
        mirror_path: '.ostk/DECISIONS.md',
      }),
    })
  })

  await page.route('**/api/decisions', async (route) => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON() as { key?: string; value?: string; reason?: string; source_provider?: string }
      const key = (body.key || '').trim()
      const value = (body.value || '').trim()
      const normalized = key.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
      const created = {
        id: `e2e-dec-${Date.now()}`,
        key,
        normalized_key: normalized,
        value,
        reason: body.reason,
        status: 'active',
        pinned: false,
        revision: 1,
        source_provider: body.source_provider || 'manual',
        timestamp: '2026-12-28T10:00:00.000Z',
      }
      decisionsState.active = [created, ...decisionsState.active]
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          result: `${key}: ${value}`,
          decision: created,
          superseded_previous: false,
          previous_value: null,
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ decisions: decisionsState.active, count: decisionsState.active.length }),
    })
  })

  return { longAssistantText }
}

test.describe('Mobile chat polish & layout verification', () => {
  test.use({ hasTouch: true })
  test('portrait 390x844: More tab, hidden Quick Launch, Copy full response, Memory drawer, and >=16px textarea', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.addInitScript(() => {
      ;(window as unknown as { __copiedText?: string }).__copiedText = ''
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: {
          writeText: async (text: string) => {
            ;(window as unknown as { __copiedText?: string }).__copiedText = text
          },
        },
      })
    })
    const { longAssistantText } = await seedAppRoutes(page)

    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await expect(page.getByTestId('mobile-bottom-nav')).toBeVisible({ timeout: 20_000 })

    // Verify 4th tab is More (not Home) and Quick Launch is hidden on mobile.
    await expect(page.getByTestId('mobile-nav-more')).toBeVisible()
    await expect(page.getByTestId('mobile-nav-home')).toHaveCount(0)
    const ql = page.getByTestId('widget-grid-item-quick_launch')
    if ((await ql.count()) > 0) {
      await expect(ql).toBeHidden()
    }

    // Open More tab and verify >= 44px tiles and zero overflow.
    await page.getByTestId('mobile-nav-more').click()
    await expect(page).toHaveURL(/\/more$/)
    await expect(page.getByRole('heading', { name: 'More' })).toBeVisible()
    const moreOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)
    expect(moreOverflow).toBe(true)
    const specsTileBox = await page.getByTestId('more-tile-specs').boundingBox()
    expect(specsTileBox && specsTileBox.height).toBeGreaterThanOrEqual(56)
    await maybeShot(page, 'mobile-more-390x844.png')

    // Open Chat and inspect model label, execution badge, Copy button, and textarea font size.
    await page.getByTestId('mobile-nav-chat').click()
    const copyBtn = page.getByTestId('copy-message-a-1')
    await expect(copyBtn).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('execution-provider-badge')).toContainText(/Codex/i)
    await expect(page.getByTestId('execution-provider-badge')).toContainText(/Claude/i)

    const copyBox = await copyBtn.boundingBox()
    expect(copyBox && copyBox.height).toBeGreaterThanOrEqual(44)
    expect(copyBox && copyBox.width).toBeGreaterThanOrEqual(44)

    // Verify bubble header badges and Copy button do not overlap.
    const execBox = await page.getByTestId('execution-provider-badge').boundingBox()
    expect(execBox && copyBox).toBeTruthy()
    if (execBox && copyBox) {
      const overlaps =
        execBox.x < copyBox.x + copyBox.width &&
        execBox.x + execBox.width > copyBox.x &&
        execBox.y < copyBox.y + copyBox.height &&
        execBox.y + execBox.height > copyBox.y
      expect(overlaps).toBe(false)
    }

    // Copy works even while collapsed behind Show more, copying full raw text.
    await expect(page.getByRole('button', { name: 'Show more' })).toBeVisible()
    await copyBtn.click()
    await expect(copyBtn).toContainText('Copied')
    const copied = await page.evaluate(() => (window as unknown as { __copiedText?: string }).__copiedText)
    expect(copied).toBe(longAssistantText)

    // Check textarea font size >= 16px on 390x844.
    const fontSizePortrait = await page.getByTestId('chat-input').evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
    expect(fontSizePortrait).toBeGreaterThanOrEqual(16)
    await maybeShot(page, 'mobile-chat-390x844.png')

    // Tap Decide button on the assistant message -> opens MemoryDrawer on Decisions tab, then switch to Memory tab.
    const decideBtn = page.getByTestId('save-decision-a-1')
    await expect(decideBtn).toBeVisible()
    const decideBox = await decideBtn.boundingBox()
    expect(decideBox && decideBox.height).toBeGreaterThanOrEqual(44)
    expect(decideBox && decideBox.width).toBeGreaterThanOrEqual(44)
    // Verify timestamp + Copy + Decide wrap cleanly inside the 390px viewport without clipping or overlap.
    const tsBox = await page.getByTestId('msg-timestamp-a-1').boundingBox()
    expect(tsBox && copyBox && decideBox).toBeTruthy()
    if (tsBox && copyBox && decideBox) {
      expect(tsBox.x).toBeGreaterThanOrEqual(0)
      expect(copyBox.x + copyBox.width).toBeLessThanOrEqual(391)
      expect(decideBox.x + decideBox.width).toBeLessThanOrEqual(391)
      const copyDecideOverlap =
        copyBox.x < decideBox.x + decideBox.width &&
        copyBox.x + copyBox.width > decideBox.x &&
        copyBox.y < decideBox.y + decideBox.height &&
        copyBox.y + copyBox.height > decideBox.y
      expect(copyDecideOverlap).toBe(false)
    }
    await decideBtn.click()

    const drawer = page.getByTestId('memory-drawer')
    await expect(drawer).toBeVisible()
    await expect(drawer).toContainText('Always validate promo timestamps in UTC')
    await expect(page.getByTestId('decision-value-input')).toBeVisible()
    await maybeShot(page, 'mobile-decisions-drawer-390x844.png')

    await page.getByTestId('memory-drawer-tab-memory').click()
    await expect(drawer).toContainText('Prefers plain language')
    await maybeShot(page, 'mobile-memory-drawer-390x844.png')

    const forgetBtn = page.getByTestId('memory-forget-btn-0')
    const forgetBox = await forgetBtn.boundingBox()
    expect(forgetBox && forgetBox.height).toBeGreaterThanOrEqual(44)
    await forgetBtn.click()
    await expect(drawer).toContainText('Undo')
    await drawer.getByRole('button', { name: 'Undo' }).click()
    await expect(drawer).toContainText('Prefers plain language')
  })

  test('landscape 844x390: textarea stays >=16px, zero horizontal overflow, and Decisions drawer fits cleanly', async ({ page }) => {
    await page.setViewportSize({ width: 844, height: 390 })
    await seedAppRoutes(page)
    await page.goto('/more', { waitUntil: 'domcontentloaded' })
    await expect(page.getByRole('heading', { name: 'More' })).toBeVisible({ timeout: 20_000 })
    const moreOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)
    expect(moreOverflow).toBe(true)

    await page.getByTestId('mobile-nav-chat').click()
    const input = page.getByTestId('chat-input')
    await expect(input).toBeVisible({ timeout: 15_000 })
    const fontSizeLandscape = await input.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
    expect(fontSizeLandscape).toBeGreaterThanOrEqual(16)
    const chatOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)
    expect(chatOverflow).toBe(true)

    // Verify timestamp + Copy + Decide wrap cleanly without clipping in landscape.
    const tsBox = await page.getByTestId('msg-timestamp-a-1').boundingBox()
    const copyBox = await page.getByTestId('copy-message-a-1').boundingBox()
    const decideBtn = page.getByTestId('save-decision-a-1')
    const decideBox = await decideBtn.boundingBox()
    expect(tsBox && copyBox && decideBox).toBeTruthy()
    if (tsBox && copyBox && decideBox) {
      expect(copyBox.x + copyBox.width).toBeLessThanOrEqual(845)
      expect(decideBox.x + decideBox.width).toBeLessThanOrEqual(845)
      const copyDecideOverlap =
        copyBox.x < decideBox.x + decideBox.width &&
        copyBox.x + copyBox.width > decideBox.x &&
        copyBox.y < decideBox.y + decideBox.height &&
        copyBox.y + copyBox.height > decideBox.y
      expect(copyDecideOverlap).toBe(false)
    }

    // Open MemoryDrawer Decisions tab at 844x390 and verify compact header <= 69px and scrollable body.
    await decideBtn.click()
    const drawer = page.getByTestId('memory-drawer')
    await expect(drawer).toBeVisible()
    await expect(drawer).toContainText('Always validate promo timestamps in UTC')
    const headerHeight = await drawer.locator(':scope > div').first().evaluate((el) => el.getBoundingClientRect().height)
    expect(headerHeight).toBeLessThanOrEqual(69.5)
    const drawerOverflow = await drawer.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)
    expect(drawerOverflow).toBe(true)
    const scrollBodyHeight = await drawer.locator('.overflow-y-auto').first().evaluate((el) => el.clientHeight)
    expect(scrollBodyHeight).toBeGreaterThan(100)
    await maybeShot(page, 'mobile-decisions-drawer-844x390.png')
  })
})
