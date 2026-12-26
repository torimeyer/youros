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

const CORE_ROUTES = [
  { path: '/tasks', heading: 'Tasks' },
  { path: '/agents', heading: 'Agents' },
  { path: '/specs', heading: 'Specs' },
  { path: '/projects', heading: 'Projects' },
  { path: '/activity', heading: 'Activity' },
  { path: '/settings', heading: 'Settings' },
] as const

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'compact landscape', width: 844, height: 390 },
  { name: 'compact portrait', width: 390, height: 844 },
] as const

test.use({ actionTimeout: 20_000 })

test.beforeEach(async ({ request }) => {
  const res = await request.patch(`${API_BASE}/api/settings`, {
    data: { onboarded: true, tour_complete: true },
  })
  expect(res.ok()).toBeTruthy()
})

test('core routes render cleanly with visible landmarks and zero uncaught page errors', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => {
    pageErrors.push(`${page.url()}: ${err.message}`)
  })

  for (const route of CORE_ROUTES) {
    await page.goto(route.path)
    const main = page.getByTestId('main-content')
    await expect(main).toBeVisible({ timeout: 20_000 })
    await expect(
      main.getByRole('heading', { level: 1, name: route.heading }),
    ).toBeVisible({ timeout: 20_000 })
    await expect(page.getByTestId('route-not-found')).toHaveCount(0)
  }

  expect(pageErrors).toEqual([])
})

test('quick-add task on /tasks creates a task in the isolated sandbox and shows it in the list', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => {
    pageErrors.push(err.message)
  })

  await page.goto('/tasks')
  const main = page.getByTestId('main-content')
  await expect(main).toBeVisible({ timeout: 20_000 })

  const input = page.getByTestId('quick-add-task-input')
  const submit = page.getByTestId('quick-add-task-submit')
  await expect(input).toBeVisible({ timeout: 20_000 })
  await expect(submit).toBeVisible()

  const alphaTag = Array.from(String(Date.now()), (d) =>
    String.fromCharCode(97 + Number(d)),
  ).join('')
  const taskTitle = `Verify sandbox quick add ${alphaTag}`
  await input.fill(taskTitle)
  await submit.click()

  await expect(input).toHaveValue('', { timeout: 20_000 })
  await expect(main.getByText(taskTitle).first()).toBeVisible({ timeout: 20_000 })
  expect(pageErrors).toEqual([])
})

for (const dark of [false, true]) {
  test(`headings on /specs and /settings have distinct readable contrast in ${
    dark ? 'dark' : 'light'
  } mode`, async ({ page, request }) => {
    const patchRes = await request.patch(`${API_BASE}/api/settings`, {
      data: { onboarded: true, tour_complete: true, dark_mode: dark },
    })
    expect(patchRes.ok()).toBeTruthy()

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.emulateMedia({
      reducedMotion: 'reduce',
      colorScheme: dark ? 'dark' : 'light',
    })
    await page.addInitScript((isDark) => {
      localStorage.setItem('myos-dark-mode', String(isDark))
    }, dark)

    const contrastRoutes = [
      { path: '/specs', heading: 'Specs' },
      { path: '/settings', heading: 'Settings' },
    ] as const

    for (const route of contrastRoutes) {
      await page.goto(route.path)
      await expect(page.locator('html')).toHaveAttribute(
        'data-theme',
        dark ? 'dark' : 'light',
      )
      const main = page.getByTestId('main-content')
      await expect(
        main.getByRole('heading', { level: 1, name: route.heading }),
      ).toBeVisible({ timeout: 20_000 })

      const report = await main.evaluate((root, isDark) => {
        const canvas = document.createElement('canvas')
        canvas.width = 1
        canvas.height = 1
        const ctx = canvas.getContext('2d', { willReadFrequently: true })!

        const paint = (colors: string[]): [number, number, number] => {
          ctx.clearRect(0, 0, 1, 1)
          for (const c of colors) {
            ctx.fillStyle = c
            ctx.fillRect(0, 0, 1, 1)
          }
          const d = ctx.getImageData(0, 0, 1, 1).data
          return [d[0], d[1], d[2]]
        }

        const luminance = (rgb: [number, number, number]): number => {
          const [r, g, b] = rgb.map((v) => {
            const s = v / 255
            return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
          })
          return 0.2126 * r + 0.7152 * g + 0.0722 * b
        }

        const issues: string[] = []
        let checked = 0

        for (const heading of root.querySelectorAll('h1, h2, h3')) {
          const rect = heading.getBoundingClientRect()
          const style = getComputedStyle(heading)
          const label = (heading.textContent || '').trim()
          if (
            !label ||
            rect.width < 2 ||
            rect.height < 2 ||
            style.visibility === 'hidden' ||
            style.display === 'none'
          ) {
            continue
          }

          checked += 1
          if (style.color === style.backgroundColor) {
            issues.push(
              `identical computed color and backgroundColor (${style.color}) on "${label}"`,
            )
          }

          const layers: string[] = [isDark ? '#020617' : '#ffffff']
          const ancestors: Element[] = []
          for (let node: Element | null = heading; node; node = node.parentElement) {
            ancestors.unshift(node)
          }
          for (const ancestor of ancestors) {
            layers.push(getComputedStyle(ancestor).backgroundColor)
          }

          const bgRgb = paint(layers)
          const fgRgb = paint([...layers, style.color])

          if (
            fgRgb[0] === bgRgb[0] &&
            fgRgb[1] === bgRgb[1] &&
            fgRgb[2] === bgRgb[2]
          ) {
            issues.push(
              `foreground matches painted background rgb(${fgRgb.join(',')}) on "${label}"`,
            )
            continue
          }

          const l1 = luminance(bgRgb)
          const l2 = luminance(fgRgb)
          const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
          if (ratio < 3.0) {
            issues.push(
              `low heading contrast ${ratio.toFixed(2)} on "${label}" (fg rgb(${fgRgb.join(',')}) vs bg rgb(${bgRgb.join(',')}))`,
            )
          }
        }

        return { checked, issues }
      }, dark)

      expect(report.checked, `expected visible headings on ${route.path}`).toBeGreaterThan(0)
      expect(report.issues, `heading contrast failures on ${route.path}`).toEqual([])
    }
  })
}

for (const vp of VIEWPORTS) {
  test(`layout non-overlap and zero horizontal overflow at ${vp.name} (${vp.width}x${vp.height})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: vp.width, height: vp.height })
    await page.emulateMedia({ reducedMotion: 'reduce' })

    for (const route of CORE_ROUTES) {
      await page.goto(route.path)
      const main = page.getByTestId('main-content')
      await expect(main).toBeVisible({ timeout: 20_000 })
      await expect(
        main.getByRole('heading', { level: 1, name: route.heading }),
      ).toBeVisible({ timeout: 20_000 })

      const layoutMetrics = await page.evaluate(() => {
        const scrollWidth = document.documentElement.scrollWidth
        const innerWidth = window.innerWidth
        const issues: string[] = []

        if (scrollWidth > innerWidth + 1) {
          issues.push(
            `horizontal overflow: scrollWidth=${scrollWidth} > innerWidth=${innerWidth} + 1`,
          )
        }

        const header = document.querySelector('main header')
        const pageHeader = document.querySelector('[data-testid="page-header"]')
        const spacer = document.querySelector('[data-testid="topbar-spacer"]')
        const mainEl = document.querySelector('[data-testid="main-content"]')

        if (!header || !pageHeader || !mainEl) {
          issues.push(
            `missing landmark: header=${Boolean(header)} pageHeader=${Boolean(pageHeader)} main=${Boolean(mainEl)}`,
          )
          return { scrollWidth, innerWidth, issues }
        }

        const headerRect = header.getBoundingClientRect()
        const pageHeaderRect = pageHeader.getBoundingClientRect()
        const mainRect = mainEl.getBoundingClientRect()

        if (headerRect.width < 1 || headerRect.height < 1) {
          issues.push(
            `top bar has collapsed dimensions: ${headerRect.width}x${headerRect.height}`,
          )
        }

        if (headerRect.left < -1 || headerRect.right > innerWidth + 1) {
          issues.push(
            `top bar extends outside viewport: left=${headerRect.left}, right=${headerRect.right}, innerWidth=${innerWidth}`,
          )
        }

        // Page content container sits below the fixed top bar without overlapping it.
        const contentContainer = pageHeader.parentElement
        if (contentContainer && spacer && contentContainer !== mainEl) {
          const contentRect = contentContainer.getBoundingClientRect()
          if (contentRect.top < headerRect.bottom - 1) {
            issues.push(
              `top bar overlaps main content container: header.bottom=${headerRect.bottom}, content.top=${contentRect.top}`,
            )
          }
        }

        if (pageHeaderRect.top < headerRect.bottom - 1) {
          issues.push(
            `top bar overlaps page header: header.bottom=${headerRect.bottom}, pageHeader.top=${pageHeaderRect.top}`,
          )
        }

        if (innerWidth >= 1024) {
          const sidebar = document.querySelector('aside[data-tour="sidebar"]')
          if (sidebar) {
            const sidebarRect = sidebar.getBoundingClientRect()
            if (sidebarRect.right > 0 && sidebarRect.left >= -1) {
              if (headerRect.left < sidebarRect.right - 1) {
                issues.push(
                  `desktop sidebar overlaps top bar: sidebar.right=${sidebarRect.right}, header.left=${headerRect.left}`,
                )
              }
              if (mainRect.left < sidebarRect.right - 1) {
                issues.push(
                  `desktop sidebar overlaps main content: sidebar.right=${sidebarRect.right}, main.left=${mainRect.left}`,
                )
              }
            }
          }
        } else {
          const menuBtn = document.querySelector('button[aria-label="Open menu"]')
          if (menuBtn) {
            const menuRect = menuBtn.getBoundingClientRect()
            for (const control of header.querySelectorAll('button')) {
              const r = control.getBoundingClientRect()
              if (r.width < 1 || r.height < 1) continue
              const overlapX =
                Math.min(menuRect.right, r.right) - Math.max(menuRect.left, r.left)
              const overlapY =
                Math.min(menuRect.bottom, r.bottom) - Math.max(menuRect.top, r.top)
              if (overlapX > 1 && overlapY > 1) {
                const label =
                  control.getAttribute('aria-label') ||
                  control.getAttribute('data-testid') ||
                  control.textContent?.trim() ||
                  'button'
                issues.push(`mobile menu button overlaps top bar control "${label}"`)
              }
            }
          }
        }

        return { scrollWidth, innerWidth, issues }
      })

      expect(layoutMetrics.scrollWidth).toBeLessThanOrEqual(layoutMetrics.innerWidth + 1)
      expect(
        layoutMetrics.issues,
        `layout issues on ${route.path} at ${vp.width}x${vp.height}`,
      ).toEqual([])
    }
  })
}
