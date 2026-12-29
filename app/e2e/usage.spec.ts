import { test, expect, type Page } from '@playwright/test'
import type { CostData, UsageProvidersResponse } from '../src/pages/usage/types'

// Layout and accessibility checks for the Usage page in a real browser. The
// usage numbers are fixed here so the checks do not depend on this computer's
// own history. Everything else comes from the running app.

const DAY = 86_400
const NOW = Date.parse('2026-12-25T18:00:00Z')
const NOW_EPOCH_SECONDS = Math.floor(NOW / 1000)
const installedClockPages = new WeakSet<Page>()

async function ensurePinnedClock(page: Page) {
  if (installedClockPages.has(page)) return
  installedClockPages.add(page)
  await page.clock.install({ time: NOW })
}

test.beforeEach(async ({ page }) => {
  await ensurePinnedClock(page)
})

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'phone', width: 390, height: 844 },
  { name: 'phone on its side', width: 844, height: 390 },
]
const TABS = ['overview', 'plans', 'history'] as const

const days = Array.from({ length: 7 }, (_, i) =>
  new Date(NOW - (6 - i) * DAY * 1000).toISOString().slice(0, 10)
)

const costs: CostData = {
  ledger_revision: 42,
  indexed_at: '2026-12-25T18:00:00Z',
  indexing_status: { state: 'ready', progress_pct: 100, providers_indexed: {} },
  period: 'week',
  scope: 'all',
  total_budget: 0,
  total_input_tokens: 205_600_000,
  total_input_tokens_with_cache: 5_886_500_000,
  total_output_tokens: 33_800_000,
  total_cache_read_tokens: 5_638_800_000,
  total_cache_creation_tokens: 42_100_000,
  context_reuse_pct: 95.8,
  event_count: 31_400,
  model_request_count: 31_303,
  agent_count: 1_183,
  by_provider: (['claude', 'codex', 'gemini'] as const).map((provider, i) => ({
    provider,
    label: ['Claude', 'Codex', 'Gemini'][i],
    requests: 6_605 * (i + 1),
    new_input_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    total_input_tokens: 0,
    output_tokens: 0,
    reasoning_tokens: 0,
    total_tokens: 1_844_331_196,
    billing_method: 'subscription' as const,
    estimated_api_charges_usd: 0,
    subscription_api_equivalent_usd: 0,
  })),
  by_model: [
    'antigravity-unreported',
    'claude-opus-5-6',
    'gpt-6.3-astra',
    'gemini-3-flash-preview-with-a-very-long-model-name',
  ].map((model, i) => ({
    model,
    count: 900 * (i + 1),
    requests: 900 * (i + 1),
    total_budget: 0,
    input_tokens: 0,
    output_tokens: 0,
    total_tokens: 1_900_000_000 / (i + 1),
    billing_kind: 'plan' as const,
    billing_method: 'subscription' as const,
  })),
  by_date: days.map((date, i) => ({
    date,
    count: 4_000,
    requests: 4_000,
    total_budget: 0,
    input_tokens: 0,
    output_tokens: 0,
    total_tokens: 100_000_000 * (i + 1),
  })),
  by_type: [],
  by_project: [
    {
      project_id: 'repo-1',
      label: 'demo-web-app',
      repo_path: '/Users/someone/a/rather/deeply/nested/folder/for/projects/demo-web-app',
      requests: 16_024,
      agent_runs: 53,
      total_tokens: 2_794_484_288,
      total_input_tokens: 0,
      output_tokens: 0,
      estimated_api_charges_usd: 1.25,
    },
    {
      project_id: 'unattributed',
      label: 'Unattributed',
      repo_path: null,
      requests: 2_854,
      agent_runs: 0,
      total_tokens: 447_657_568,
      total_input_tokens: 0,
      output_tokens: 0,
      estimated_api_charges_usd: 0,
    },
  ],
  by_journey: [],
  agents: Array.from({ length: 60 }, (_, i) => ({
    id: `row-${i}`,
    name: `demo-web-app session with a long descriptive name ${i}`,
    event: 'chat.completion',
    provider: 'claude' as const,
    runtime: 'claude_cli',
    origin: 'external' as const,
    model: 'claude-opus-5-6',
    budget: 0,
    input_tokens: 1_000,
    output_tokens: 500,
    total_tokens: 1_500 * (i + 1),
    timestamp: new Date(NOW - i * 60_000).toISOString(),
    message_count: 12,
    billing_kind: 'plan' as const,
    billing_method: 'subscription' as const,
    project_id: 'repo-1',
    project_label: 'demo-web-app',
  })),
  billing_breakdown: {
    subscription_tokens: 5_422_600_000,
    subscription_requests: 28_708,
    subscription_pct: 91.6,
    metered_api_tokens: 0,
    metered_api_requests: 0,
    metered_api_pct: 0,
    unknown_tokens: 498_900_000,
    unknown_requests: 2_595,
    unknown_pct: 8.4,
  },
  cost_estimates: {
    estimated_api_charges_usd: 0,
    priced_metered_requests: 0,
    unpriced_metered_requests: 0,
    subscription_api_equivalent_usd: 666.63,
    priced_subscription_requests: 5_664,
    unpriced_subscription_requests: 23_044,
    pricing_version: 'test',
    pricing_verified_date: '2026-12-25',
  },
  local_sources: { claude_history: true, codex_history: true, gemini_history: true },
}

const daily = days.map((date, i) => ({
  date,
  messages: 100 * i,
  input_tokens: 0,
  output_tokens: 0,
  total_tokens: 1_000_000 * i,
}))
const provider = {
  connection_state: 'ready' as const,
  billing_kind: 'plan' as const,
  billing_method: 'subscription' as const,
  messages_today: 4_682,
  tokens_today: 810_500_000,
  total_messages: 29_649,
  recent_daily: daily,
  quota_available: false,
  quota_note: '',
}
const plans: UsageProvidersResponse = {
  ledger_revision: 42,
  allow_paid_fallback: false,
  claude: {
    ...provider,
    auth_source: 'subscription',
    plan_tier: 'max',
    quota_available: true,
    manage_url: 'https://claude.ai/settings/usage',
    session_tokens: { cache_read: 4_087_182, cache_create: 179_215, output: 33_440, billed: 4_266_489 },
    quota_windows: (['five_hour', 'seven_day'] as const).map((window_key, i) => ({
      window_key,
      label: ['5-hour window', '7-day window'][i],
      status: 'ok' as const,
      used_percent: [70, 11][i],
      resets_at_epoch: NOW_EPOCH_SECONDS + [3 * 3600, 4 * DAY][i],
      resets_at_iso: null,
      observed_at_epoch: NOW_EPOCH_SECONDS - 300,
      observed_at_iso: null,
      is_expired: false,
    })),
    model_limits: [
      {
        model_id: 'claude-sonnet-5-5',
        display_name: 'Sonnet 5.5',
        provider: 'claude',
        last_used_epoch: NOW_EPOCH_SECONDS - 600,
        five_hour: {
          requests: 14,
          tokens: 185_000,
          status: 'ok',
          used_percent: 70,
          resets_at_epoch: NOW_EPOCH_SECONDS + 3 * 3600,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 300,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
        seven_day: {
          requests: 82,
          tokens: 1_240_000,
          status: 'ok',
          used_percent: 11,
          resets_at_epoch: NOW_EPOCH_SECONDS + 4 * DAY,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 300,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
      },
      {
        model_id: 'claude-opus-5-5',
        display_name: 'Opus 5.5',
        provider: 'claude',
        last_used_epoch: null,
        five_hour: {
          requests: 0,
          tokens: 0,
          status: 'ok',
          used_percent: 70,
          resets_at_epoch: NOW_EPOCH_SECONDS + 3 * 3600,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 300,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
        seven_day: {
          requests: 0,
          tokens: 0,
          status: 'ok',
          used_percent: 11,
          resets_at_epoch: NOW_EPOCH_SECONDS + 4 * DAY,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 300,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
      },
    ],
  },
  gemini: {
    ...provider,
    auth_source: 'gemini_cli',
    plan_tier: 'google_plan',
    model_limits: [
      {
        model_id: 'gemini-3.1-pro',
        display_name: 'Gemini 3.1 Pro',
        provider: 'gemini',
        last_used_epoch: NOW_EPOCH_SECONDS - 1800,
        five_hour: {
          requests: 3,
          tokens: 42_000,
          status: 'unavailable',
          used_percent: null,
          resets_at_epoch: null,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
          scope: 'activity_only',
        },
        seven_day: {
          requests: 19,
          tokens: 280_000,
          status: 'unavailable',
          used_percent: null,
          resets_at_epoch: null,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
          scope: 'activity_only',
        },
      },
    ],
  },
  codex: {
    ...provider,
    auth_source: 'codex_cli',
    plan_tier: 'plus',
    account_label: 'someone.with.a.long.address@example.com',
    quota_windows: (['five_hour', 'seven_day'] as const).map((window_key, i) => ({
      window_key,
      label: ['5-hour window', '7-day window'][i],
      status: 'ok' as const,
      used_percent: [14, 99][i],
      resets_at_epoch: NOW_EPOCH_SECONDS + 2 * DAY,
      resets_at_iso: null,
      observed_at_epoch: NOW_EPOCH_SECONDS - 3600,
      observed_at_iso: null,
      is_expired: false,
    })),
    model_limits: [
      {
        model_id: 'gpt-6.3-astra',
        display_name: 'GPT-6.3 Astra',
        provider: 'codex',
        last_used_epoch: NOW_EPOCH_SECONDS - 900,
        five_hour: {
          requests: 7,
          tokens: 94_000,
          status: 'ok',
          used_percent: 14,
          resets_at_epoch: NOW_EPOCH_SECONDS + 2 * DAY,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 3600,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
        seven_day: {
          requests: 41,
          tokens: 612_000,
          status: 'ok',
          used_percent: 99,
          resets_at_epoch: NOW_EPOCH_SECONDS + 2 * DAY,
          resets_at_iso: null,
          observed_at_epoch: NOW_EPOCH_SECONDS - 3600,
          observed_at_iso: null,
          is_expired: false,
          scope: 'provider_shared',
        },
      },
    ],
  },
}

async function openUsage(page: Page, tab: (typeof TABS)[number], dark = false, fontSize = 'medium') {
  await ensurePinnedClock(page)
  await page.route('**/api/costs?*', (route) => route.fulfill({ json: costs }))
  await page.route('**/api/costs/savings*', (route) =>
    route.fulfill({ json: { available: true, compression_pct: 12.5 } })
  )
  await page.route('**/api/costs/kernel-cache*', (route) => route.fulfill({ json: {} }))
  await page.route('**/api/costs/explain/**', (route) =>
    route.fulfill({
      json: {
        metric: 'input_tokens',
        formula: 'new input plus cache writes plus cache reads '.repeat(6),
        numerator: { value: 5_886_500_000, label: 'Total input tokens', source: 'local usage' },
        denominator: { value: { new: 1, reused: 2 }, label: 'Parts', source: 'local usage' },
        result: 1,
        result_label: '5.9B tokens',
        window: 'Last 7 days',
        note: 'Most input is reused context. '.repeat(8),
      },
    })
  )
  await page.route('**/api/usage*', (route) => route.fulfill({ json: plans }))
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fulfill({ json: {} })
    const response = await route.fetch()
    return route.fulfill({
      response,
      json: { ...(await response.json()), onboarded: true, dark_mode: dark, font_size: fontSize },
    })
  })
  await page.goto(`/costs?tab=${tab}`)
  const ready = { overview: 'summary-card', plans: 'provider-card-codex', history: 'usage-by-project' }
  await expect(page.getByTestId(ready[tab])).toBeVisible({ timeout: 20_000 })
}

const panel = (page: Page) => page.getByRole('tabpanel')

for (const viewport of VIEWPORTS) {
  test.describe(`${viewport.name} (${viewport.width}x${viewport.height})`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } })

    for (const tab of TABS) {
      test(`${tab}: nothing is cut off, overlapping, or too small`, async ({ page }) => {
        await openUsage(page, tab)

        const pageOverflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth
        )
        expect(pageOverflow, 'page scrolls sideways').toBeLessThanOrEqual(0)

        const problems = await panel(page).evaluate((root) => {
          const found: string[] = []
          const width = document.documentElement.clientWidth
          const name = (el: Element) =>
            (el.getAttribute('data-testid') || el.getAttribute('aria-label') || el.textContent || el.tagName)
              .trim()
              .slice(0, 60)
          const shown = (el: Element) => {
            const r = el.getBoundingClientRect()
            return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== 'hidden'
          }

          for (const el of root.querySelectorAll('*')) {
            if (!shown(el)) continue
            const ownText = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent?.trim())
            const icon = el.classList.contains('material-symbols-outlined')
            if (ownText && !icon && parseFloat(getComputedStyle(el).fontSize) < 11) {
              found.push(`small text: ${name(el)}`)
            }
            const r = el.getBoundingClientRect()
            const scrolls = el.closest('.overflow-x-auto')
            if (!scrolls && (r.left < -1 || r.right > width + 1)) found.push(`off screen: ${name(el)}`)
          }

          // Text wider than the card it sits in.
          for (const el of root.querySelectorAll('section, div.rounded-lg, div.rounded-xl')) {
            if (shown(el) && el.scrollWidth > el.clientWidth + 1) found.push(`cut off: ${name(el)}`)
          }

          // Buttons, menus and inputs: big enough to tap, none on top of another.
          const controls = [...root.querySelectorAll('button, select, input:not([type=checkbox])')].filter(shown)
          for (const el of controls) {
            const r = el.getBoundingClientRect()
            if (Math.round(r.height) < 44) found.push(`small tap target ${Math.round(r.height)}px: ${name(el)}`)
            for (const other of controls) {
              if (other === el) break
              const o = other.getBoundingClientRect()
              const across = Math.min(r.right, o.right) - Math.max(r.left, o.left)
              const down = Math.min(r.bottom, o.bottom) - Math.max(r.top, o.top)
              if (across > 1 && down > 1) found.push(`overlapping: ${name(other)} and ${name(el)}`)
            }
          }
          return found
        })
        expect(problems).toEqual([])
      })
    }

    test('an explanation opens inside the screen and closes with Escape', async ({ page }) => {
      await openUsage(page, 'overview')
      const trigger = page.getByTestId('explain-trigger-input_tokens')
      await trigger.click()
      const popover = page.getByTestId('explain-popover-input_tokens')
      await expect(popover).toContainText('5.9B tokens')
      const box = (await popover.boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.y).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width)
      expect(box.y + box.height).toBeLessThanOrEqual(viewport.height)
      await page.keyboard.press('Escape')
      await expect(popover).toBeHidden()
      await expect(trigger).toBeFocused()
    })

    test('history shows cards on narrow screens and a table on wide ones', async ({ page }) => {
      await openUsage(page, 'history')
      const narrow = viewport.width < 640
      await expect(page.getByTestId('history-mobile-cards')).toBeVisible({ visible: narrow })
      await expect(page.getByTestId('history-desktop-table')).toBeVisible({ visible: !narrow })
      // The list scrolls with the page rather than inside its own small box.
      const trapped = await panel(page).evaluate((root) =>
        [...root.querySelectorAll('*')].some(
          (el) => /auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1
        )
      )
      expect(trapped).toBe(false)
    })
  })
}

test('phone inputs use 16px text so Safari does not zoom in', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await openUsage(page, 'history')
  for (const id of ['filter-provider', 'filter-type', 'filter-project', 'filter-search']) {
    await expect(page.getByTestId(id)).toHaveCSS('font-size', '16px')
  }
})

for (const fontSize of ['small', 'large'] as const) {
  test(`no text drops below 11px or runs off a phone at the ${fontSize} text setting`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.addInitScript((size) => localStorage.setItem('myos-font-size', size), fontSize)
    for (const tab of TABS) {
      await openUsage(page, tab, false, fontSize)
      await expect(page.locator('html')).toHaveAttribute('data-font-size', fontSize)
      const problems = await panel(page).evaluate((root) => {
        const found: string[] = []
        const width = document.documentElement.clientWidth
        for (const el of root.querySelectorAll('*')) {
          const r = el.getBoundingClientRect()
          const text = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent?.trim())
          if (!text || r.width <= 1 || el.classList.contains('material-symbols-outlined')) continue
          const label = el.textContent!.trim().slice(0, 60)
          if (parseFloat(getComputedStyle(el).fontSize) < 11) found.push(`small text: ${label}`)
          if (!el.closest('.overflow-x-auto') && r.right > width + 1) found.push(`off screen: ${label}`)
        }
        return found
      })
      expect(problems, tab).toEqual([])
      await page.unrouteAll({ behavior: 'ignoreErrors' })
    }
  })
}

test('arrow keys move between tabs on desktop and 390x844 phone and the address follows', async ({ page }) => {
  for (const vp of [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(vp)
    await openUsage(page, 'overview')
    await page.getByTestId('tab-overview').focus()
    await page.keyboard.press('ArrowRight')
    await expect(page.getByTestId('tab-plans')).toBeFocused()
    await expect(page.getByTestId('provider-card-claude')).toBeVisible()
    await expect(page).toHaveURL(/tab=plans/)
    await page.keyboard.press('ArrowRight')
    await expect(page.getByTestId('tab-history')).toBeFocused()
    await expect(page.getByTestId('usage-by-project')).toBeVisible()
    await expect(page).toHaveURL(/tab=history/)
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('history filtered token total updates to match the filtered rows', async ({ page }) => {
  await openUsage(page, 'history')
  // Unfiltered sum of 60 rows: 1500 * (1 + 2 + ... + 60) = 1500 * 1830 = 2,745,000 -> 2.7M tokens
  await expect(page.getByTestId('history-filtered-tokens')).toHaveText('(2.7M tokens)')
  await page.getByTestId('filter-search').fill('long descriptive name 0')
  // Matches only row-0 (1,500 tokens -> 1.5K tokens)
  await expect(page.getByTestId('history-filtered-tokens')).toHaveText('(1.5K tokens)')
})

test('opening a missing transcript ends loading cleanly instead of spinning', async ({ page }) => {
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fulfill({ json: {} })
    const response = await route.fetch()
    return route.fulfill({
      response,
      json: { ...(await response.json()), onboarded: true },
    })
  })
  await page.goto('/transcripts?session=missing-session-e2e')
  await expect(page.getByTestId('transcript-unavailable-state')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('Conversation unavailable')).toBeVisible()
  await expect(page.getByText('Loading...')).toBeHidden()
})

test('old addresses still land in the right place', async ({ page }) => {
  await openUsage(page, 'overview')
  await page.goto('/usage')
  await expect(page).toHaveURL(/\/costs$/)
  await page.goto('/costs?tab=subscription')
  await expect(page.getByTestId('provider-card-claude')).toBeVisible()
  await page.goto('/adoption')
  await expect(page).toHaveURL(/\/agents\?tab=templates/)
})

for (const dark of [false, true]) {
  test(`text contrast is readable in ${dark ? 'dark' : 'light'} mode`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.addInitScript((on) => localStorage.setItem('myos-dark-mode', String(on)), dark)
    await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: dark ? 'dark' : 'light' })
    const screenshotDir = process.env.USAGE_SCREENSHOT_DIR
    const failures: Record<string, string[]> = {}
    for (const tab of TABS) {
      await openUsage(page, tab, dark)
      await expect(page.locator('html')).toHaveAttribute('data-theme', dark ? 'dark' : 'light')
      if (screenshotDir) {
        await page.screenshot({
          path: `${screenshotDir}/${tab}-${dark ? 'dark' : 'light'}.png`,
          fullPage: true,
        })
      }
      failures[tab] = await panel(page).evaluate((root) => {
        const canvas = document.createElement('canvas')
        canvas.width = canvas.height = 1
        const ctx = canvas.getContext('2d', { willReadFrequently: true })!
        // Paint each background from the page up, then the text, as the browser would.
        const paint = (colors: string[]) => {
          ctx.clearRect(0, 0, 1, 1)
          for (const c of colors) {
            ctx.fillStyle = c
            ctx.fillRect(0, 0, 1, 1)
          }
          return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3)
        }
        const light = (rgb: number[]) => {
          const [r, g, b] = rgb.map((v) => {
            const s = v / 255
            return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
          })
          return 0.2126 * r + 0.7152 * g + 0.0722 * b
        }
        const found: string[] = []
        for (const el of root.querySelectorAll('*')) {
          const text = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent?.trim()).join('')
          const box = el.getBoundingClientRect()
          if (!text || box.width < 2 || el.classList.contains('material-symbols-outlined')) continue
          const layers: string[] = []
          for (let n: Element | null = el; n; n = n.parentElement) layers.unshift(getComputedStyle(n).backgroundColor)
          layers.unshift('white')
          const style = getComputedStyle(el)
          const a = light(paint(layers))
          const b = light(paint([...layers, style.color]))
          const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
          const size = parseFloat(style.fontSize)
          const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700)
          if (ratio < (large ? 3 : 4.5)) found.push(`${ratio.toFixed(2)} "${text.slice(0, 40)}" ${el.className}`)
        }
        return [...new Set(found)]
      })
      await page.unrouteAll({ behavior: 'ignoreErrors' })
    }
    expect(failures).toEqual({ overview: [], plans: [], history: [] })
  })
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('chat model picker stays inside viewport on a sideways phone (844x390)', async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 })
  await ensurePinnedClock(page)
  await page.route('**/api/settings', async (route) => {
    if (route.request().method() !== 'GET') return route.fulfill({ json: {} })
    const response = await route.fetch()
    return route.fulfill({
      response,
      json: { ...(await response.json()), onboarded: true, dark_mode: false },
    })
  })
  await page.route('**/api/usage/model-limits*', (route) =>
    route.fulfill({
      json: {
        ledger_revision: plans.ledger_revision,
        claude: { quota_windows: plans.claude.quota_windows ?? [], model_limits: plans.claude.model_limits ?? [] },
        gemini: { quota_windows: plans.gemini.quota_windows ?? [], model_limits: plans.gemini.model_limits ?? [] },
        codex: { quota_windows: plans.codex?.quota_windows ?? [], model_limits: plans.codex?.model_limits ?? [] },
      },
    })
  )

  await page.goto('/')
  const trigger = page.getByTestId('chat-model-picker-trigger')
  const openChatIfNeeded = page.locator('button[title^="Open Chat"]').first()
  await expect(openChatIfNeeded).toBeVisible({ timeout: 20_000 })
  if (!(await trigger.isVisible())) {
    await openChatIfNeeded.click()
  }

  await expect(trigger).toBeVisible({ timeout: 20_000 })
  await trigger.click()

  const popover = page.getByTestId('chat-model-picker-popover')
  await expect(popover).toBeVisible({ timeout: 10_000 })
  await expect(popover).toContainText('5h 70%')

  const box = await popover.boundingBox()
  expect(box, 'popover has layout box').not.toBeNull()
  expect(box!.y, 'popover top is not clipped above viewport').toBeGreaterThanOrEqual(0)
  expect(box!.y + box!.height, 'popover bottom stays inside 390px viewport').toBeLessThanOrEqual(390)
  expect(box!.x, 'popover left is not clipped').toBeGreaterThanOrEqual(0)
  expect(box!.x + box!.width, 'popover right stays inside 844px viewport').toBeLessThanOrEqual(844)

  const optionHeights = await popover.locator('button[role="radio"]').evaluateAll((els) =>
    els.map((el) => Math.round(el.getBoundingClientRect().height))
  )
  expect(optionHeights.length).toBeGreaterThan(0)
  for (const h of optionHeights) {
    expect(h, 'model option button meets 44px tap target').toBeGreaterThanOrEqual(44)
  }
})
