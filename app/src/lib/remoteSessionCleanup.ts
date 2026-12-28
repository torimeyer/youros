import { bumpSessionEpoch, clearNativePairing } from './serverOrigin'
import { closeAllSharedSockets } from './sharedSocket'
import { clearRemoteCsrfToken } from './remoteCsrf'

/**
 * Remote session cleanup helper.
 *
 * Clears all client-side remote state when signing out, switching Macs,
 * or being revoked so no in-flight requests, shared sockets, Keychain
 * credentials, CSRF tokens, cached chat history, or offline shell entries linger.
 */
export async function clearAllRemoteClientState(): Promise<void> {
  // 1. Immediately invalidate the session epoch and abort all in-flight fetches & retries
  bumpSessionEpoch()

  // 2. Disconnect and clear all shared WebSockets and pending WS ticket fetches
  closeAllSharedSockets()

  // 3. Clear cached CSRF token and remote-session flag
  clearRemoteCsrfToken()

  // 4. Wipe Keychain bearer token & Mac origin on native iOS (no-op on web)
  try {
    await clearNativePairing()
  } catch {
    // Ignore Keychain access errors in unsupported or restricted contexts
  }

  // 5. Clear localStorage (includes cached chat messages from ChatPanel, theme, prefs)
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.clear()
    }
  } catch {
    // Ignore storage access errors in restricted/private contexts
  }

  // 6. Clear sessionStorage
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.clear()
    }
  } catch {
    // Ignore storage access errors in restricted/private contexts
  }

  // 7. Clear all Cache Storage buckets
  try {
    if (typeof caches !== 'undefined' && typeof caches.keys === 'function') {
      const cacheNames = await caches.keys()
      await Promise.all(cacheNames.map((name) => caches.delete(name)))
    }
  } catch {
    // Ignore Cache Storage errors in unsupported or restricted environments
  }

  // 8. Notify the active service worker to clear its caches as well
  try {
    if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator && navigator.serviceWorker) {
      const sw = navigator.serviceWorker
      if (sw.controller) {
        sw.controller.postMessage({ type: 'CLEAR_REMOTE_SESSION' })
      } else if (typeof sw.getRegistration === 'function') {
        const registration = await sw.getRegistration()
        if (registration && registration.active) {
          registration.active.postMessage({ type: 'CLEAR_REMOTE_SESSION' })
        }
      }
    }
  } catch {
    // Ignore service worker messaging errors
  }
}

export async function clearRemoteSessionData(): Promise<void> {
  await clearAllRemoteClientState()
}
