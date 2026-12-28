import { describe, expect, it, vi } from 'vitest'
import {
  copyTextSafely,
  detectClientOs,
  encodeDocUrlPath,
  exampleHomePath,
  exampleProjectsPlaceholder,
  formatShortcut,
  isMacOs,
  isOsPathLike,
  modKeyPrefix,
  pathBasename,
  toPosixPath,
} from './platform'

const WIN_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
const MAC_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'
const LINUX_UA = 'Mozilla/5.0 (X11; Linux x86_64)'

describe('platform and Windows path helpers', () => {
  it('extracts basenames from both POSIX and Windows backslash paths', () => {
    expect(pathBasename('C:\\Users\\alex\\projects\\my-app\\')).toBe('my-app')
    expect(pathBasename('C:\\Users\\alex\\specs\\roadmap.md')).toBe('roadmap.md')
    expect(pathBasename('/Users/alex/projects/my-app/')).toBe('my-app')
    expect(pathBasename('notes.md')).toBe('notes.md')
    expect(pathBasename('/')).toBe('')
  })

  it('normalizes backslashes to forward slashes', () => {
    expect(toPosixPath('a\\b\\c.md')).toBe('a/b/c.md')
  })

  it('encodes spec URL paths normalizing Windows backslashes to forward slashes', () => {
    expect(encodeDocUrlPath('archive\\2026-12\\my spec.md')).toBe('archive/2026-12/my%20spec.md')
    expect(encodeDocUrlPath('archive/a#b.md')).toBe('archive/a%23b.md')
  })

  it('recognizes drive-letter, network, and home paths', () => {
    expect(isOsPathLike('C:\\Users\\alex\\repo')).toBe(true)
    expect(isOsPathLike('d:/work/repo')).toBe(true)
    expect(isOsPathLike('\\\\server\\share\\repo')).toBe(true)
    expect(isOsPathLike('~\\projects\\repo')).toBe(true)
    expect(isOsPathLike('~/projects/repo')).toBe(true)
    expect(isOsPathLike('./repo')).toBe(true)
    expect(isOsPathLike('.\\repo')).toBe(true)
    expect(isOsPathLike('/home/alex/repo')).toBe(true)
    expect(isOsPathLike('my-repo')).toBe(false)
    expect(isOsPathLike('yourOS: chat')).toBe(false)
  })

  it('detects the client OS', () => {
    expect(detectClientOs('Win32', WIN_UA)).toBe('windows')
    expect(detectClientOs('MacIntel', MAC_UA)).toBe('macos')
    expect(detectClientOs('Linux x86_64', LINUX_UA)).toBe('linux')
    // "darwin" contains "win" and must not read as Windows.
    expect(detectClientOs('', 'Mozilla/5.0 (darwin) jsdom/25')).not.toBe('windows')
    expect(detectClientOs('', 'Mozilla/5.0 (win32) jsdom/25')).toBe('windows')
    expect(isMacOs('MacIntel', MAC_UA)).toBe(true)
    expect(isMacOs('Win32', WIN_UA)).toBe(false)
  })

  it('formats shortcuts and folder placeholders per client OS', () => {
    expect(modKeyPrefix('macos')).toBe('⌘')
    expect(modKeyPrefix('windows')).toBe('Ctrl+')
    expect(formatShortcut('Shift+K', 'windows')).toBe('Ctrl+Shift+K')
    expect(formatShortcut('Shift+K', 'macos')).toBe('⌘Shift+K')
    expect(exampleProjectsPlaceholder('windows')).toBe('C:\\Users\\you\\Projects')
    expect(exampleProjectsPlaceholder('macos')).toBe('/Users/you/Projects')
    expect(exampleProjectsPlaceholder('linux')).toBe('/home/you/Projects')
    expect(exampleProjectsPlaceholder('other')).toBe('/Users/you/Projects')
    expect(exampleHomePath(['work', 'myproject'], 'windows')).toBe('C:\\Users\\you\\work\\myproject')
    expect(exampleHomePath(['work', 'myproject'], 'macos')).toBe('/Users/you/work/myproject')
  })

  it('copies text safely without throwing when clipboard is missing or rejects over HTTP', async () => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    try {
      Object.defineProperty(navigator, 'clipboard', {
        value: undefined,
        configurable: true,
      })
      await expect(copyTextSafely('hello')).resolves.toBe(false)

      const writeText = vi.fn().mockRejectedValueOnce(new Error('insecure context')).mockResolvedValueOnce(undefined)
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText },
        configurable: true,
      })
      await expect(copyTextSafely('hello')).resolves.toBe(false)
      await expect(copyTextSafely('hello')).resolves.toBe(true)
      expect(writeText).toHaveBeenCalledTimes(2)
    } finally {
      if (descriptor) {
        Object.defineProperty(navigator, 'clipboard', descriptor)
      } else {
        delete (navigator as unknown as Record<string, unknown>).clipboard
      }
    }
  })
})
