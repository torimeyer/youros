/**
 * yourOS Gemini Capture: background service worker.
 * Receives capture-turn messages from content.js and POSTs them to the local yourOS backend,
 * falling back from HTTPS to HTTP on loopback when local TLS certificates are not active.
 */

// HTTPS first. A backend without a local certificate (the usual case on
// Windows and Linux) serves plain HTTP. Both stay on this computer.
const DEFAULT_BACKEND_URLS = ['https://127.0.0.1:8000', 'http://127.0.0.1:8000'];

// Returns the first address that answers the health check, or null. The token
// is only ever sent to an address that answered.
async function findBackendUrl(savedUrl) {
  const saved = (savedUrl || '').replace(/\/$/, '');
  // Earlier versions saved the default address, so treat it as "automatic".
  const candidates = !saved || DEFAULT_BACKEND_URLS.includes(saved) ? DEFAULT_BACKEND_URLS : [saved];

  for (const url of candidates) {
    try {
      const response = await fetch(`${url}/api/health`, { signal: AbortSignal.timeout(3000) });
      // 403 is also yourOS answering: the backend refuses extension origins
      // everywhere except the capture route.
      if (response.ok || response.status === 403) return url;
    } catch {
      // Try the next address.
    }
  }
  return null;
}

chrome.runtime.onMessage.addListener((message) => {
  if (message.type !== 'capture-turn') return;

  chrome.storage.local.get(['authToken', 'backendUrl'], async (result) => {
    const token = result.authToken || '';

    if (!token) {
      console.warn('[yourOS Capture] No auth token configured. Open Options to set one.');
      return;
    }

    const backendUrl = await findBackendUrl(result.backendUrl);
    if (!backendUrl) {
      console.warn('[yourOS Capture] The local backend did not answer. Turn not sent.');
      return;
    }

    fetch(`${backendUrl}/api/gemini-capture`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`,
      },
      body: JSON.stringify(message.payload),
    }).catch((err) => {
      console.error('[yourOS Capture] Failed to send turn:', err);
    });
  });
});
