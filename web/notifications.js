/* ==========================================================================
   notifications.js — Центр уведомлений и нативный Web Push (iPhone / Mac)
   Соответствует контракту миграции 007 (docs/api-contract.md):
     • GET /api/notifications, POST /api/notifications/{id}/read
     • GET /api/push/vapid-public-key, POST/DELETE /api/push/subscribe, POST /api/push/test
   ========================================================================== */
(function () {
  const Api = window.AlmalyApi;
  const POLL_MS = 30000;
  const PAGE_SIZE = 50;
  const LS_VAPID_KEY = "almaly_push_vapid_key";
  const LS_PUSH_PREF = "almaly_push_device_enabled";
  const LS_SYNC_KEY = "almaly_notif_sync_evt";
  const SS_INTENT_KEY = "almaly_pending_notice_intent";

  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));

  /* ---------- Вспомогательные функции формата времени и ключей ---------- */
  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = atob(base64);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function bytesEqual(a, b) {
    if (!a || !b || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }

  function pluralRu(n, one, few, many) {
    const mod100 = Math.abs(n) % 100;
    const mod10 = mod100 % 10;
    if (mod100 > 10 && mod100 < 20) return many;
    if (mod10 > 1 && mod10 < 5) return few;
    if (mod10 === 1) return one;
    return many;
  }

  function formatRelativeTime(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const now = new Date();
    const diffSec = Math.floor((now - d) / 1000);
    if (diffSec < 45) return "Только что";
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin} ${pluralRu(diffMin, "минуту", "минуты", "минут")} назад`;
    const diffHr = Math.floor(diffMin / 60);
    const sameDay = d.toDateString() === now.toDateString();
    if (sameDay && diffHr < 6) return `${diffHr} ${pluralRu(diffHr, "час", "часа", "часов")} назад`;
    const hhmm = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    if (sameDay) return `Сегодня, ${hhmm}`;
    const yest = new Date(now);
    yest.setDate(now.getDate() - 1);
    if (d.toDateString() === yest.toDateString()) return `Вчера, ${hhmm}`;
    const dayMon = d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" }).replace(".", "");
    return `${dayMon}, ${hhmm}`;
  }

  function getDateGroup(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "Ранее";
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return "Сегодня";
    const yest = new Date(now);
    yest.setDate(now.getDate() - 1);
    if (d.toDateString() === yest.toDateString()) return "Вчера";
    return "Ранее";
  }

  function kindMeta(kind) {
    switch (kind) {
      case "cashbook.correction_requested":
        return {
          title: "Запрос правки кассы",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`
        };
      case "cashbook.correction_decided":
        return {
          title: "Решение по кассе",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`
        };
      case "transfer.requested":
        return {
          title: "Запрос передачи рейса",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>`
        };
      case "transfer.approved":
        return {
          title: "Вам передан заказ",
          tone: "green",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M10 17h4V5H2v12h3"/><path d="M20 17h2v-3.34a4 4 0 0 0-1.17-2.83L19 9h-5v8h1"/><circle cx="7.5" cy="17.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/></svg>`
        };
      case "handoff.sent":
        return {
          title: "Передана сделка",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M19 8v6M22 11h-6"/></svg>`
        };
      case "task.created":
        return {
          title: "Новая задача",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m9 12 2 2 4-4"/></svg>`
        };
      case "task.delay":
        return {
          title: "Задержка по поручению",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 15"/></svg>`
        };
      case "task.review":
        return {
          title: "Поручение на согласовании",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`
        };
      case "task.edited":
        return {
          title: "Поручение изменено",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`
        };
      case "warehouse.created":
        return {
          title: "Новое задание на сборку",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/></svg>`
        };
      case "warehouse.shipped":
        return {
          title: "Склад отгрузил заказ",
          tone: "green",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/></svg>`
        };
      case "warehouse.issue":
        return {
          title: "Проблема на складе",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`
        };
      case "warehouse.packed":
        return {
          title: "Заказ собран на складе",
          tone: "green",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/></svg>`
        };
      case "warehouse.cancelled":
        return {
          title: "Заказ на складе отменён",
          tone: "red",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`
        };
      case "warehouse.returned":
        return {
          title: "Возврат на склад",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>`
        };
      case "courier.awaiting_packing":
        return {
          title: "Новый заказ ожидает сборки",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/></svg>`
        };
      case "transfer.planned":
        return {
          title: "Запланировано перемещение",
          tone: "blue",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>`
        };
      case "transfer.sent":
        return {
          title: "Перемещение отправлено",
          tone: "amber",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M10 17h4V5H2v12h3"/><path d="M20 17h2v-3.34a4 4 0 0 0-1.17-2.83L19 9h-5v8h1"/><circle cx="7.5" cy="17.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/></svg>`
        };
      case "transfer.received":
        return {
          title: "Перемещение принято",
          tone: "green",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/></svg>`
        };
      case "push.test":
        return {
          title: "Проверка уведомлений",
          tone: "neutral",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>`
        };
      default:
        return {
          title: "Уведомление",
          tone: "neutral",
          ic: `<svg class="ic s" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>`
        };
    }
  }

  function friendlyApiError(err) {
    const code = err?.message || "";
    const status = err?.status;
    if (status === 401) return "Сессия истекла — войдите заново";
    if (status === 403) return "Недостаточно прав для этого действия";
    if (status === 404) return "Запись не найдена или недоступна";
    if (code === "subscription_in_use") return "Это устройство привязано к другому сотруднику — обновляем подписку";
    if (code === "subscription_limit") return "Достигнут лимит (20 устройств на сотрудника)";
    if (code === "push_test_rate_limit") return "Тест можно отправлять не чаще 1 раза в 10 секунд";
    if (status === 422) return "Некорректные данные подписки или запроса";
    if (status === 429) return "Слишком много запросов — повторите чуть позже";
    if (status === 409) return "Конфликт состояния записи";
    return code || "Нет связи с сервером";
  }

  function isIOS() {
    const ua = navigator.userAgent || "";
    return /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }

  function isStandalonePwa() {
    return Boolean(
      window.matchMedia?.("(display-mode: standalone)")?.matches ||
      window.navigator.standalone === true
    );
  }

  /* ==================== МЕНЕДЖЕР УВЕДОМЛЕНИЙ И WEB PUSH ==================== */
  const NC = {
    open: false,
    filter: "all", // "all" | "unread"
    items: [],
    unreadCount: 0,
    unreadOverflow: false,
    hasMore: false,
    loading: false,
    loadingMore: false,
    markingAll: false,
    error: null,
    pollTimer: null,
    seenIds: new Set(),
    initializedLive: false,
    bc: null,
    hooks: null, // { isLive, getRole, navigate, onUnauthorized, toast, onUpdateAccountModal }

    push: {
      swReg: null,
      swError: null,
      serverEnabled: null, // null | true | false
      vapidPublicKey: null,
      subscribed: false,
      busy: false,
      testBusy: false,
      lastResult: null,
      lastError: null,
    },

    init(hooks) {
      this.hooks = hooks;
      this.captureUrlIntent();
      this.setupCrossTabSync();
      this.registerServiceWorker();
      this.setupWindowListeners();
      this.renderBell();
    },

    /* --- 1. Регистрация Service Worker и прослушивание сообщений --- */
    async registerServiceWorker() {
      if (!("serviceWorker" in navigator)) return null;
      if (!window.isSecureContext && location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
        this.push.swError = "Для Service Worker требуется HTTPS";
        return null;
      }
      try {
        const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
        this.push.swReg = reg;
        this.push.swError = null;
        navigator.serviceWorker.addEventListener("message", ev => this.onSwMessage(ev.data));
        return reg;
      } catch (err) {
        this.push.swError = err?.message || "Не удалось зарегистрировать Service Worker";
        return null;
      }
    },

    onSwMessage(msg) {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "PUSH_RECEIVED") {
        if (this.hooks?.isLive()) {
          this.refresh({ showLiveToast: true, silent: true });
        }
      } else if (msg.type === "NOTIFICATION_CLICK") {
        const data = msg.data || {};
        this.handleDeepLinkIntent(data);
      }
    },

    /* --- 2. Намерение перехода из notificationclick (до и после входа) --- */
    captureUrlIntent() {
      try {
        const params = new URLSearchParams(location.search);
        const noticeId = params.get("notice_id");
        const kind = params.get("notice_kind");
        const tab = params.get("notice_tab");
        const entity = params.get("notice_entity");
        if (noticeId || tab || entity) {
          const intent = {
            notification_id: noticeId || null,
            kind: kind || null,
            link_tab: tab || null,
            entity_id: entity || null,
          };
          sessionStorage.setItem(SS_INTENT_KEY, JSON.stringify(intent));
          params.delete("notice_id");
          params.delete("notice_kind");
          params.delete("notice_tab");
          params.delete("notice_entity");
          const clean = location.pathname + (params.toString() ? "?" + params.toString() : "") + location.hash;
          history.replaceState(null, "", clean);
        }
      } catch {}
    },

    saveIntent(intent) {
      try { sessionStorage.setItem(SS_INTENT_KEY, JSON.stringify(intent)); } catch {}
    },

    consumePendingIntent() {
      try {
        const raw = sessionStorage.getItem(SS_INTENT_KEY);
        if (!raw) return null;
        sessionStorage.removeItem(SS_INTENT_KEY);
        return JSON.parse(raw);
      } catch {
        return null;
      }
    },

    async handleDeepLinkIntent(intent) {
      if (!intent) return;
      if (!this.hooks?.isLive()) {
        this.saveIntent(intent);
        this.hooks?.openLogin?.();
        return;
      }
      let resolved = { ...intent };
      if (intent.notification_id) {
        try {
          const serverNotice = await Api.markNotificationRead(intent.notification_id);
          if (serverNotice) {
            resolved = {
              notification_id: serverNotice.id,
              kind: serverNotice.kind,
              link_tab: serverNotice.link_tab,
              entity_id: serverNotice.entity_id,
              message: serverNotice.message,
            };
          }
          await this.refresh({ silent: true });
          this.broadcastSync("read");
        } catch (err) {
          if (err.status === 401) {
            this.saveIntent(intent);
            this.hooks?.onUnauthorized?.();
            return;
          }
          if (err.status === 404) {
            this.hooks?.toast?.("Уведомление недоступно или относится к другому аккаунту");
            this.hooks?.navigateToFallback?.();
            return;
          }
        }
      }
      await this.navigateToNotice(resolved);
    },

    /* --- 3. Синхронизация между открытыми вкладками --- */
    setupCrossTabSync() {
      if ("BroadcastChannel" in window) {
        this.bc = new BroadcastChannel("almaly_notifications");
        this.bc.onmessage = ev => this.onSyncSignal(ev.data);
      }
      window.addEventListener("storage", ev => {
        if (ev.key === LS_SYNC_KEY && ev.newValue) {
          try { this.onSyncSignal(JSON.parse(ev.newValue)); } catch {}
        }
      });
    },

    broadcastSync(action) {
      const msg = { action, ts: Date.now() };
      try { this.bc?.postMessage(msg); } catch {}
      try { localStorage.setItem(LS_SYNC_KEY, JSON.stringify(msg)); } catch {}
    },

    onSyncSignal(msg) {
      if (!msg) return;
      if (msg.action === "logout") {
        this.stopAndClear();
        this.hooks?.onExternalLogout?.();
        return;
      }
      if (this.hooks?.isLive()) {
        this.refresh({ silent: true });
        if (msg.action === "push_changed") this.refreshPushState();
      }
    },

    setupWindowListeners() {
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible" && this.hooks?.isLive()) {
          this.refresh({ showLiveToast: true, silent: true });
        }
      });
      window.addEventListener("online", () => {
        if (this.hooks?.isLive()) {
          this.refresh({ showLiveToast: true, silent: true });
        }
      });
      document.addEventListener("click", ev => {
        if (!this.open) return;
        const pop = document.getElementById("notifPopover");
        const bell = ev.target.closest("[data-notif-bell]");
        if (bell) return;
        if (pop && !pop.contains(ev.target)) {
          this.closePanel();
        }
      });
      document.addEventListener("keydown", ev => {
        if (ev.key === "Escape" && this.open) this.closePanel();
      });
    },

    /* --- 4. Жизненный цикл сессии (вход / поллинг / выход) --- */
    async onAuthenticated() {
      this.seenIds.clear();
      this.initializedLive = false;
      this.items = [];
      this.error = null;
      this.startPolling();
      await Promise.all([
        this.refresh({ silent: true }),
        this.refreshPushState({ autoHeal: true }),
      ]);
      const pending = this.consumePendingIntent();
      if (pending) {
        await this.handleDeepLinkIntent(pending);
      }
    },

    startPolling() {
      this.stopPolling();
      this.pollTimer = setInterval(() => {
        if (document.visibilityState === "visible" && navigator.onLine !== false && this.hooks?.isLive()) {
          this.refresh({ showLiveToast: true, silent: true });
        }
      }, POLL_MS);
    },

    stopPolling() {
      if (this.pollTimer) {
        clearInterval(this.pollTimer);
        this.pollTimer = null;
      }
    },

    async beforeLogout() {
      // Отписка устройства строго ДО серверного logout, пока Bearer-токен ещё активен
      if (this.hooks?.isLive()) {
        await this.unsubscribeCurrentDevice({ silent: true });
      }
      this.broadcastSync("logout");
      this.stopAndClear();
    },

    stopAndClear() {
      this.stopPolling();
      this.closePanel();
      this.items = [];
      this.unreadCount = 0;
      this.unreadOverflow = false;
      this.hasMore = false;
      this.seenIds.clear();
      this.initializedLive = false;
      this.error = null;
      this.push.subscribed = false;
      this.push.lastResult = null;
      this.push.lastError = null;
      this.updateAppBadge(0);
      this.renderBell();
      this.renderPanel();
    },

    updateAppBadge(count) {
      try {
        if (count > 0 && typeof navigator.setAppBadge === "function") {
          navigator.setAppBadge(count).catch(() => {});
        } else if (typeof navigator.clearAppBadge === "function") {
          navigator.clearAppBadge().catch(() => {});
        }
      } catch {}
    },

    /* --- 5. Загрузка уведомлений из Live API (ноль фиктивных данных в Live!) --- */
    async refresh({ showLiveToast = false, silent = false } = {}) {
      if (!this.hooks?.isLive()) {
        this.renderBell();
        if (this.open) this.renderPanel();
        return;
      }
      if (!silent) {
        this.loading = true;
        this.error = null;
        if (this.open) this.renderPanel();
      }
      try {
        const [unreadList, pageList, countResp] = await Promise.all([
          Api.listNotifications({ unread: true, limit: 100, offset: 0 }),
          Api.listNotifications({ unread: this.filter === "unread", limit: PAGE_SIZE, offset: 0 }),
          typeof Api.getUnreadNotificationCount === "function"
            ? Api.getUnreadNotificationCount().catch(() => null)
            : Promise.resolve(null),
        ]);

        const prevCount = this.unreadCount;
        const exactCount = typeof countResp?.count === "number" ? countResp.count : null;
        if (exactCount !== null) {
          this.unreadOverflow = exactCount > 99;
          this.unreadCount = exactCount;
        } else {
          this.unreadOverflow = unreadList.length >= 100;
          this.unreadCount = this.unreadOverflow ? 100 : unreadList.length;
        }
        this.items = pageList;
        this.hasMore = pageList.length === PAGE_SIZE;
        this.error = null;

        // Показываем мягкое всплывающее уведомление только для действительно новых непрочитанных
        if (this.initializedLive) {
          const brandNew = unreadList.filter(n => !this.seenIds.has(n.id));
          if (brandNew.length > 0) {
            if (showLiveToast) this.showLivePopup(brandNew[0], brandNew.length);
            // Fallback for an open CRM tab: ask the browser to show a system notification
            // even if the push message itself did not reach this browser. Same tag as sw.js.
            this.showSystemNotification(brandNew[0], brandNew.length);
          }
        }
        unreadList.forEach(n => this.seenIds.add(n.id));
        pageList.forEach(n => this.seenIds.add(n.id));
        this.initializedLive = true;

        this.updateAppBadge(this.unreadCount);
        this.renderBell();
        if (this.open) this.renderPanel();
        if (prevCount !== this.unreadCount && this.open) this.renderPanel();
      } catch (err) {
        if (err.status === 401) {
          this.stopAndClear();
          this.hooks?.onUnauthorized?.();
          return;
        }
        this.error = friendlyApiError(err);
        if (this.open) this.renderPanel();
      } finally {
        this.loading = false;
        if (this.open) this.renderPanel();
      }
    },

    async loadMore() {
      if (!this.hooks?.isLive() || this.loadingMore || !this.hasMore) return;
      this.loadingMore = true;
      this.renderPanel();
      try {
        const next = await Api.listNotifications({
          unread: this.filter === "unread",
          limit: PAGE_SIZE,
          offset: this.items.length,
        });
        const existing = new Set(this.items.map(x => x.id));
        next.forEach(n => {
          this.seenIds.add(n.id);
          if (!existing.has(n.id)) this.items.push(n);
        });
        this.hasMore = next.length === PAGE_SIZE;
        this.error = null;
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return; }
        this.error = friendlyApiError(err);
      } finally {
        this.loadingMore = false;
        this.renderPanel();
      }
    },

    async markRead(id) {
      if (!this.hooks?.isLive()) {
        const demoItem = this.getDemoItems().find(x => x.id === id);
        if (demoItem && !demoItem.read_at) {
          demoItem.read_at = new Date().toISOString();
          this.renderBell();
          this.renderPanel();
        }
        return demoItem || null;
      }
      try {
        const updated = await Api.markNotificationRead(id);
        const idx = this.items.findIndex(x => x.id === id);
        if (idx >= 0) {
          const wasUnread = !this.items[idx].read_at;
          this.items[idx] = updated;
          if (this.filter === "unread") this.items.splice(idx, 1);
          if (wasUnread && this.unreadCount > 0 && !this.unreadOverflow) {
            this.unreadCount--;
          }
        }
        if (this.unreadOverflow) {
          await this.refresh({ silent: true });
        } else {
          this.updateAppBadge(this.unreadCount);
          this.renderBell();
          this.renderPanel();
        }
        this.broadcastSync("read");
        return updated;
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return null; }
        this.hooks?.toast?.(friendlyApiError(err));
        return null;
      }
    },

    async markAllRead() {
      if (this.markingAll) return;
      if (!this.hooks?.isLive()) {
        this.getDemoItems().forEach(n => { if (!n.read_at) n.read_at = new Date().toISOString(); });
        this.renderBell();
        this.renderPanel();
        this.hooks?.toast?.("Все уведомления прочитаны");
        return;
      }
      this.markingAll = true;
      this.renderPanel();
      try {
        let bulkDone = false;
        if (typeof Api.markAllNotificationsRead === "function") {
          try {
            await Api.markAllNotificationsRead();
            bulkDone = true;
          } catch (e) {
            if (e.status === 401) throw e;
            if (e.status !== 404 && e.status !== 405) throw e;
          }
        }
        if (!bulkDone) {
          // Фоллбэк: пагинация по всем непрочитанным (API возвращает до 200 за запрос)
          const attempted = new Set();
          let guard = 0;
          while (guard < 25) {
            guard++;
            const batch = await Api.listNotifications({ unread: true, limit: 200, offset: 0 });
            const todo = batch.filter(n => !attempted.has(n.id));
            if (!todo.length) break;
            for (let i = 0; i < todo.length; i += 8) {
              const slice = todo.slice(i, i + 8);
              slice.forEach(n => attempted.add(n.id));
              await Promise.all(slice.map(n => Api.markNotificationRead(n.id).catch(err => {
                if (err.status === 401) throw err;
              })));
            }
            if (batch.length < 200) break;
          }
        }
        await this.refresh({ silent: true });
        this.broadcastSync("read_all");
        this.hooks?.toast?.("Все уведомления отмечены прочитанными");
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return; }
        this.hooks?.toast?.(friendlyApiError(err));
      } finally {
        this.markingAll = false;
        this.renderPanel();
      }
    },

    /* --- 6. Навигация по клику на уведомление --- */
    async onClickNotice(id) {
      const list = this.hooks?.isLive() ? this.items : this.getDemoItems();
      const item = list.find(x => x.id === id);
      if (!item) return;
      this.closePanel();
      let resolved = item;
      if (!item.read_at) {
        const updated = await this.markRead(id);
        if (updated) resolved = updated;
      }
      await this.navigateToNotice(resolved);
    },

    async navigateToNotice(notice) {
      if (!notice) return;
      if (notice.kind === "push.test") {
        this.hooks?.toast?.("Тестовое уведомление получено и отмечено прочитанным");
        return;
      }
      if (this.hooks?.navigate) {
        await this.hooks.navigate(notice);
      }
    },

    /* --- 7. Web Push подписка / отписка / статусы (iPhone + Mac) --- */
    getPushSupportState() {
      if (isIOS() && !isStandalonePwa()) return "ios_install_required";
      if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
        return "unsupported";
      }
      if (!window.isSecureContext && location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
        return "error";
      }
      if (this.push.serverEnabled === false) return "server_disabled";
      if (Notification.permission === "denied") return "denied";
      if (this.push.lastError && !this.push.subscribed) return "error";
      if (this.push.subscribed && Notification.permission === "granted") return "enabled";
      if (Notification.permission === "default") return "permission_needed";
      return "disabled";
    },

    async refreshPushState({ autoHeal = false } = {}) {
      this.push.lastError = null;
      if (!this.hooks?.isLive()) {
        this.push.serverEnabled = null;
        this.push.subscribed = false;
        this.hooks?.onUpdateAccountModal?.();
        return;
      }
      try {
        const info = await Api.getVapidPublicKey();
        this.push.serverEnabled = Boolean(info?.enabled && info?.public_key);
        this.push.vapidPublicKey = info?.public_key || null;
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return; }
        this.push.lastError = friendlyApiError(err);
        this.hooks?.onUpdateAccountModal?.();
        return;
      }

      if (!this.push.serverEnabled || !("serviceWorker" in navigator) || !("PushManager" in window)) {
        this.push.subscribed = false;
        this.hooks?.onUpdateAccountModal?.();
        return;
      }

      try {
        const reg = this.push.swReg || await navigator.serviceWorker.ready;
        this.push.swReg = reg;
        const existing = await reg.pushManager.getSubscription();
        if (!existing) {
          this.push.subscribed = false;
          // Если пользователь ранее включил пуш и разрешение уже есть, восстанавливаем при необходимости
          if (autoHeal && localStorage.getItem(LS_PUSH_PREF) === "1" && Notification.permission === "granted") {
            await this.enablePush({ fromAutoHeal: true });
          }
          this.hooks?.onUpdateAccountModal?.();
          return;
        }

        // Проверяем, не сменился ли VAPID-ключ на сервере
        const expectedBytes = urlBase64ToUint8Array(this.push.vapidPublicKey);
        const storedKey = localStorage.getItem(LS_VAPID_KEY);
        const curAppKey = existing.options?.applicationServerKey
          ? new Uint8Array(existing.options.applicationServerKey)
          : null;
        const vapidChanged = (storedKey && storedKey !== this.push.vapidPublicKey) ||
          (curAppKey && !bytesEqual(curAppKey, expectedBytes));

        if (vapidChanged && autoHeal && Notification.permission === "granted") {
          await this.unsubscribeCurrentDevice({ silent: true });
          await this.enablePush({ fromAutoHeal: true });
          return;
        }

        // Повторно синхронизируем существующую подписку с текущим сотрудником
        if (autoHeal) {
          try {
            await Api.subscribePush(existing.toJSON());
            localStorage.setItem(LS_VAPID_KEY, this.push.vapidPublicKey);
            this.push.subscribed = true;
          } catch (err) {
            if (err.status === 409) {
              // На общем устройстве остался endpoint прошлого сотрудника — перевыпускаем чистую подписку
              await existing.unsubscribe().catch(() => {});
              this.push.subscribed = false;
              if (Notification.permission === "granted" && localStorage.getItem(LS_PUSH_PREF) === "1") {
                await this.enablePush({ fromAutoHeal: true });
              }
            } else {
              this.push.subscribed = false;
              this.push.lastError = friendlyApiError(err);
            }
          }
        } else {
          this.push.subscribed = true;
        }
      } catch (err) {
        this.push.subscribed = false;
        this.push.lastError = err?.message || "Ошибка проверки подписки";
      }
      this.hooks?.onUpdateAccountModal?.();
    },

    async enablePush({ fromAutoHeal = false } = {}) {
      if (this.push.busy) return false;
      if (!this.hooks?.isLive()) {
        this.hooks?.toast?.("Войдите в реальный аккаунт для включения Web Push");
        return false;
      }
      this.push.busy = true;
      this.push.lastError = null;
      this.push.lastResult = null;
      this.hooks?.onUpdateAccountModal?.();

      try {
        const stateCode = this.getPushSupportState();
        if (stateCode === "ios_install_required" || stateCode === "unsupported" || stateCode === "server_disabled") {
          return false;
        }

        // Разрешение запрашивается ТОЛЬКО по явному клику пользователя (никогда в autoHeal)
        if (Notification.permission !== "granted") {
          if (fromAutoHeal) return false;
          const perm = await Notification.requestPermission();
          if (perm !== "granted") {
            this.push.subscribed = false;
            return false;
          }
        }

        if (!this.push.vapidPublicKey) {
          const info = await Api.getVapidPublicKey();
          this.push.serverEnabled = Boolean(info?.enabled && info?.public_key);
          this.push.vapidPublicKey = info?.public_key || null;
        }
        if (!this.push.serverEnabled || !this.push.vapidPublicKey) {
          this.push.subscribed = false;
          return false;
        }

        const reg = this.push.swReg || await this.registerServiceWorker() || await navigator.serviceWorker.ready;
        if (!reg?.pushManager) throw new Error("PushManager недоступен");

        const keyBytes = urlBase64ToUint8Array(this.push.vapidPublicKey);
        let sub = await reg.pushManager.getSubscription();
        if (sub) {
          const curKey = sub.options?.applicationServerKey ? new Uint8Array(sub.options.applicationServerKey) : null;
          if (curKey && !bytesEqual(curKey, keyBytes)) {
            await sub.unsubscribe().catch(() => {});
            sub = null;
          }
        }
        if (!sub) {
          sub = await reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: keyBytes,
          });
        }

        try {
          await Api.subscribePush(sub.toJSON());
        } catch (err) {
          if (err.status === 409) {
            // Предыдущий сотрудник не отписал устройство — пересоздаём endpoint
            await sub.unsubscribe().catch(() => {});
            sub = await reg.pushManager.subscribe({
              userVisibleOnly: true,
              applicationServerKey: keyBytes,
            });
            await Api.subscribePush(sub.toJSON());
          } else {
            throw err;
          }
        }

        localStorage.setItem(LS_VAPID_KEY, this.push.vapidPublicKey);
        localStorage.setItem(LS_PUSH_PREF, "1");
        this.push.subscribed = true;
        this.push.lastResult = "Устройство подключено к Web Push";
        this.broadcastSync("push_changed");
        if (!fromAutoHeal) this.hooks?.toast?.("Уведомления на этом устройстве включены");
        return true;
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return false; }
        this.push.subscribed = false;
        this.push.lastError = friendlyApiError(err);
        if (!fromAutoHeal) this.hooks?.toast?.(this.push.lastError);
        return false;
      } finally {
        this.push.busy = false;
        this.hooks?.onUpdateAccountModal?.();
      }
    },

    async unsubscribeCurrentDevice({ silent = false } = {}) {
      if (this.push.busy && !silent) return;
      this.push.busy = true;
      this.push.lastError = null;
      this.hooks?.onUpdateAccountModal?.();
      try {
        const reg = this.push.swReg || ("serviceWorker" in navigator ? await navigator.serviceWorker.getRegistration("/") : null);
        const sub = reg?.pushManager ? await reg.pushManager.getSubscription() : null;
        if (sub) {
          if (this.hooks?.isLive()) {
            await Api.unsubscribePush(sub.endpoint).catch(() => {});
          }
          await sub.unsubscribe().catch(() => {});
        }
        localStorage.removeItem(LS_PUSH_PREF);
        localStorage.removeItem(LS_VAPID_KEY);
        this.push.subscribed = false;
        this.push.lastResult = silent ? null : "Уведомления на этом устройстве отключены";
        if (!silent) {
          this.broadcastSync("push_changed");
          this.hooks?.toast?.("Уведомления на этом устройстве отключены");
        }
      } catch (err) {
        if (!silent) {
          this.push.lastError = friendlyApiError(err);
          this.hooks?.toast?.(this.push.lastError);
        }
      } finally {
        this.push.busy = false;
        this.hooks?.onUpdateAccountModal?.();
      }
    },

    async togglePush() {
      if (this.push.subscribed) await this.unsubscribeCurrentDevice();
      else await this.enablePush();
    },

    async sendTestPush() {
      if (this.push.testBusy) return;
      if (!this.hooks?.isLive()) {
        this.hooks?.toast?.("Доступно после подключения к серверу CRM");
        return;
      }
      this.push.testBusy = true;
      this.push.lastError = null;
      this.push.lastResult = null;
      this.hooks?.onUpdateAccountModal?.();
      try {
        const res = await Api.sendTestPush();
        if (!res.enabled) {
          this.push.lastResult = "Запись добавлена в колокольчик, но Web Push на сервере ещё не настроен (VAPID выключен).";
        } else if (res.error === "no_server_subscription" || res.queued === 0) {
          this.push.lastResult = "Запись добавлена в колокольчик, но на сервере нет подписки этого аккаунта (0 подключённых устройств). Выключите и снова включите переключатель выше.";
        } else if (res.sent) {
          const hosts = (res.devices || []).map(d => d.host).filter(Boolean).join(", ");
          this.push.lastResult = `Пуш-сервис принял тестовый пуш: HTTP ${res.http_status}${hosts ? " (" + hosts + ")" : ""}. Если на экране ничего не появилось, проверьте уведомления браузера в системных настройках и режим «Фокус» / «Не беспокоить».`;
        } else if (typeof res.sent === "boolean") {
          this.push.lastError = `Пуш-сервис не принял тестовый пуш${res.http_status ? " (HTTP " + res.http_status + ")" : ""}${res.error ? ": " + res.error : ""}.`;
        } else {
          this.push.lastResult = `Тестовый пуш поставлен в очередь на ${res.queued} ${pluralRu(res.queued, "устройство", "устройства", "устройств")}.`;
        }
        await this.refresh({ silent: true });
      } catch (err) {
        if (err.status === 401) { this.stopAndClear(); this.hooks?.onUnauthorized?.(); return; }
        this.push.lastError = friendlyApiError(err);
      } finally {
        this.push.testBusy = false;
        this.hooks?.onUpdateAccountModal?.();
      }
    },

    /* --- 8. Демо-данные (ТОЛЬКО когда Live API не подключён) --- */
    _demoStore: null,
    getDemoItems() {
      if (!this._demoStore) {
        const now = Date.now();
        const ago = min => new Date(now - min * 60000).toISOString();
        this._demoStore = [
          { id:"dn-1", kind:"cashbook.correction_requested", message:"Сотрудник Балашихи запросил исправление строки кассы", link_tab:"reports", entity_id:"cb-3", created_at:ago(4), read_at:null, push_sent_at:null },
          { id:"dn-2", kind:"transfer.requested", message:"Курьер Рашад запросил передачу заказа ЦБ-419", link_tab:"delivery", entity_id:"ord-419", created_at:ago(18), read_at:null, push_sent_at:ago(18) },
          { id:"dn-3", kind:"handoff.sent", message:"Менеджер Артём передал сделку координатору", link_tab:"dash", entity_id:"d1", created_at:ago(95), read_at:null, push_sent_at:ago(95) },
          { id:"dn-4", kind:"task.created", message:"Вам назначена задача по доотгрузке ЦБ-418", link_tab:"tasks", entity_id:"t1", created_at:ago(1440 + 60), read_at:ago(1400), push_sent_at:ago(1440 + 60) },
          { id:"dn-5", kind:"cashbook.correction_decided", message:"Директор разрешил исправление строки отчёта", link_tab:"reports", entity_id:"cb-1", created_at:ago(4320), read_at:ago(4200), push_sent_at:ago(4320) },
        ];
      }
      return this._demoStore;
    },

    /* --- 9. Отрисовка колокольчика, панели и всплывашки --- */
    getDisplayUnreadCount() {
      if (this.hooks?.isLive()) return { count: this.unreadCount, overflow: this.unreadOverflow };
      const c = this.getDemoItems().filter(x => !x.read_at).length;
      return { count: c, overflow: false };
    },

    renderBell() {
      const { count, overflow } = this.getDisplayUnreadCount();
      const label = overflow || count > 99 ? "99+" : count > 0 ? String(count) : "";
      document.querySelectorAll("[data-notif-badge]").forEach(el => {
        el.textContent = label;
        el.hidden = !label;
      });
      document.querySelectorAll("[data-notif-bell]").forEach(btn => {
        btn.setAttribute("aria-expanded", String(this.open));
        btn.setAttribute("aria-label", label ? `Уведомления (${label} непрочитанных)` : "Уведомления");
      });
    },

    togglePanel() {
      if (this.open) this.closePanel();
      else this.openPanel();
    },

    openPanel() {
      this.open = true;
      this.renderBell();
      this.renderPanel();
      const pop = document.getElementById("notifPopover");
      if (pop) pop.classList.add("show");
      if (this.hooks?.isLive()) this.refresh({ silent: false });
    },

    closePanel() {
      this.open = false;
      this.renderBell();
      const pop = document.getElementById("notifPopover");
      if (pop) pop.classList.remove("show");
    },

    setFilter(f) {
      if (this.filter === f) return;
      this.filter = f;
      if (this.hooks?.isLive()) this.refresh({ silent: false });
      else this.renderPanel();
    },

    renderPanel() {
      const pop = document.getElementById("notifPopover");
      if (!pop) return;
      const isLive = Boolean(this.hooks?.isLive());
      const { count, overflow } = this.getDisplayUnreadCount();
      const sourceList = isLive
        ? this.items
        : this.getDemoItems().filter(x => this.filter === "all" || !x.read_at);

      let bodyHtml = "";
      if (this.loading && !sourceList.length) {
        bodyHtml = `<div class="nf-state"><div class="nf-skel"></div><div class="nf-skel"></div><div class="nf-skel"></div></div>`;
      } else if (this.error && !sourceList.length) {
        bodyHtml = `<div class="nf-empty">
          <b>Не удалось загрузить уведомления</b>
          <p>${esc(this.error)}</p>
          <button type="button" class="btn ghost sm" onclick="AlmalyNotifications.refresh()">Повторить</button>
        </div>`;
      } else if (!sourceList.length) {
        bodyHtml = `<div class="nf-empty">
          <svg class="ic" viewBox="0 0 24 24" style="width:26px;height:26px;color:var(--mut2)"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
          <b>${this.filter === "unread" ? "Все прочитано" : "Уведомлений пока нет"}</b>
          <p>${this.filter === "unread" ? "Новых непрочитанных событий нет." : "События по вашим задачам, заказам и кассе появятся здесь."}</p>
        </div>`;
      } else {
        const groups = { "Сегодня": [], "Вчера": [], "Ранее": [] };
        sourceList.forEach(n => groups[getDateGroup(n.created_at)].push(n));
        bodyHtml = Object.entries(groups)
          .filter(([, arr]) => arr.length > 0)
          .map(([grp, arr]) => `
            <div class="nf-grp">${grp}</div>
            ${arr.map(n => {
              const m = kindMeta(n.kind);
              const unread = !n.read_at;
              return `
              <div class="nf-item ${unread ? "unread" : ""}" role="button" tabindex="0" onclick="AlmalyNotifications.onClickNotice('${esc(n.id)}')">
                <span class="nf-ic ${m.tone}">${m.ic}</span>
                <div class="nf-body">
                  <div class="nf-top">
                    <span class="nf-title">${esc(m.title)}</span>
                    <time class="nf-time">${esc(formatRelativeTime(n.created_at))}</time>
                  </div>
                  <div class="nf-msg">${esc(n.message)}</div>
                </div>
                ${unread ? `<button type="button" class="nf-read-btn" title="Отметить прочитанным" aria-label="Отметить прочитанным" onclick="event.stopPropagation();AlmalyNotifications.markRead('${esc(n.id)}')"><i class="nf-dot"></i></button>` : ""}
              </div>`;
            }).join("")}
          `).join("");

        if (isLive && this.hasMore) {
          bodyHtml += `<div class="nf-more"><button type="button" class="btn ghost sm" ${this.loadingMore ? "disabled" : ""} onclick="AlmalyNotifications.loadMore()">${this.loadingMore ? "Загрузка…" : "Загрузить ещё"}</button></div>`;
        }
      }

      pop.innerHTML = `
        <div class="nf-head">
          <div class="nf-head-l">
            <b>Уведомления</b>
            ${!isLive ? `<span class="pill">Демо</span>` : ""}
          </div>
          <div class="nf-head-r">
            ${count > 0 ? `<button type="button" class="btn text" ${this.markingAll ? "disabled" : ""} onclick="AlmalyNotifications.markAllRead()">${this.markingAll ? "Сохраняю…" : "Прочитать все"}</button>` : ""}
            <button type="button" class="xbtn" onclick="AlmalyNotifications.closePanel()" aria-label="Закрыть">✕</button>
          </div>
        </div>
        <div class="nf-tabs">
          <div class="seg" style="width:100%">
            <button style="flex:1" aria-selected="${this.filter === "all"}" onclick="AlmalyNotifications.setFilter('all')">Все</button>
            <button style="flex:1" aria-selected="${this.filter === "unread"}" onclick="AlmalyNotifications.setFilter('unread')">Непрочитанные${count > 0 ? ` (${overflow ? "99+" : count})` : ""}</button>
          </div>
        </div>
        ${this.error && sourceList.length ? `<div class="nf-inline-err">${esc(this.error)}</div>` : ""}
        <div class="nf-list">${bodyHtml}</div>
        <div class="nf-foot">
          <button type="button" class="btn text" onclick="AlmalyNotifications.closePanel();openAccountModal()">Настройки Web Push</button>
        </div>
      `;
    },

    async showSystemNotification(notice, totalNew = 1) {
      try {
        if (!notice || !("Notification" in window) || Notification.permission !== "granted") return;
        if (!("serviceWorker" in navigator)) return;
        const reg = this.push.swReg || await navigator.serviceWorker.getRegistration("/");
        if (!reg || typeof reg.showNotification !== "function") return;
        const meta = kindMeta(notice.kind);
        const title = meta?.title || "Алмали Керамик";
        const body = totalNew > 1 ? `${notice.message} (+${totalNew - 1})` : notice.message;
        await reg.showNotification(title, {
          body,
          icon: "/assets/icon-192.png",
          badge: "/assets/icon-192.png",
          tag: "notice-" + String(notice.id),
          renotify: false,
          timestamp: Date.now(),
          data: {
            notification_id: String(notice.id),
            kind: notice.kind || null,
            link_tab: notice.link_tab || null,
            entity_id: notice.entity_id || null,
          },
        });
      } catch {}
    },

    showLivePopup(notice, totalNew = 1) {
      const box = document.getElementById("liveNoticeToast");
      if (!box || !notice) return;
      const m = kindMeta(notice.kind);
      box.innerHTML = `
        <span class="nf-ic ${m.tone}">${m.ic}</span>
        <div class="grow" style="min-width:0">
          <b class="trunc" style="display:block;font-size:13.5px">${esc(m.title)}${totalNew > 1 ? ` (+${totalNew - 1})` : ""}</b>
          <small class="trunc" style="display:block;font-size:12.5px;color:var(--mut)">${esc(notice.message)}</small>
        </div>
        <button type="button" class="btn pri xs" onclick="AlmalyNotifications.hideLivePopup();AlmalyNotifications.onClickNotice('${esc(notice.id)}')">Открыть</button>
        <button type="button" class="xbtn" style="width:28px;height:28px;font-size:12px" onclick="AlmalyNotifications.hideLivePopup()" aria-label="Скрыть">✕</button>
      `;
      box.classList.add("show");
      clearTimeout(this._livePopupTimer);
      this._livePopupTimer = setTimeout(() => this.hideLivePopup(), 6500);
    },

    hideLivePopup() {
      const box = document.getElementById("liveNoticeToast");
      if (box) box.classList.remove("show");
    },

    /* --- 10. Секция «Уведомления» внутри профиля сотрудника --- */
    renderSettingsSection() {
      const isLive = Boolean(this.hooks?.isLive());
      const st = this.getPushSupportState();
      const statusMap = {
        enabled:              { label: "Уведомления включены", tone: "green" },
        disabled:             { label: "Уведомления выключены", tone: "" },
        permission_needed:    { label: "Требуется разрешение", tone: "blue" },
        denied:               { label: "Запрещены в настройках устройства", tone: "red" },
        unsupported:          { label: "Браузер не поддерживает Web Push", tone: "" },
        ios_install_required: { label: "Установите приложение на экран «Домой»", tone: "amber" },
        server_disabled:      { label: "Сервер уведомлений ещё не настроен", tone: "" },
        error:                { label: "Ошибка подключения", tone: "red" },
      };
      const meta = isLive ? (statusMap[st] || statusMap.disabled) : { label: "Доступно после входа в аккаунт", tone: "" };
      const canToggle = isLive && !this.push.busy && !["ios_install_required", "unsupported", "denied", "server_disabled"].includes(st);

      let hintHtml = "";
      if (st === "ios_install_required") {
        hintHtml = `<div class="nf-info">Чтобы получать уведомления на iPhone, нажмите «Поделиться» → «На экран Домой», откройте установленное приложение и включите уведомления.</div>`;
      } else if (st === "denied") {
        hintHtml = `<div class="nf-info warn">Разрешение заблокировано в системе. Откройте настройки браузера или «Настройки → Уведомления → Алмалы» на iPhone / Mac, разрешите уведомления и обновите страницу.</div>`;
      } else if (isLive && st === "server_disabled") {
        hintHtml = `<div class="nf-info">На сервере ещё не заданы ключи VAPID. Колокольчик и история уведомлений продолжают работать в обычном режиме.</div>`;
      } else if (st === "unsupported") {
        hintHtml = `<div class="nf-info">Текущий браузер не поддерживает Web Push. Используйте Safari (Mac / iPhone PWA) или современный Chrome.</div>`;
      }

      return `
        <div class="sh-sec" style="margin-top:8px"><span>Уведомления</span><span class="st ${meta.tone}">${esc(meta.label)}</span></div>
        <div class="nf-set-box">
          <div class="nf-set-row">
            <div class="grow" style="min-width:0">
              <b>Уведомления на этом устройстве</b>
              <small>${this.push.subscribed ? "Системные пуши приходят даже при закрытой CRM" : "Включите, чтобы получать пуши на iPhone и Mac"}</small>
            </div>
            <button type="button" class="sw ${this.push.subscribed ? "on" : ""}" role="switch" aria-checked="${this.push.subscribed}" ${canToggle ? "" : "disabled"} onclick="AlmalyNotifications.togglePush()" aria-label="Уведомления на этом устройстве"><i></i></button>
          </div>
          ${hintHtml}
          ${this.push.lastResult ? `<div class="nf-info ok">${esc(this.push.lastResult)}</div>` : ""}
          ${this.push.lastError ? `<div class="err-box">${esc(this.push.lastError)}</div>` : ""}
          <div style="display:flex;gap:8px;align-items:center;justify-content:space-between;flex-wrap:wrap">
            <button type="button" class="btn ghost sm" ${!isLive || this.push.testBusy ? "disabled" : ""} onclick="AlmalyNotifications.sendTestPush()">${this.push.testBusy ? "Отправка…" : "Отправить тестовое уведомление"}</button>
            ${isLive && this.push.subscribed ? `<button type="button" class="btn text" onclick="AlmalyNotifications.unsubscribeCurrentDevice()">Отключить устройство</button>` : ""}
          </div>
        </div>
      `;
    }
  };

  window.AlmalyNotifications = NC;
})();
