import { describe, it, expect } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

describe('Global select dropdown chevron styling', () => {
  it('styles native single-select dropdowns with a consistent chevron arrow in light and dark mode', () => {
    const cssPath = path.resolve(__dirname, '../index.css')
    const css = fs.readFileSync(cssPath, 'utf-8')

    expect(css).toContain('select:not([multiple]):not([size])')
    expect(css).toContain('appearance: none;')
    expect(css).toContain('padding-right: 2.25rem;')
    expect(css).toContain('cursor: pointer;')
    expect(css).toContain("stroke='%23475569'")
    expect(css).toContain("stroke='%2394a3b8'")
  })
})
