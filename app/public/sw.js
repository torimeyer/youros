/**
 * yourOS Service Worker
 *
 * Handles two things:
 * 1. Push notifications: listens for push events and shows native OS notifications
 * 2. App shell caching: caches static application assets only (never /api/* data)
 *
 * Caching strategy:
 * - API requests (/api/*): network-only, never persisted in Cache Storage so
 *   sensitive remote session data is never left behind on a shared or mobile device.
 * - Navigation requests (HTML): network-first. Ensures the browser always gets
 *   the latest index.html after a deploy or restart, falling back to cache offline.
 * - Static assets (JS/CSS/images/fonts): cache-first. Vite hashes filenames, so
 *   a new deploy produces new URLs and stale entries are cleaned up on activate.
 */

// Cache name. Bump the version suffix to bust stale caches on deploy.
var SHELL_CACHE = 'myos-shell-v3';

// App shell files to cache on install.
var SHELL_FILES = [
  '/',
  '/index.html',
];

var GENERIC_LOCKSCREEN_BODY = 'You have a new update in yourOS';

// ---------------------------------------------------------------
// Install: pre-cache the app shell
// ---------------------------------------------------------------
self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(SHELL_CACHE).then(function (cache) {
      return cache.addAll(SHELL_FILES);
    }).then(function () {
      return self.skipWaiting();
    })
  );
});

// ---------------------------------------------------------------
// Activate: clean up old caches (including any legacy API data caches)
// ---------------------------------------------------------------
self.addEventListener('activate', function (event) {
  var currentCaches = [SHELL_CACHE];
  event.waitUntil(
    caches.keys().then(function (names) {
      return Promise.all(
        names.filter(function (name) {
          return currentCaches.indexOf(name) === -1;
        }).map(function (name) {
          return caches.delete(name);
        })
      );
    }).then(function () {
      return self.clients.claim();
    })
  );
});

// ---------------------------------------------------------------
// Fetch: network-only for /api/*, network-first for navigation,
//        cache-first for static assets
// ---------------------------------------------------------------
self.addEventListener('fetch', function (event) {
  var url = new URL(event.request.url);

  // Only handle same-origin GET requests
  if (url.origin !== self.location.origin) return;
  if (event.request.method !== 'GET') return;

  // Skip WebSocket upgrade requests
  if (event.request.headers.get('Upgrade') === 'websocket') return;

  // Never cache /api/* responses in Cache Storage
  if (url.pathname.startsWith('/api/')) {
    return;
  }

  // Navigation requests (HTML pages): ALWAYS network-first.
  // Without this, after a deploy or restart the browser would serve
  // the old cached index.html referencing stale JS/CSS bundle URLs.
  if (event.request.mode === 'navigate') {
    event.respondWith(networkFirstThenCache(event.request));
    return;
  }

  // Static assets (JS/CSS/images/fonts): cache-first.
  // Vite content-hashes filenames, so new deploys produce new URLs.
  event.respondWith(cacheFirstThenNetwork(event.request));
});

function cacheFirstThenNetwork(request) {
  return caches.match(request).then(function (cached) {
    if (cached) return cached;
    return fetch(request).then(function (response) {
      if (response.ok) {
        var clone = response.clone();
        caches.open(SHELL_CACHE).then(function (cache) {
          cache.put(request, clone);
        });
      }
      return response;
    }).catch(function () {
      if (request.mode === 'navigate') {
        return caches.match('/index.html');
      }
      return new Response('Offline', { status: 503, statusText: 'Offline' });
    });
  });
}

function networkFirstThenCache(request) {
  return fetch(request).then(function (response) {
    if (response.ok) {
      var clone = response.clone();
      caches.open(SHELL_CACHE).then(function (cache) {
        cache.put(request, clone);
      });
    }
    return response;
  }).catch(function () {
    return caches.match(request).then(function (cached) {
      if (cached) {
        var headers = new Headers(cached.headers);
        headers.set('X-YourOS-Cached', 'true');
        return new Response(cached.body, {
          status: cached.status,
          statusText: cached.statusText,
          headers: headers,
        });
      }
      // Offline SPA fallback for navigation
      if (request.mode === 'navigate') {
        return caches.match('/index.html');
      }
      return new Response('Offline', { status: 503, statusText: 'Offline' });
    });
  });
}

function clearAllCaches() {
  return caches.keys().then(function (names) {
    return Promise.all(
      names.map(function (name) {
        return caches.delete(name);
      })
    );
  });
}

// ---------------------------------------------------------------
// Push: show native OS notification
// ---------------------------------------------------------------
self.addEventListener('push', function (event) {
  var data = { title: 'yourOS', body: 'New notification', url: '/', tag: 'youros' };

  if (event.data) {
    try {
      data = Object.assign(data, event.data.json());
    } catch (e) {
      data.body = event.data.text();
    }
  }

  var notificationBody = data.genericPreview === true
    ? GENERIC_LOCKSCREEN_BODY
    : data.body;

  var options = {
    body: notificationBody,
    icon: '/icon-192.png',
    badge: '/icon-192.png',
    tag: data.tag || 'youros',
    renotify: false,
    silent: data.silent === true,
    data: { url: data.url || '/' },
  };

  event.waitUntil(
    self.registration.showNotification(data.title, options)
  );
});

// ---------------------------------------------------------------
// Notification click: focus or open the app
// ---------------------------------------------------------------
self.addEventListener('notificationclick', function (event) {
  event.notification.close();

  var targetUrl = event.notification.data && event.notification.data.url
    ? event.notification.data.url
    : '/';

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (clients) {
      for (var i = 0; i < clients.length; i++) {
        var client = clients[i];
        if (client.url.indexOf(self.location.origin) !== -1) {
          client.navigate(targetUrl);
          return client.focus();
        }
      }
      return self.clients.openWindow(targetUrl);
    })
  );
});

// ---------------------------------------------------------------
// Message: allow the main thread to communicate with the SW
// ---------------------------------------------------------------
self.addEventListener('message', function (event) {
  if (!event.data) return;

  if (event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
    return;
  }

  if (event.data.type === 'CLEAR_REMOTE_SESSION') {
    var cleanup = clearAllCaches().then(function () {
      if (event.ports && event.ports[0]) {
        event.ports[0].postMessage({ ok: true });
      }
    });
    if (typeof event.waitUntil === 'function') {
      event.waitUntil(cleanup);
    }
  }
});
