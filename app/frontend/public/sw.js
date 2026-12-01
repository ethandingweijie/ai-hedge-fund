/* Equitable service worker -- web push only (owner, 2026-12-02). No caching: the app stays network-first. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  let msg = {};
  try { msg = event.data ? event.data.json() : {}; } catch (e) { msg = { title: 'Equitable', body: event.data && event.data.text() }; }
  const title = msg.title || 'Equitable';
  const body = [msg.body, msg.note].filter(Boolean).join('\n');
  event.waitUntil(self.registration.showNotification(title, {
    body,
    icon: '/icon-192x192.png',
    badge: '/icon-192x192.png',
    tag: msg.tag || undefined,
    data: { url: msg.url || '/#/notifications', id: msg.id || null },
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || '/#/notifications', self.location.origin).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const w of wins) {
      if (new URL(w.url).origin === self.location.origin) {
        await w.focus();
        try { await w.navigate(target); } catch (e) { /* navigate is not allowed on some browsers: focus is enough */ }
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});
