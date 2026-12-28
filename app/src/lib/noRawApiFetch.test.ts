import fs from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'

const SRC_ROOT = path.resolve(__dirname, '..')

// Only the two transport files that implement apiFetch itself may invoke raw fetch() against /api/*.
const ALLOWED_FILES = new Set([
  path.join('lib', 'api.ts'),
  path.join('lib', 'remoteCsrf.ts'),
])

function collectSourceFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (entry.name === '__tests__' || entry.name === 'node_modules') continue
      collectSourceFiles(full, out)
    } else if (
      (entry.name.endsWith('.ts') || entry.name.endsWith('.tsx')) &&
      !entry.name.includes('.test.') &&
      !entry.name.includes('.spec.')
    ) {
      out.push(full)
    }
  }
  return out
}

function stripCommentsPreservingLines(source: string): string {
  // Replace block comments with equivalent newlines so reported line numbers stay exact.
  const withoutBlock = source.replace(/\/\*[\s\S]*?\*\//g, (match) =>
    match.replace(/[^\n]/g, ' '),
  )
  // Replace single-line comments without eating string URLs like https://...
  return withoutBlock.replace(/(^|[^:\\])\/\/[^\n]*/g, '$1')
}

// Matches raw relative fetch('/api/...'), fetch("/api/..."), fetch(`/api/...`),
// window.fetch('/api/...'), globalThis.fetch('/api/...'), including multi-line calls.
// Explicit pre-pairing cross-origin calls (such as `${canonicalOrigin}/api/remote-access/pair`)
// are distinct because no Mac origin is persisted yet when pairing begins.
const RAW_API_FETCH_RE =
  /(?:^|[^\w.$])(?:(?:window|globalThis)\.)?fetch\s*\(\s*['"`]\/api(?:\/|['"`?])/gm

describe('No raw /api/* fetch() guardrail', () => {
  it('uses apiFetch or api.* instead of raw fetch() for every /api/ call in app/src', () => {
    const violations: string[] = []
    const files = collectSourceFiles(SRC_ROOT)

    for (const filePath of files) {
      const rel = path.relative(SRC_ROOT, filePath)
      if (ALLOWED_FILES.has(rel)) continue

      const raw = fs.readFileSync(filePath, 'utf8')
      const cleaned = stripCommentsPreservingLines(raw)
      RAW_API_FETCH_RE.lastIndex = 0

      let match: RegExpExecArray | null
      while ((match = RAW_API_FETCH_RE.exec(cleaned)) !== null) {
        const lineNumber = cleaned.slice(0, match.index).split('\n').length
        const snippet = match[0].trim().replace(/\s+/g, ' ')
        violations.push(`${rel}:${lineNumber} -> ${snippet}`)
      }
    }

    expect(
      violations,
      `Raw fetch('/api/...') calls must be migrated to apiFetch or api.*:\n${violations.join('\n')}`,
    ).toEqual([])
  })
})
