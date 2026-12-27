// Сотрудники на общей карте: живые геопозиции курьеров и менеджеров + передача своей геопозиции.
(() => {
'use strict';

const SHARE_KEY = 'almaly_staff_geo_share';
const HEARTBEAT_MS = 60000;
const REFRESH_MS = 30000;
const VIEWERS = ['director', 'operations', 'coordinator', 'sales'];

const state = {
  data: null,
  layers: { orders: true, courier: true, manager: true },
  markers: new Map(),
  map: null,
  popupId: null,
  popup: null,
  refreshTimer: null,
  heartbeatTimer: null,
  sharing: false,
  lastSent: 0,
  sending: false,
  hint: '',
  uiSig: '',
};

const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const api = () => window.AlmalyApi;
// state объявлен через const в app.js: он общий для классических скриптов, но не лежит в window.
// state объявлен через const в app.js: он общий для классических скриптов, но не лежит в window.
// CSP запрещает eval, поэтому читаем его через встроенный <script> (unsafe-inline разрешён).
let crmStateRef;
const readCrmState = () => {
  if (crmStateRef !== undefined) return crmStateRef;
  try {
    const tag = document.createElement('script');
    tag.textContent = 'window.__almalyCrmStateRef = (typeof state !== "undefined") ? state : null;';
    (document.head || document.documentElement).appendChild(tag);
    tag.remove();
    crmStateRef = window.__almalyCrmStateRef || null;
    delete window.__almalyCrmStateRef;
  } catch { crmStateRef = null; }
  return crmStateRef || window.state || null;
};
const me = () => { try { return readCrmState()?.me || null; } catch { return null; } };
const myRoles = () => new Set(me()?.roles || []);
const canView = () => VIEWERS.some(r => myRoles().has(r));
// Передавать геопозицию могут только те, кого показываем на карте: курьеры и менеджеры (sales),
// кроме руководства/офиса и аккаунтов шоурумов. Сервер проверяет то же самое.
const SHOWROOM_LOGINS = ['tver', 'lyublino', 'yauza'];
const NON_FIELD_ROLES = ['director', 'operations', 'coordinator', 'warehouse'];
const isTracked = () => {
  const roles = myRoles();
  if (!roles.size) return false;
  if (roles.has('courier') && ![...NON_FIELD_ROLES, 'sales'].some(r => roles.has(r))) return true;
  if (roles.has('sales') && !NON_FIELD_ROLES.some(r => roles.has(r))) {
    return !SHOWROOM_LOGINS.includes(String(me()?.login || '').trim().toLowerCase());
  }
  return false;
};

function loggedIn() {
  if (location.pathname === '/cabinet') return false;
  const body = document.body;
  if (!body || body.classList.contains('company-starting') || body.classList.contains('cabinet-readonly')) return false;
  if (!api()?.token) return false;
  const login = document.getElementById('loginOverlay');
  const pw = document.getElementById('pwChangeOverlay');
  if (!login || !login.hidden) return false;
  if (pw && !pw.hidden) return false;
  return Boolean(me());
}

async function call(path, options = {}) {
  const base = (api()?.baseUrl || location.origin).replace(/\/+$/, '');
  const headers = { Authorization: 'Bearer ' + (api()?.token || ''), ...(options.headers || {}) };
  if (options.body) headers['Content-Type'] = 'application/json';
  const res = await fetch(base + path, { ...options, headers, credentials: 'same-origin', cache: 'no-store' });
  if (!res.ok) { const err = new Error('http_' + res.status); err.status = res.status; throw err; }
  return res.status === 204 ? null : res.json();
}

function toast(msg) {
  try { if (typeof showToast === 'function') { showToast(msg); return; } } catch {}
  if (window.showToast) window.showToast(msg);
}

// ---------- Передача своей геопозиции ----------
function sharePref() { try { return localStorage.getItem(SHARE_KEY); } catch { return null; } }
function setSharePref(v) { try { if (v === null) localStorage.removeItem(SHARE_KEY); else localStorage.setItem(SHARE_KEY, v); } catch {} }

async function permissionState() {
  if (!navigator.geolocation) return 'unsupported';
  try {
    if (navigator.permissions?.query) {
      const p = await navigator.permissions.query({ name: 'geolocation' });
      return p.state;
    }
  } catch {}
  return 'unknown';
}

function getPosition() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject({ code: 0 });
    navigator.geolocation.getCurrentPosition(resolve, reject, { enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 });
  });
}

async function sendPosition(pos) {
  const c = pos.coords;
  await call('/api/company/staff-location', {
    method: 'POST',
    body: JSON.stringify({
      lat: c.latitude, lng: c.longitude,
      accuracy_m: Number.isFinite(c.accuracy) ? c.accuracy : null,
      heading: Number.isFinite(c.heading) ? c.heading : null,
      speed: Number.isFinite(c.speed) ? c.speed : null,
      source: 'browser', sharing: true,
    }),
  });
  state.lastSent = Date.now();
}

async function heartbeat(force = false) {
  if (!state.sharing || state.sending || !loggedIn() || !isTracked()) return;
  if (document.visibilityState === 'hidden' && !force) return;
  if (!force && Date.now() - state.lastSent < HEARTBEAT_MS - 5000) return;
  state.sending = true;
  try {
    const pos = await getPosition();
    if (!state.sharing) return;
    await sendPosition(pos);
    state.hint = '';
  } catch (err) {
    if (err && err.code === 1) {
      state.hint = 'Доступ к геопозиции запрещён. Разрешите его в настройках сайта в браузере.';
      stopSharing(false);
    }
  } finally {
    state.sending = false;
    updateChips();
  }
}

function startHeartbeat() {
  clearInterval(state.heartbeatTimer);
  state.heartbeatTimer = setInterval(() => heartbeat(false), HEARTBEAT_MS);
}

async function enableSharing(interactive) {
  if (!isTracked()) return;
  if (!navigator.geolocation) { state.hint = 'Геопозиция недоступна в этом браузере.'; updateChips(); return; }
  state.hint = interactive ? 'Определяем геопозицию…' : '';
  updateChips();
  try {
    const pos = await getPosition();
    await sendPosition(pos);
    state.sharing = true;
    setSharePref('on');
    state.hint = '';
    startHeartbeat();
    if (interactive) toast('Геопозиция включена — вас видно на карте');
    if (canView()) refreshStaff(true);
  } catch (err) {
    state.sharing = false;
    if (err && err.code === 1) {
      state.hint = 'Доступ к геопозиции запрещён. Разрешите его в настройках сайта в браузере.';
      setSharePref('off');
    } else if (err && (err.code === 2 || err.code === 3)) {
      state.hint = 'Не удалось определить геопозицию. Попробуйте ещё раз.';
    } else if (interactive) {
      state.hint = 'Не удалось отправить геопозицию. Попробуйте ещё раз.';
    }
    if (interactive && state.hint) toast(state.hint);
  }
  updateChips();
}

async function stopSharing(notifyServer = true) {
  state.sharing = false;
  clearInterval(state.heartbeatTimer);
  setSharePref('off');
  if (notifyServer && api()?.token) {
    try { await call('/api/company/staff-location', { method: 'POST', body: JSON.stringify({ sharing: false }) }); } catch {}
  }
  updateChips();
  if (canView()) refreshStaff(true);
}

async function autoStart() {
  if (!loggedIn() || state.sharing || !isTracked()) return;
  if (sharePref() === 'off') { updateChips(); return; }
  const perm = await permissionState();
  // Тихий запуск только если доступ уже разрешён (или ранее включали вручную там, где Permissions API нет).
  if (perm === 'granted' || (perm === 'unknown' && sharePref() === 'on')) await enableSharing(false);
  else updateChips();
}

// ---------- Чип «Поделиться геопозицией» ----------
function chipHtml(where) {
  return '<button type="button" class="sm-share sm-share-' + where + '" data-sm-share aria-pressed="false"></button>' +
    '<span class="sm-share-hint" data-sm-hint hidden></span>';
}

function updateChips() {
  document.querySelectorAll('[data-sm-share]').forEach(btn => {
    const on = state.sharing;
    btn.classList.toggle('is-on', on);
    btn.setAttribute('aria-pressed', String(on));
    btn.innerHTML = '<i class="sm-share-dot" aria-hidden="true"></i><svg class="sm-share-ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 2v4m0 12v4M2 12h4m12 0h4"/></svg><span>' + (on ? 'Геопозиция вкл' : 'Поделиться геопозицией') + '</span>';
    btn.title = on ? 'Выключить передачу моей геопозиции' : 'Показывать мою геопозицию коллегам на карте';
  });
  document.querySelectorAll('[data-sm-hint]').forEach(el => {
    el.textContent = state.hint || '';
    el.hidden = !state.hint;
  });
}

document.addEventListener('click', ev => {
  const btn = ev.target.closest?.('[data-sm-share]');
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  if (state.sharing) { stopSharing(true); toast('Передача геопозиции выключена'); }
  else enableSharing(true);
}, true);

function ensureTopbarChip() {
  const top = document.querySelector('#mainTop .top-in') || document.getElementById('mainTop');
  if (!top || !loggedIn() || !isTracked()) { document.getElementById('smTopShare')?.remove(); return; }
  if (document.getElementById('smTopShare')) return;
  const wrap = document.createElement('div');
  wrap.id = 'smTopShare';
  wrap.className = 'sm-top-share';
  wrap.innerHTML = chipHtml('top');
  const bell = top.querySelector('[data-notif-bell]');
  if (bell && bell.parentElement === top) top.insertBefore(wrap, bell);
  else top.appendChild(wrap);
  updateChips();
}

// ---------- Карта ----------
function generalPane() {
  const pane = document.getElementById('pane-map');
  if (!pane || pane.classList.contains('cs-map') || !pane.querySelector('#atControls')) return null;
  return pane;
}

function liveMap() {
  const m = window.__almalyGeneralMap;
  return m && typeof m.project === 'function' ? m : null;
}

const ICON_TRUCK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 6.5h11v9h-11z"/><path d="M13.5 9.5h4l3 3.2v2.8h-7z"/><circle cx="6.5" cy="17.5" r="1.9"/><circle cx="17" cy="17.5" r="1.9"/></svg>';
const ICON_PERSON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="3.6"/><path d="M4.8 20c.6-4 3.6-6.2 7.2-6.2s6.6 2.2 7.2 6.2"/></svg>';

function firstName(name) {
  return String(name || '').trim().split(/\s+/)[0] || 'Сотрудник';
}

function markerEl(p) {
  const wrap = document.createElement('div');
  wrap.className = 'sm-w sm-' + p.group + (p.is_online ? ' is-online' : ' is-stale');
  wrap.dataset.smId = p.user_id;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'sm-pin';
  btn.setAttribute('aria-label', p.name + ', ' + p.role_label + ', обновлено ' + p.age_text);
  btn.innerHTML = '<span class="sm-pin-ic">' + (p.group === 'courier' ? ICON_TRUCK : ICON_PERSON) + '</span>' +
    '<i class="sm-dot" aria-hidden="true"></i>' +
    '<span class="sm-label">' + esc(firstName(p.name)) + '</span>';
  btn.addEventListener('click', ev => { ev.stopPropagation(); openPopup(p.user_id); });
  wrap.appendChild(btn);
  return wrap;
}

function visibleStaff() {
  const list = state.data?.staff || [];
  return list.filter(p => p.lat != null && p.lng != null && state.layers[p.group]);
}

function syncMarkers() {
  const map = liveMap();
  const pane = generalPane();
  if (!map || !pane || !window.maplibregl) { clearMarkers(); return; }
  state.map = map;
  const list = visibleStaff();
  const keep = new Set(list.map(p => p.user_id));
  for (const [id, entry] of state.markers) {
    if (!keep.has(id)) { entry.marker.remove(); state.markers.delete(id); }
  }
  for (const p of list) {
    let entry = state.markers.get(p.user_id);
    const sig = JSON.stringify([p.group, p.is_online, p.name, p.age_text, p.role_label]);
    if (entry && entry.sig !== sig) { entry.marker.remove(); state.markers.delete(p.user_id); entry = null; }
    if (!entry) {
      const el = markerEl(p);
      const marker = new maplibregl.Marker({ element: el, anchor: 'bottom' }).setLngLat([p.lng, p.lat]).addTo(map);
      entry = { marker, el, sig };
      state.markers.set(p.user_id, entry);
    } else {
      entry.marker.setLngLat([p.lng, p.lat]);
    }
  }
  if (state.popupId && !keep.has(state.popupId)) closePopup();
  positionPopup();
  pane.classList.toggle('sm-hide-orders', !state.layers.orders);
  applyOrdersLayer(map);
}

function applyOrdersLayer(map) {
  try {
    for (const id of ['routes-case', 'routes-road', 'routes-dash']) {
      if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', state.layers.orders ? 'visible' : 'none');
    }
  } catch {}
}

function clearMarkers() {
  for (const entry of state.markers.values()) { try { entry.marker.remove(); } catch {} }
  state.markers.clear();
  closePopup();
}

function findPerson(id) {
  return (state.data?.staff || []).find(p => p.user_id === id) || null;
}

function popupHtml(p) {
  const rows = [];
  rows.push('<div class="sm-pop-age"><i class="sm-dot ' + (p.is_online ? 'on' : '') + '"></i>обновлено ' + esc(p.age_text) + (p.is_online ? '' : ' · не в сети') + '</div>');
  if (p.group === 'courier') rows.push('<div>Активных заказов: <b>' + esc(p.active_orders ?? 0) + '</b></div>');
  if (p.accuracy_m != null) rows.push('<div>Точность: ±' + Math.round(p.accuracy_m) + ' м</div>');
  const call = p.phone ? '<a class="sm-pop-call" href="tel:' + esc(String(p.phone).replace(/[^\d+]/g, '')) + '">Позвонить</a>' : '';
  return '<div class="sm-pop-head"><span class="sm-pop-ic sm-' + p.group + '">' + (p.group === 'courier' ? ICON_TRUCK : ICON_PERSON) + '</span>' +
    '<div><b>' + esc(p.name) + (p.is_me ? ' (вы)' : '') + '</b><small>' + esc(p.role_label) + '</small></div>' +
    '<button type="button" class="sm-pop-close" data-sm-close aria-label="Закрыть">×</button></div>' +
    '<div class="sm-pop-body">' + rows.join('') + '</div>' + call;
}

function openPopup(id) {
  const p = findPerson(id);
  const pane = generalPane();
  if (!p || !pane) return;
  closePopup();
  const el = document.createElement('div');
  el.className = 'sm-pop at-glass';
  el.id = 'smPopup';
  el.setAttribute('role', 'dialog');
  el.innerHTML = popupHtml(p);
  el.querySelector('[data-sm-close]').onclick = e => { e.stopPropagation(); closePopup(); };
  pane.appendChild(el);
  state.popup = el;
  state.popupId = id;
  state.markers.forEach((entry, key) => entry.el.classList.toggle('is-selected', key === id));
  positionPopup();
}

function closePopup() {
  state.popup?.remove();
  state.popup = null;
  state.popupId = null;
  state.markers.forEach(entry => entry.el.classList.remove('is-selected'));
}

function positionPopup() {
  const map = liveMap();
  if (!state.popup || !map) return;
  const p = findPerson(state.popupId);
  if (!p) return closePopup();
  const pt = map.project([p.lng, p.lat]);
  const host = document.getElementById('atMapHost');
  const pane = generalPane();
  if (!host || !pane) return;
  const hr = host.getBoundingClientRect(), pr = pane.getBoundingClientRect();
  const x = pt.x + hr.left - pr.left, y = pt.y + hr.top - pr.top;
  const w = state.popup.offsetWidth || 230, h = state.popup.offsetHeight || 120;
  let left = Math.max(8, Math.min(pr.width - w - 8, x - w / 2));
  let top = y - 58 - h;
  let below = false;
  if (top < 8) { top = y + 14; below = true; }
  state.popup.style.left = left + 'px';
  state.popup.style.top = top + 'px';
  state.popup.classList.toggle('is-below', below);
}

function focusPerson(id) {
  const p = findPerson(id);
  const map = liveMap();
  if (!p || !map) return;
  if (!state.layers[p.group]) { state.layers[p.group] = true; saveLayers(); syncMarkers(); renderPanel(); }
  const mobile = window.innerWidth <= 850;
  map.flyTo({ center: [p.lng, p.lat], zoom: Math.max(map.getZoom(), 13.5), duration: 650, essential: true,
    offset: mobile ? [0, -Math.round(window.innerHeight * 0.12)] : [120, 0] });
  setTimeout(() => openPopup(id), 700);
  openPopup(id);
}

// ---------- Панель ----------
function saveLayers() { try { localStorage.setItem('almaly_staff_map_layers', JSON.stringify(state.layers)); } catch {} }
function loadLayers() {
  try {
    const v = JSON.parse(localStorage.getItem('almaly_staff_map_layers') || 'null');
    if (v && typeof v === 'object') for (const k of ['orders', 'courier', 'manager']) if (typeof v[k] === 'boolean') state.layers[k] = v[k];
  } catch {}
}

function ensureMapUi() {
  const pane = generalPane();
  if (!pane) return;
  if (!canView()) return;
  const box = pane.querySelector('#atControls .at-box');
  if (box && !box.querySelector('#smStaff')) {
    const filters = box.querySelector('#atFilters');
    const layers = document.createElement('div');
    layers.className = 'sm-layers';
    layers.id = 'smLayers';
    layers.setAttribute('role', 'group');
    layers.setAttribute('aria-label', 'Слои карты');
    if (filters) filters.insertAdjacentElement('beforebegin', layers);
    else box.insertAdjacentElement('afterbegin', layers);
    const staff = document.createElement('div');
    staff.className = 'sm-staff';
    staff.id = 'smStaff';
    const list = box.querySelector('#atList');
    if (list) list.insertAdjacentElement('beforebegin', staff);
    else box.appendChild(staff);
  }
  const bar = pane.querySelector('#atControls .at-bar');
  if (bar && !isTracked()) bar.querySelector('.sm-bar-share')?.remove();
  if (bar && isTracked() && !bar.querySelector('[data-sm-share]')) {
    const holder = document.createElement('span');
    holder.className = 'sm-bar-share';
    holder.innerHTML = chipHtml('bar');
    const toggle = bar.querySelector('#atToggle');
    if (toggle) bar.insertBefore(holder, toggle); else bar.appendChild(holder);
    updateChips();
  }
  renderPanel();
  syncMarkers();
  startRefresh();
}

function renderPanel() {
  const pane = generalPane();
  if (!pane) return;
  const layers = pane.querySelector('#smLayers');
  const staff = pane.querySelector('#smStaff');
  const d = state.data;
  const c = d?.counts || {};
  if (layers) {
    const b = (key, label, n, cls) => '<button type="button" class="sm-layer ' + cls + '" data-sm-layer="' + key + '" aria-pressed="' + state.layers[key] + '">' +
      '<i aria-hidden="true"></i>' + label + (n == null ? '' : ' <b>' + n + '</b>') + '</button>';
    layers.innerHTML = b('orders', 'Заказы', null, 'sm-l-orders') +
      b('courier', 'Курьеры', d ? (c.couriers_on_map ?? 0) : null, 'sm-l-courier') +
      b('manager', 'Менеджеры', d ? (c.managers_on_map ?? 0) : null, 'sm-l-manager');
  }
  if (staff) {
    if (!d) { staff.innerHTML = '<div class="sm-staff-head"><b>Сотрудники на карте</b></div><p class="sm-muted">Загружаем…</p>'; return; }
    const onMap = d.staff || [];
    const missing = d.without_location || [];
    const row = p => '<button type="button" class="sm-person" data-sm-person="' + esc(p.user_id) + '">' +
      '<span class="sm-ava sm-' + p.group + (p.is_online ? ' is-online' : ' is-stale') + '">' + (p.group === 'courier' ? ICON_TRUCK : ICON_PERSON) + '<i class="sm-dot"></i></span>' +
      '<span class="sm-person-txt"><b>' + esc(p.name) + (p.is_me ? ' (вы)' : '') + '</b><small>' + esc(p.role_label) + ' · ' + esc(p.age_text) +
      (p.group === 'courier' ? ' · ' + esc(p.active_orders_text || '') : '') + '</small></span></button>';
    const missNames = missing.map(p => esc(p.name) + ' (' + esc(p.role_label.toLowerCase()) + ')').join(', ');
    staff.innerHTML = '<div class="sm-staff-head"><b>Сотрудники на карте</b><span class="sm-summary">' + esc(d.summary || '') + '</span></div>' +
      (onMap.length ? '<div class="sm-people">' + onMap.map(row).join('') + '</div>' : '<p class="sm-muted">Пока никто не передаёт геопозицию.</p>') +
      (missing.length ? '<details class="sm-missing"><summary>Нет геоданных: ' + missing.length + '</summary><p>' + missNames + '</p></details>' : '');
  }
}

document.addEventListener('click', ev => {
  const layer = ev.target.closest?.('[data-sm-layer]');
  if (layer) {
    const key = layer.dataset.smLayer;
    state.layers[key] = !state.layers[key];
    saveLayers();
    renderPanel();
    syncMarkers();
    return;
  }
  const person = ev.target.closest?.('[data-sm-person]');
  if (person) { focusPerson(person.dataset.smPerson); return; }
  if (state.popup && !ev.target.closest?.('#smPopup,.sm-w')) closePopup();
});

async function refreshStaff(force = false) {
  if (!loggedIn() || !canView()) return;
  if (!force && !generalPane()) return;
  try {
    state.data = await call('/api/company/staff-locations');
    renderPanel();
    syncMarkers();
  } catch (err) {
    if (err?.status === 403) state.data = null;
  }
}

function startRefresh() {
  if (state.refreshTimer) return;
  refreshStaff(true);
  state.refreshTimer = setInterval(() => {
    if (!generalPane() || document.visibilityState === 'hidden') return;
    refreshStaff(true);
  }, REFRESH_MS);
}

function bindMap(map) {
  if (!map || map.__smBound) return;
  map.__smBound = true;
  map.on('move', positionPopup);
  map.on('render', () => { if (state.markers.size === 0 && visibleStaff().length && generalPane()) syncMarkers(); });
  map.on('style.load', () => { applyOrdersLayer(map); });
}

// ---------- Цикл ----------
let tickTimer = null;
function tick() {
  clearTimeout(tickTimer);
  tickTimer = setTimeout(() => {
    const logged = loggedIn();
    if (!logged) {
      if (state.sharing) { state.sharing = false; clearInterval(state.heartbeatTimer); }
      document.getElementById('smTopShare')?.remove();
      clearMarkers();
      return;
    }
    ensureTopbarChip();
    if (!state.autoTried) { state.autoTried = true; autoStart(); }
    const pane = generalPane();
    if (pane && canView()) {
      ensureMapUi();
      const map = liveMap();
      if (map && map !== state.map) { clearMarkers(); state.map = map; bindMap(map); syncMarkers(); }
      else if (map) bindMap(map);
    } else if (!pane) {
      if (state.markers.size) clearMarkers();
      state.map = null;
    }
  }, 200);
}

loadLayers();
const obs = new MutationObserver(tick);
obs.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden', 'class', 'data-tab', 'data-theme'] });
window.addEventListener('almaly-map-ready', () => { tick(); });
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  heartbeat(false);
  if (generalPane()) refreshStaff(true);
});
window.addEventListener('resize', positionPopup);
setInterval(tick, 2500);
tick();

window.AlmalyStaffMap = { refresh: () => refreshStaff(true), state };
})();
