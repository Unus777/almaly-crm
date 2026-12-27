/* ==========================================================================
   sw.js — Service Worker v011 для нативных Web Push уведомлений (iPhone / Mac)
   Безопасность: НЕ кэширует /api/*, кассовые данные, клиентов и токены.
   ========================================================================== */
"use strict";

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", event => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", event => {
  let payload = {};
  if (event.data) {
    try {
      payload = event.data.json();
    } catch {
      payload = { body: event.data.text() };
    }
  }

  const title = typeof payload.title === "string" && payload.title.trim()
    ? payload.title.trim()
    : "Алмали Керамик";
  const body = typeof payload.body === "string" && payload.body.trim()
    ? payload.body.trim()
    : "Новое уведомление в CRM";
  const notificationId = payload.notification_id ? String(payload.notification_id) : "";
  const data = {
    notification_id: notificationId || null,
    kind: payload.kind || null,
    link_tab: payload.link_tab || null,
    entity_id: payload.entity_id || null,
  };

  const options = {
    body,
    icon: "/assets/icon-192.png",
    badge: "/assets/icon-192.png",
    data,
    renotify: false,
  };
  if (notificationId) {
    // Same tag is used by the page fallback, so one event never pops up twice.
    options.tag = "notice-" + notificationId;
  }
  options.timestamp = Date.now();

  const notifyClients = self.clients
    .matchAll({ type: "window", includeUncontrolled: true })
    .then(clients => {
      for (const client of clients) {
        client.postMessage({
          type: "PUSH_RECEIVED",
          payload: { title, body, ...data },
        });
      }
    })
    .catch(() => {});

  event.waitUntil(
    Promise.all([
      self.registration.showNotification(title, options),
      notifyClients,
    ])
  );
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const data = event.notification.data || {};

  const targetParams = new URLSearchParams();
  if (data.notification_id) targetParams.set("notice_id", String(data.notification_id));
  if (data.kind) targetParams.set("notice_kind", String(data.kind));
  if (data.link_tab) targetParams.set("notice_tab", String(data.link_tab));
  if (data.entity_id) targetParams.set("notice_entity", String(data.entity_id));
  const targetUrl = targetParams.toString() ? `/?${targetParams.toString()}` : "/";

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(clients => {
        const sameOrigin = clients.find(c => {
          try {
            return new URL(c.url).origin === self.location.origin;
          } catch {
            return false;
          }
        });
        if (sameOrigin) {
          sameOrigin.postMessage({ type: "NOTIFICATION_CLICK", data });
          return sameOrigin.focus();
        }
        if (self.clients.openWindow) {
          return self.clients.openWindow(targetUrl);
        }
        return null;
      })
  );
});
