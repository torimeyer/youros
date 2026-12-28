import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { copyTextToClipboard } from './clipboard'

describe('copyTextToClipboard', () => {
  const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  const originalExecCommandDescriptor = Object.getOwnPropertyDescriptor(document, 'execCommand')

  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    if (originalClipboardDescriptor) {
      Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
    } else {
      delete (navigator as unknown as { clipboard?: unknown }).clipboard
    }
    if (originalExecCommandDescriptor) {
      Object.defineProperty(document, 'execCommand', originalExecCommandDescriptor)
    } else {
      delete (document as unknown as { execCommand?: unknown }).execCommand
    }
  })

  it('uses navigator.clipboard.writeText when available and returns true', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })

    const ok = await copyTextToClipboard('Hello from yourOS')
    expect(ok).toBe(true)
    expect(writeText).toHaveBeenCalledWith('Hello from yourOS')
  })

  it('falls back to a read-only offscreen textarea when navigator.clipboard is unavailable', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: undefined,
    })

    let capturedTextarea: HTMLTextAreaElement | null = null
    const execCommand = vi.fn().mockImplementation((cmd: string) => {
      capturedTextarea = document.body.querySelector('textarea')
      return cmd === 'copy'
    })
    Object.defineProperty(document, 'execCommand', {
      configurable: true,
      writable: true,
      value: execCommand,
    })

    const text = 'Full multi-line response\nline two'
    const ok = await copyTextToClipboard(text)

    expect(ok).toBe(true)
    expect(execCommand).toHaveBeenCalledWith('copy')
    expect(capturedTextarea).not.toBeNull()
    expect(capturedTextarea!.value).toBe(text)
    expect(capturedTextarea!.hasAttribute('readonly')).toBe(true)
    expect(capturedTextarea!.style.position).toBe('fixed')
    expect(capturedTextarea!.style.left).toBe('-9999px')
    expect(capturedTextarea!.style.top).toBe('0px')
    expect(capturedTextarea!.style.fontSize).toBe('16px')
    // Must remove the temporary element after copying.
    expect(document.body.querySelector('textarea')).toBeNull()
  })

  it('falls back to execCommand when navigator.clipboard.writeText rejects', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('NotAllowedError'))
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const execCommand = vi.fn().mockReturnValue(true)
    Object.defineProperty(document, 'execCommand', {
      configurable: true,
      writable: true,
      value: execCommand,
    })

    const ok = await copyTextToClipboard('Fallback copy payload')

    expect(ok).toBe(true)
    expect(writeText).toHaveBeenCalledWith('Fallback copy payload')
    expect(execCommand).toHaveBeenCalledWith('copy')
    expect(document.body.querySelector('textarea')).toBeNull()
  })

  it('returns false and cleans up when fallback execCommand returns false or throws', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: undefined,
    })
    const execCommand = vi.fn().mockReturnValue(false)
    Object.defineProperty(document, 'execCommand', {
      configurable: true,
      writable: true,
      value: execCommand,
    })

    expect(await copyTextToClipboard('Will fail')).toBe(false)
    expect(document.body.querySelector('textarea')).toBeNull()

    execCommand.mockImplementation(() => {
      throw new Error('execCommand blocked')
    })
    expect(await copyTextToClipboard('Will throw')).toBe(false)
    expect(document.body.querySelector('textarea')).toBeNull()
  })
})
