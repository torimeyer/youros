/**
 * Remote session cleanup helper.
 *
 * Clears browser-local state when signing out of a remote phone/browser session
 * so no cached chat history, preferences, or offline shell entries linger.
 */
export async function clearRemoteSessionData(): Promise<void> {
  // 1. Clear localStorage (includes cached chat messages from ChatPanel, theme, prefs)
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.clear();
    }
  } catch {
    // Ignore storage access errors in restricted/private contexts
  }

  // 2. Clear sessionStorage
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.clear();
    }
  } catch {
    // Ignore storage access errors in restricted/private contexts
  }

  // 3. Clear all Cache Storage buckets
  try {
    if (typeof caches !== 'undefined' && typeof caches.keys === 'function') {
      const cacheNames = await caches.keys();
      await Promise.all(cacheNames.map((name) => caches.delete(name)));
    }
  } catch {
    // Ignore Cache Storage errors in unsupported or restricted environments
  }

  // 4. Notify the active service worker to clear its caches as well
  try {
    if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator && navigator.serviceWorker) {
      const sw = navigator.serviceWorker;
      if (sw.controller) {
        sw.controller.postMessage({ type: 'CLEAR_REMOTE_SESSION' });
      } else if (typeof sw.getRegistration === 'function') {
        const registration = await sw.getRegistration();
        if (registration && registration.active) {
          registration.active.postMessage({ type: 'CLEAR_REMOTE_SESSION' });
        }
      }
    }
  } catch {
    // Ignore service worker messaging errors
  }
}
