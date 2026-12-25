import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

const appDir = resolve(process.cwd())
const indexHtmlPath = resolve(appDir, 'index.html')
const fontsDir = resolve(appDir, 'public', 'fonts')
const fontsCssPath = resolve(fontsDir, 'fonts.css')

describe('Self-hosted UI fonts and icons', () => {
  it('app/index.html contains zero Google Fonts references', () => {
    const html = readFileSync(indexHtmlPath, 'utf8')
    expect(html).not.toContain('fonts.googleapis.com')
    expect(html).not.toContain('fonts.gstatic.com')
  })

  it('app/index.html links the local /fonts/fonts.css stylesheet', () => {
    const html = readFileSync(indexHtmlPath, 'utf8')
    expect(html).toMatch(/<link[^>]+href="\/fonts\/fonts\.css"[^>]*rel="stylesheet"|<link[^>]+rel="stylesheet"[^>]*href="\/fonts\/fonts\.css"/)
  })

  it('app/public/fonts/fonts.css exists and declares local Inter and Material Symbols Outlined faces', () => {
    expect(existsSync(fontsCssPath), `Missing ${fontsCssPath}`).toBe(true)
    const css = readFileSync(fontsCssPath, 'utf8')
    expect(css).not.toContain('fonts.googleapis.com')
    expect(css).not.toContain('fonts.gstatic.com')
    expect(css).toContain("font-family: 'Inter'")
    expect(css).toContain("font-family: 'Material Symbols Outlined'")
  })

  it('every referenced woff2 font file exists on disk and has valid WOFF2 magic bytes', () => {
    expect(existsSync(fontsCssPath), `Missing ${fontsCssPath}`).toBe(true)
    const css = readFileSync(fontsCssPath, 'utf8')
    const urlMatches = [...css.matchAll(/url\((['"]?)([^'")]+?\.woff2)\1\)/g)]
    expect(urlMatches.length).toBeGreaterThanOrEqual(2)

    for (const match of urlMatches) {
      const ref = match[2]
      expect(ref.startsWith('http://') || ref.startsWith('https://')).toBe(false)
      const relativePath = ref.startsWith('/fonts/')
        ? ref.slice('/fonts/'.length)
        : ref.replace(/^\.\//, '')
      const fullPath = resolve(fontsDir, relativePath)
      expect(existsSync(fullPath), `Missing font file: ${fullPath}`).toBe(true)

      const bytes = readFileSync(fullPath)
      expect(bytes.length, `Font file is empty: ${fullPath}`).toBeGreaterThan(1024)
      expect(bytes.subarray(0, 4).toString('ascii'), `Invalid WOFF2 header in ${fullPath}`).toBe('wOF2')
    }
  })
})
