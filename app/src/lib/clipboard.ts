/**
 * Copy text to the clipboard with a safe fallback for browsers or HTTP contexts
 * (such as iOS Safari over Tailscale HTTP) where navigator.clipboard is absent
 * or rejects writes.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fall through to the offscreen textarea + execCommand fallback.
    }
  }

  if (typeof document === 'undefined' || !document.body) {
    return false
  }

  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.readOnly = true
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.left = '-9999px'
  textarea.style.top = '0'
  textarea.style.fontSize = '16px'
  textarea.style.opacity = '0'

  const previousActive = document.activeElement as HTMLElement | null
  document.body.appendChild(textarea)

  try {
    textarea.focus()
    textarea.select()
    if (typeof textarea.setSelectionRange === 'function') {
      textarea.setSelectionRange(0, text.length)
    }
    if (typeof document.execCommand !== 'function') {
      return false
    }
    return Boolean(document.execCommand('copy'))
  } catch {
    return false
  } finally {
    if (textarea.parentNode) {
      textarea.parentNode.removeChild(textarea)
    }
    if (previousActive && typeof previousActive.focus === 'function') {
      try {
        previousActive.focus()
      } catch {
        // Ignore focus restoration errors on detached elements.
      }
    }
  }
}
