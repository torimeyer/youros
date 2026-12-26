import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

const appDir = resolve(process.cwd())
const indexCssPath = resolve(appDir, 'src', 'index.css')
const chatGptCardPath = resolve(appDir, 'src', 'components', 'ChatGptPlanCard.tsx')
const topBarPath = resolve(appDir, 'src', 'components', 'TopBar.tsx')
const sidebarPath = resolve(appDir, 'src', 'components', 'Sidebar.tsx')
const repoSwitcherPath = resolve(appDir, 'src', 'components', 'RepoSwitcher.tsx')

const DARK_BG_EXCLUSIONS = [
  ':not([class*="bg-black"])',
  ':not([class*="bg-slate-950"])',
  ':not([class*="bg-neutral-9"])',
  ':not([class*="bg-zinc-9"])',
  ':not([class*="bg-gray-9"])',
]

describe('Typography root scale and light-mode dark-button contrast', () => {
  it('sets default html font-size to 15px and small/medium/large scales to 14px/15px/17px in index.css', () => {
    const css = readFileSync(indexCssPath, 'utf8')
    expect(css).toMatch(/html\s*\{\s*font-size:\s*15px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="small"\]\s*\{\s*font-size:\s*14px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="medium"\]\s*\{\s*font-size:\s*15px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="large"\]\s*\{\s*font-size:\s*17px;\s*\}/)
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

  it('uses readable text sizes for Sidebar version, bottom-left nav items, and Backend status label', () => {
    const sidebarSrc = readFileSync(sidebarPath, 'utf8')

    expect(sidebarSrc).toMatch(/<span className="block text-xs text-slate-500 font-mono mt-0\.5">\{version\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">Take the tour<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">\{ACTIVITY_NAV_ITEM\.label\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">\{ARCADE_NAV_ITEM\.label\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">\{USAGE_NAV_ITEM\.label\}<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-sm font-medium">Settings<\/span>/)
    expect(sidebarSrc).toMatch(/<span className="text-xs text-slate-500">Backend<\/span>/)
    expect(sidebarSrc).toMatch(/data-testid="backend-status-dot"[\s\S]*?text-xs font-medium px-2 py-0\.5 rounded-full w-fit/)
  })

  it('uses readable text sizes in RepoSwitcher for active repo, Manage repos, and branch/status badges', () => {
    const switcherSrc = readFileSync(repoSwitcherPath, 'utf8')

    expect(switcherSrc).toMatch(/<span className="text-sm font-mono font-medium truncate flex-1">\{activeLabel\}<\/span>/)
    expect(switcherSrc).toMatch(/className="[^"]*\btext-sm\b[^"]*"[\s\S]*?<span>Manage repos<\/span>/)
    expect(switcherSrc).not.toContain('text-[10px]')
    expect(switcherSrc).not.toContain('text-[11px]')
  })
})
