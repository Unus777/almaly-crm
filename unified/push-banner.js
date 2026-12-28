/* push-banner.js — баннер «Включить уведомления» после входа (Web Push opt-in).
   Изолированный модуль: использует штатный AlmalyNotifications.enablePush()
   (тот же /sw.js + VAPID + POST /api/push/subscribe, что и переключатель в профиле). */
(() => {
  'use strict';
  if (window.__almalyPushBanner) return;
  window.__almalyPushBanner = true;

  const HOUR = 3600 * 1000;
  const SNOOZE_KEY = 'almaly_push_banner_snooze_until';
  const ID = 'pushOptinBanner';
  const seen = new Set();
  const person = () => (typeof state === 'undefined' ? window.state : state)?.me?.id;
  const seenKey = id => 'almaly_push_prompt_shown_' + id;
  let owner, firstTab;
  function shown(id) {
    if (seen.has(id)) return true;
    try { return localStorage.getItem(seenKey(id)) === '1'; } catch { return false; }
  }

  const BELL = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';
  const SHARE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12"/><path d="M8 7l4-4 4 4"/><path d="M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7"/></svg>';
  const LOCK = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
  const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6L9 17l-5-5"/></svg>';

  let el = null;
  let mode = null; // 'default' | 'ios' | 'denied' | 'success'
  let busy = false;
  let checking = false;
  let timer = null;
  let successTimer = null;
  let errorText = '';

  const nc = () => window.AlmalyNotifications;

  function isIOS() {
    const ua = navigator.userAgent || '';
    return /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }
  function isStandalone() {
    return Boolean(window.matchMedia?.('(display-mode: standalone)')?.matches || window.navigator.standalone === true);
  }
  function pushSupported() {
    return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  }

  function snoozed() {
    try {
      const until = Number(localStorage.getItem(SNOOZE_KEY) || 0);
      return until > Date.now();
    } catch { return false; }
  }
  function snooze(hours) {
    try { localStorage.setItem(SNOOZE_KEY, String(Date.now() + hours * HOUR)); } catch {}
  }

  // Пользователь действительно вошёл и оболочка CRM видна (не экран входа / смены пароля / превью кабинета).
  function loggedIn() {
    if (location.pathname === '/cabinet') return false;
    const body = document.body;
    if (!body || body.classList.contains('company-starting') || body.classList.contains('cabinet-readonly')) return false;
    const api = window.AlmalyApi;
    if (!api || !api.token) return false;
    const login = document.getElementById('loginOverlay');
    const pw = document.getElementById('pwChangeOverlay');
    if (!login || !login.hidden) return false;
    if (pw && !pw.hidden) return false;
    const top = document.getElementById('mainTop');
    const main = document.getElementById('mainWrap');
    if (!top || !main || top.hidden) return false;
    if (getComputedStyle(top).display === 'none') return false;
    return true;
  }

  async function currentSubscription() {
    try {
      const reg = nc()?.push?.swReg || await navigator.serviceWorker.getRegistration('/');
      if (!reg?.pushManager) return null;
      return await reg.pushManager.getSubscription();
    } catch { return null; }
  }

  async function endpointHash(endpoint) {
    try {
      if (!endpoint || !crypto?.subtle) return null;
      const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint));
      return [...new Uint8Array(buf)].map(x => x.toString(16).padStart(2, '0')).join('').slice(0, 16);
    } catch { return null; }
  }

  // Браузерная подписка может остаться, даже если сервер её уже не хранит
  // (выход из аккаунта, 404/410 от пуш-сервиса). Тогда пуши не придут, а баннер раньше прятался.
  async function serverKnowsSubscription(sub) {
    const api = window.AlmalyApi;
    if (!api?.token || typeof api.req !== 'function') return true;
    try {
      const info = await api.req('GET', '/api/push/subscriptions');
      if (!info || typeof info.count !== 'number') return true;
      if (info.count === 0) return false;
      const h = await endpointHash(sub?.endpoint);
      if (!h || !Array.isArray(info.endpoints)) return true;
      return info.endpoints.includes(h);
    } catch {
      return true;
    }
  }

  function remove() {
    if (el) { el.remove(); el = null; }
    mode = null;
  }

  function mount() {
    if (el && el.isConnected) return el;
    el = document.createElement('section');
    el.id = ID;
    el.className = 'push-optin';
    el.setAttribute('role', 'region');
    el.setAttribute('aria-label', 'Уведомления на этом устройстве');
    const main = document.getElementById('mainWrap');
    if (main && main.parentNode) main.parentNode.insertBefore(el, main);
    else document.body.appendChild(el);
    return el;
  }

  function render(next) {
    const id = person();
    if (!loggedIn() || !id || (!el && shown(id))) return;
    if (!el) {
      owner = id;
      firstTab = document.body.dataset.tab;
      if (!firstTab || firstTab === 'map') return;
      seen.add(id);
      try { localStorage.setItem(seenKey(id), '1'); } catch {}
    }
    mode = next;
    const box = mount();
    box.dataset.mode = next;
    let icon = BELL, text = '', actions = '';
    if (next === 'default') {
      text = 'Уведомления о заказах';
      actions = '<button type="button" class="btn pri push-optin-main" data-act="enable"' + (busy ? ' disabled' : '') + '>' +
        (busy ? 'Включаем…' : 'Включить') + '</button>' +
        '<button type="button" class="btn text push-optin-later" data-act="later"' + (busy ? ' disabled' : '') + '>Позже</button>';
    } else if (next === 'ios') {
      icon = SHARE;
      text = 'Для уведомлений добавьте CRM на экран «Домой» через «Поделиться»';
      actions = '<button type="button" class="btn ghost push-optin-main" data-act="ok-ios">Понятно</button>';
    } else if (next === 'denied') {
      icon = LOCK;
      text = 'Уведомления отключены в браузере';
      actions = '<button type="button" class="btn ghost push-optin-main" data-act="ok-denied">Понятно</button>';
    } else if (next === 'success') {
      icon = CHECK;
      text = 'Уведомления включены';
    }
    box.innerHTML = '<div class="push-optin-in">' +
      '<span class="push-optin-ic">' + icon + '</span>' +
      '<div class="push-optin-txt"><span>' + text + '</span>' +
      (errorText && next === 'default' ? '<small class="push-optin-err"></small>' : '') +
      '</div>' +
      (actions ? '<div class="push-optin-acts">' + actions + '</div>' : '') +
      '</div>';
    if (errorText && next === 'default') box.querySelector('.push-optin-err').textContent = errorText;
    box.setAttribute('role', next === 'success' ? 'status' : 'region');
  }

  function syncToggles() {
    const n = nc();
    try { n?.hooks?.onUpdateAccountModal?.(); } catch {}
    try {
      if (n && typeof n.broadcastSync === 'function') n.broadcastSync('push_changed');
    } catch {}
    try { window.dispatchEvent(new CustomEvent('almaly:push-changed', { detail: { source: 'push-banner' } })); } catch {}
  }

  async function enable() {
    if (busy) return;
    busy = true;
    errorText = '';
    render('default');
    let ok = false;
    try {
      const n = nc();
      if (n && typeof n.enablePush === 'function') {
        // Вызов прямо из обработчика клика — жест пользователя сохраняется для запроса разрешения.
        ok = await n.enablePush();
      } else {
        ok = await fallbackEnable();
      }
    } catch (err) {
      ok = false;
    }
    busy = false;
    if (ok) {
      try { localStorage.removeItem(SNOOZE_KEY); } catch {}
      syncToggles();
      render('success');
      clearTimeout(successTimer);
      successTimer = setTimeout(() => { remove(); schedule(300); }, 3200);
      return;
    }
    if ('Notification' in window && Notification.permission === 'denied') {
      render('denied');
      return;
    }
    if ('Notification' in window && Notification.permission === 'default') {
      // Пользователь закрыл запрос — не навязываемся, отложим на сутки.
      snooze(24);
      remove();
      return;
    }
    const last = nc()?.push?.lastError;
    errorText = last ? String(last) : 'Не удалось включить уведомления. Попробуйте ещё раз.';
    render('default');
  }

  function b64ToBytes(s) {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // Запасной путь, если штатный модуль уведомлений не загрузился: те же шаги и те же API.
  async function fallbackEnable() {
    const api = window.AlmalyApi;
    if (!api?.token) return false;
    if (Notification.permission !== 'granted') {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') return false;
    }
    const info = await api.getVapidPublicKey();
    if (!info?.enabled || !info?.public_key) return false;
    let reg = await navigator.serviceWorker.getRegistration('/');
    if (!reg) reg = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
    await navigator.serviceWorker.ready;
    const key = b64ToBytes(info.public_key);
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    try {
      await api.subscribePush(sub.toJSON());
    } catch (err) {
      if (err && err.status === 409) {
        await sub.unsubscribe().catch(() => {});
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
        await api.subscribePush(sub.toJSON());
      } else throw err;
    }
    try {
      localStorage.setItem('almaly_push_vapid_key', info.public_key);
      localStorage.setItem('almaly_push_device_enabled', '1');
    } catch {}
    if (nc()?.push) nc().push.subscribed = true;
    return true;
  }

  async function evaluate() {
    const id = person();
    if (!id || !loggedIn() || (el && (id !== owner || firstTab !== document.body.dataset.tab))) {
      remove();
      return;
    }
    if ((!el && shown(id)) || checking || busy) return;
    if (mode === 'success') return;
    checking = true;
    try {
      if (!loggedIn()) { remove(); return; }

      if (isIOS() && !isStandalone()) {
        if (snoozed()) { remove(); return; }
        if (mode !== 'ios') render('ios');
        return;
      }
      if (!pushSupported()) { remove(); return; }

      const perm = Notification.permission;
      if (perm === 'granted' || perm === 'default') {
        const sub = await currentSubscription();
        if (!loggedIn()) { remove(); return; }
        const uiSubscribed = Boolean(nc()?.push?.subscribed);
        if (sub && (uiSubscribed || perm === 'granted')) {
          const known = await serverKnowsSubscription(sub);
          if (!loggedIn()) { remove(); return; }
          if (known) {
            // Устройство уже подписано и сервер знает эту подписку — баннер не нужен.
            remove();
            return;
          }
          // В браузере подписка есть, а на сервере её нет: предложим включить заново.
        }
        if (uiSubscribed && sub) { remove(); return; }
      }
      if (snoozed()) { remove(); return; }
      if (perm === 'denied') {
        if (mode !== 'denied') render('denied');
        return;
      }
      if (mode !== 'default') { errorText = ''; render('default'); }
    } finally {
      checking = false;
    }
  }

  function schedule(delay = 250) {
    clearTimeout(timer);
    timer = setTimeout(() => { evaluate().catch(() => {}); }, delay);
  }

  document.addEventListener('click', ev => {
    const btn = ev.target.closest?.('#' + ID + ' [data-act]');
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === 'enable') enable();
    else if (act === 'later') { snooze(24); remove(); }
    else if (act === 'ok-ios') { snooze(24); remove(); }
    else if (act === 'ok-denied') { snooze(72); remove(); }
  });

  const start = () => {
    const obs = new MutationObserver(() => schedule(200));
    obs.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    new MutationObserver(() => {
      if (el && firstTab !== document.body.dataset.tab) remove();
    }).observe(document.body, {attributes:true,attributeFilter:['data-tab']});
    for (const id of ['loginOverlay', 'pwChangeOverlay', 'mainTop']) {
      const node = document.getElementById(id);
      if (node) obs.observe(node, { attributes: true, attributeFilter: ['hidden', 'style', 'class'] });
    }
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') schedule(300); });
    window.addEventListener('focus', () => schedule(300));
    window.addEventListener('pageshow', () => schedule(300));
    // Периодическая лёгкая проверка: ловит вход/выход и синхронизацию подписки штатным модулем.
    setInterval(() => { if (document.visibilityState === 'visible') schedule(0); }, 5000);
    schedule(600);
    setTimeout(() => schedule(0), 2500);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();

  window.AlmalyPushBanner = { refresh: () => schedule(0) };
})();
