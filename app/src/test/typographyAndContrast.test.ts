import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

const appDir = resolve(process.cwd())
const indexCssPath = resolve(appDir, 'src', 'index.css')
const chatGptCardPath = resolve(appDir, 'src', 'components', 'ChatGptPlanCard.tsx')
const topBarPath = resolve(appDir, 'src', 'components', 'TopBar.tsx')
const sidebarPath = resolve(appDir, 'src', 'components', 'Sidebar.tsx')
const repoSwitcherPath = resolve(appDir, 'src', 'components', 'RepoSwitcher.tsx')
const chatPanelPath = resolve(appDir, 'src', 'components', 'ChatPanel.tsx')

function relativeLuminance(hex: string): number {
  const clean = hex.replace('#', '')
  const r = parseInt(clean.slice(0, 2), 16) / 255
  const g = parseInt(clean.slice(2, 4), 16) / 255
  const b = parseInt(clean.slice(4, 6), 16) / 255
  const linear = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
}

function contrastRatio(hexA: string, hexB: string): number {
  const la = relativeLuminance(hexA)
  const lb = relativeLuminance(hexB)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

function extractCssVarHex(block: string, varName: string): string {
  const match = block.match(new RegExp(`${varName}\\s*:\\s*(#[0-9a-fA-F]{6})\\b`))
  expect(match, `Expected ${varName} hex value in dark theme block`).not.toBeNull()
  return match![1]
}

const DARK_BG_EXCLUSIONS = [
  ':not([class*="bg-black"])',
  ':not([class*="bg-slate-950"])',
  ':not([class*="bg-neutral-9"])',
  ':not([class*="bg-zinc-9"])',
  ':not([class*="bg-gray-9"])',
]

describe('Typography root scale and light-mode dark-button contrast', () => {
  it('sets desktop html font-size to 15px (14/15/17px) and lifts mobile (<1024px) scale to 16.5px (15.5/16.5/18.5px) in index.css', () => {
    const css = readFileSync(indexCssPath, 'utf8')
    expect(css).toMatch(/html\s*\{\s*font-size:\s*15px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="small"\]\s*\{\s*font-size:\s*14px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="medium"\]\s*\{\s*font-size:\s*15px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="large"\]\s*\{\s*font-size:\s*17px;\s*\}/)

    const mobileBlock = css.match(/@media\s*\(max-width:\s*1023px\)\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
    expect(mobileBlock).not.toBe('')
    expect(mobileBlock).toMatch(/--text-xs:\s*max\(0\.75rem,\s*12px\);/)
    expect(mobileBlock).toMatch(/html\s*\{\s*font-size:\s*16\.5px;\s*\}/)
    expect(mobileBlock).toMatch(/html\[data-font-size="small"\]\s*\{\s*font-size:\s*15\.5px;\s*\}/)
    expect(mobileBlock).toMatch(/html\[data-font-size="medium"\]\s*\{\s*font-size:\s*16\.5px;\s*\}/)
    expect(mobileBlock).toMatch(/html\[data-font-size="large"\]\s*\{\s*font-size:\s*18\.5px;\s*\}/)
  })

  it('keeps the smallest text step at 11px or larger on desktop and 12px or larger on mobile at every font size setting', () => {
    const css = readFileSync(indexCssPath, 'utf8')
    const step = css.match(/--text-xs:\s*max\(([\d.]+)rem,\s*([\d.]+)px\);/)
    expect(step, 'Missing --text-xs with a pixel minimum').not.toBeNull()
    const roots = [...css.matchAll(/^html\[data-font-size="\w+"\]\s*\{\s*font-size:\s*([\d.]+)px;/gm)].map((m) => Number(m[1]))
    expect(roots).toHaveLength(3)
    for (const root of roots) {
      expect(Math.max(Number(step![1]) * root, Number(step![2]))).toBeGreaterThanOrEqual(11)
    }
    const mobileBlock = css.match(/@media\s*\(max-width:\s*1023px\)\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
    const mobileRoots = [...mobileBlock.matchAll(/html\[data-font-size="\w+"\]\s*\{\s*font-size:\s*([\d.]+)px;/g)].map((m) => Number(m[1]))
    expect(mobileRoots).toEqual([15.5, 16.5, 18.5])
    for (const root of mobileRoots) {
      expect(Math.max(0.75 * root, 12)).toBeGreaterThanOrEqual(12)
    }
  })

  it('excludes bg-black and dark neutral surfaces from light-mode .text-white and .hover:text-white overrides', () => {
    const css = readFileSync(indexCssPath, 'utf8')

    const textWhiteRule = css
      .split(/\r?\n/)
      .find((line) => line.startsWith('[data-theme="light"] .text-white:not('))
    const hoverTextWhiteRule = css
      .split(/\r?\n/)
      .find((line) => line.startsWith('[data-theme="light"] .hover\\:text-white:hover:not('))

    expect(textWhiteRule, 'Missing light-mode .text-white override rule').toBeDefined()
    expect(hoverTextWhiteRule, 'Missing light-mode .hover:text-white override rule').toBeDefined()

    for (const exclusion of DARK_BG_EXCLUSIONS) {
      expect(textWhiteRule).toContain(exclusion)
      expect(hoverTextWhiteRule).toContain(exclusion)
    }
  })

  it('protects the Continue with ChatGPT bg-black text-white button from light-mode text darkening', () => {
    const css = readFileSync(indexCssPath, 'utf8')
    const cardSrc = readFileSync(chatGptCardPath, 'utf8')

    const buttonMatch = cardSrc.match(/<button[\s\S]*?Continue with ChatGPT[\s\S]*?<\/button>/)
    expect(buttonMatch, 'Could not find Continue with ChatGPT button in ChatGptPlanCard.tsx').not.toBeNull()
    expect(buttonMatch![0]).toContain('bg-black')
    expect(buttonMatch![0]).toContain('text-white')

    const textWhiteRule = css
      .split(/\r?\n/)
      .find((line) => line.startsWith('[data-theme="light"] .text-white:not('))
    expect(textWhiteRule).toContain(':not([class*="bg-black"])')
  })

  it('uses readable text sizes for TopBar search shortcut and search trigger', () => {
    const topBarSrc = readFileSync(topBarPath, 'utf8')
    const kbdMatch = topBarSrc.match(/<kbd[^>]*>/)
    expect(kbdMatch).not.toBeNull()
    expect(kbdMatch![0]).toContain('text-xs')
    expect(kbdMatch![0]).not.toContain('text-[10px]')
    expect(topBarSrc).toMatch(/Search \{displayOsName\}/)
  })

  it('uses readable text sizes for Sidebar version, bottom-left nav items, TopBar avatar menu items, and connection status label', () => {
    const sidebarSrc = readFileSync(sidebarPath, 'utf8')
    const topBarSrc = readFileSync(topBarPath, 'utf8')

    expect(sidebarSrc).toMatch(/<span className="block text-xs text-slate-500 font-mono mt-0\.5">\{version\}<\/span>/)
    expect(topBarSrc).toMatch(/<span className="text-sm font-medium">Take the tour<\/span>/)
    expect(topBarSrc).toMatch(/<span className="text-sm font-medium">\{ACTIVITY_NAV_ITEM\.label\}<\/span>/)
    expect(topBarSrc).toMatch(/<span className="text-sm font-medium">\{ARCADE_NAV_ITEM\.label\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">\{USAGE_NAV_ITEM\.label\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">Settings<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-xs text-slate-500 dark:text-slate-400">\{connectionStatusLabel\}<\/span>/)
    expect(sidebarSrc).toMatch(/data-testid="backend-status-dot"[\s\S]*?text-xs font-medium px-2 py-0\.5 rounded-full w-fit[\s\S]*?\{connectionStatusLabel\}/)
  })

  it('uses readable text sizes in RepoSwitcher for active repo, Manage projects, and branch/status badges', () => {
    const switcherSrc = readFileSync(repoSwitcherPath, 'utf8')

    expect(switcherSrc).toMatch(/<span className="text-sm font-mono font-medium truncate flex-1">\{activeLabel\}<\/span>/)
    expect(switcherSrc).toMatch(/className="[^"]*\btext-sm\b[^"]*"[\s\S]*?<span>Manage projects\.\.\.<\/span>/)
    expect(switcherSrc).toMatch(/<div className="text-xs font-mono text-slate-500 truncate">\s*\{repo\.branch\}\s*<\/div>/)
    expect(switcherSrc).toMatch(/data-testid=\{`ostk-badge-\$\{repo\.name\}`\}[\s\S]*?className="[^"]*\btext-xs\b[^"]*"[\s\S]*?<span>Tracking on<\/span>/)
    expect(switcherSrc).toMatch(/data-testid=\{`ostk-badge-\$\{repo\.name\}`\}[\s\S]*?className="[^"]*\btext-xs\b[^"]*"[\s\S]*?Tracking off/)
    expect(switcherSrc).toMatch(/data-testid=\{`init-ostk-\$\{repo\.name\}`\}[\s\S]*?className="[^"]*\btext-xs\b[^"]*"[\s\S]*?Enable tracking/)
    expect(switcherSrc).not.toContain('text-[10px]')
  })
})

describe('Dark mode contrast hierarchy and legibility', () => {
  it('defines WCAG AA+ dark-mode tokens and lifts Tailwind neutral tokens only inside [data-theme="dark"]', () => {
    const css = readFileSync(indexCssPath, 'utf8')

    const lightBlock = css.match(/:root,\s*\[data-theme="light"\]\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
    const darkBlock = css.match(/\[data-theme="dark"\]\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
    expect(lightBlock).not.toBe('')
    expect(darkBlock).not.toBe('')

    // Light theme keeps its original light canvas and does not inherit dark slate token overrides.
    expect(lightBlock).toContain('--theme-bg: #f8fafc;')
    expect(lightBlock).not.toContain('--color-slate-400:')
    expect(lightBlock).not.toContain('--color-slate-500:')

    const bg = extractCssVarHex(darkBlock, '--theme-bg')
    const text = extractCssVarHex(darkBlock, '--theme-text')
    const muted = extractCssVarHex(darkBlock, '--theme-text-muted')
    const border = extractCssVarHex(darkBlock, '--theme-border')
    const slate400 = extractCssVarHex(darkBlock, '--color-slate-400')
    const slate500 = extractCssVarHex(darkBlock, '--color-slate-500')
    const slate800 = extractCssVarHex(darkBlock, '--color-slate-800')
    const slate900 = extractCssVarHex(darkBlock, '--color-slate-900')
    const gray400 = extractCssVarHex(darkBlock, '--color-gray-400')
    const gray500 = extractCssVarHex(darkBlock, '--color-gray-500')
    const zinc400 = extractCssVarHex(darkBlock, '--color-zinc-400')
    const zinc500 = extractCssVarHex(darkBlock, '--color-zinc-500')

    // Primary and muted text easily exceed WCAG AA (4.5:1) against canvas and elevated cards.
    expect(contrastRatio(text, bg)).toBeGreaterThanOrEqual(14)
    expect(contrastRatio(muted, bg)).toBeGreaterThanOrEqual(8)
    expect(contrastRatio(muted, slate900)).toBeGreaterThanOrEqual(7)
    expect(contrastRatio(slate400, slate800)).toBeGreaterThanOrEqual(6)
    expect(contrastRatio(slate500, slate900)).toBeGreaterThanOrEqual(5.5)
    expect(contrastRatio(slate500, slate800)).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(gray400, slate800)).toBeGreaterThanOrEqual(6)
    expect(contrastRatio(gray500, slate800)).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(zinc400, slate800)).toBeGreaterThanOrEqual(6)
    expect(contrastRatio(zinc500, slate800)).toBeGreaterThanOrEqual(4.5)

    // Borders and elevated surfaces are clearly separated from the deep dark canvas.
    expect(contrastRatio(border, bg)).toBeGreaterThanOrEqual(2.2)
    expect(relativeLuminance(slate900)).toBeGreaterThan(relativeLuminance(bg))
    expect(relativeLuminance(slate800)).toBeGreaterThan(relativeLuminance(slate900))
  })

  it('defines readable dark-mode input/textarea placeholders and crisp card borders', () => {
    const css = readFileSync(indexCssPath, 'utf8')

    const placeholderMatch = css.match(
      /\[data-theme="dark"\]\s+input::placeholder,\s*\[data-theme="dark"\]\s+textarea::placeholder\s*\{\s*color:\s*(#[0-9a-fA-F]{6})\s*;/
    )
    expect(placeholderMatch, 'Missing dark-mode placeholder contrast rule').not.toBeNull()
    const placeholderHex = placeholderMatch![1]

    const darkBlock = css.match(/\[data-theme="dark"\]\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
    const slate900 = extractCssVarHex(darkBlock, '--color-slate-900')
    expect(contrastRatio(placeholderHex, slate900)).toBeGreaterThanOrEqual(6)

    const border700Match = css.match(/\[data-theme="dark"\]\s+\.dark\\:border-slate-700\s*\{\s*border-color:\s*(#[0-9a-fA-F]{6})\s*;\s*\}/)
    expect(border700Match, 'Missing dark-mode border-slate-700 override').not.toBeNull()
    const bg = extractCssVarHex(darkBlock, '--theme-bg')
    expect(contrastRatio(border700Match![1], bg)).toBeGreaterThanOrEqual(3.0)
  })

  it('gives ChatPanel empty state, clear-history icon, and composer toolbar icons explicit dark-mode contrast classes', () => {
    const chatSrc = readFileSync(chatPanelPath, 'utf8')

    // Empty state icon and helper subtitle must specify readable dark-mode colors.
    expect(chatSrc).toMatch(/<Icon name="chat" className="text-5xl text-slate-700 dark:text-slate-400 mb-3" \/>/)
    expect(chatSrc).toMatch(/<p className="text-slate-600 dark:text-slate-400 text-xs mb-6">Type \/ for commands, or just start chatting\.<\/p>/)

    // Clear history and primary composer toolbar buttons should include bright dark-mode icon colors.
    const clearBtn = chatSrc.match(/onClick=\{handleClearHistory\}[\s\S]*?data-testid="clear-history-button"/)
    expect(clearBtn).not.toBeNull()
    expect(clearBtn![0]).toContain('dark:text-slate-300')

    const attachBtn = chatSrc.match(/onClick=\{\(\) => setShowAttachmentPicker\(true\)\}[\s\S]*?data-testid="attach-btn"/)
    expect(attachBtn).not.toBeNull()
    expect(attachBtn![0]).toContain('dark:text-slate-300')

    const imageBtn = chatSrc.match(/onClick=\{\(\) => imageFileInputRef\.current\?\.click\(\)\}[\s\S]*?data-testid="image-upload-btn"/)
    expect(imageBtn).not.toBeNull()
    expect(imageBtn![0]).toContain('dark:text-slate-300')
  })
})
