/**
 * yourOS Gemini Capture: background service worker.
 * Receives capture-turn messages from content.js and POSTs them to the local yourOS backend,
 * falling back from HTTPS to HTTP on loopback when local TLS certificates are not active.
 */

const DEFAULT_BACKEND_URL = 'https://127.0.0.1:8000';

async function postCaptureTurn(backendUrl, token, payload) {
  const requestInit = {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  };

  try {
    return await fetch(`${backendUrl}/api/gemini-capture`, requestInit);
  } catch (primaryErr) {
    if (/^https:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(backendUrl)) {
      const httpFallbackUrl = backendUrl.replace(/^https:\/\//i, 'http://');
      return await fetch(`${httpFallbackUrl}/api/gemini-capture`, requestInit);
    }
    throw primaryErr;
  }
}

chrome.runtime.onMessage.addListener((message) => {
  if (message.type !== 'capture-turn') return;

  chrome.storage.local.get(['authToken', 'backendUrl'], (result) => {
    const token = result.authToken || '';
    const backendUrl = (result.backendUrl || DEFAULT_BACKEND_URL).replace(/\/$/, '');

    if (!token) {
      console.warn('[yourOS Capture] No auth token configured. Open Options to set one.');
      return;
    }

    postCaptureTurn(backendUrl, token, message.payload).catch((err) => {
      console.error('[yourOS Capture] Failed to send turn:', err);
    });
  });
});
