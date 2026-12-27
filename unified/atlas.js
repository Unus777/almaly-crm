// Единая карта 020. Данные улиц, координаты и фильтры остаются в браузере.
// + живая карта MapLibre GL 5.24.0 + OpenFreeMap (русские подписи) + маршруты OSRM, резервный офлайн-слой streets.js.
(() => {
'use strict';

const MAPLIBRE = {
  js: 'https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.js',
  jsSri: 'sha384-5+cfbwT0iiub6VsQAdn6yz16nr6sDiQoHx6tm4O8OVYXHYOxcffFmCJBL0dgdvGp',
  css: 'https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.css',
  cssSri: 'sha384-uTttxo/aOKbdE5RlD/SPzSDoDmNvGlUYPjONi2MN/b7c9HPSvW07OIuyP7uL6jxK',
};

const EMPTY_FC = { type: 'FeatureCollection', features: [] };
const STYLES = {};
const ROAD = new Map(); // coordKey -> { road, line: [[lng,lat]...], m, s } | Promise
let libPromise = null;
let mePos = null; // [lng, lat]
let meAcc = 0;

const ORIGIN = [37.62, 55.751]; // [lng, lat]
const pane = document.getElementById('pane-map');
const colors = ['#2f5bea', '#0f9d76', '#9333ea', '#d97706', '#e11d48', '#0284c7'];
const statusLabel = s => s === 'no_trip' ? 'Нет рейса' : AlmalyViews.SHIP_STATES[s]?.label || s;
const dayLabel = d => d === 'none' ? 'Без даты' : d.split('-').reverse().join('.');
const by = id => pane.querySelector('#' + id);
const isDark = () => document.documentElement.dataset.theme === 'dark';
const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

const styleName = () => (isDark() ? 'dark' : 'positron');
const motionMs = ms => (reduceMotion() ? 0 : ms);

function kmDist(a, b) {
  // a, b are [lng, lat]
  const R = 6371, rad = x => (x * Math.PI) / 180;
  const dLat = rad(b[1] - a[1]), dLon = rad(b[0] - a[0]);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a[1])) * Math.cos(rad(b[1])) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

function routeOrder(points, start) {
  if (points.length <= 1) return points.slice();
  const left = points.slice(), out = [];
  let cur = start || left[0].pt;
  while (left.length) {
    left.sort((a, b) => kmDist(cur, a.pt) - kmDist(cur, b.pt));
    const next = left.shift();
    out.push(next);
    cur = next.pt;
  }
  return out;
}

const kmText = m => (m >= 10000 ? Math.round(m / 1000) + ' км' : (m / 1000).toFixed(1).replace('.', ',') + ' км');
const durText = s => {
  const m = Math.max(1, Math.round(s / 60));
  return m < 60 ? '~' + m + ' мин' : '~' + Math.floor(m / 60) + ' ч' + (m % 60 ? ' ' + (m % 60) + ' мин' : '');
};

function llKey(pts) {
  return pts.map(p => (+p[0]).toFixed(4) + ',' + (+p[1]).toFixed(4)).join(';');
}

function straightRoute(pts) {
  let m = 0;
  const legs = [];
  for (let i = 1; i < pts.length; i++) {
    const seg = kmDist(pts[i - 1], pts[i]) * 1300;
    legs.push(seg);
    m += seg;
  }
  return { road: false, line: pts, m, s: (m / 30000) * 3600, legs };
}

let allowRoad024=false;
function roadRoute(pts) {
  if (!allowRoad024 && pts.length > 1) return Promise.resolve(straightRoute(pts));
  if (pts.length < 2) return Promise.resolve({ road: false, line: pts, m: 0, s: 0, legs: [] });
  const capped = pts.length > 25 ? pts.slice(0, 25) : pts;
  const tail = pts.length > 25 ? pts.slice(24) : [];
  const key = llKey(pts);
  if (ROAD.has(key)) return Promise.resolve(ROAD.get(key));
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 6000);
  const coords = capped.map(p => (+p[0]).toFixed(6) + ',' + (+p[1]).toFixed(6)).join(';');
  const p = fetch('https://router.project-osrm.org/route/v1/driving/' + coords + '?overview=full&geometries=geojson', { signal: ctl.signal })
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(j => {
      const r = j && j.code === 'Ok' && j.routes && j.routes[0];
      if (!r || !r.geometry?.coordinates?.length) throw new Error('no route');
      const line = tail.length ? r.geometry.coordinates.concat(tail.slice(1)) : r.geometry.coordinates;
      const legs = Array.isArray(r.legs) ? r.legs.map(l => Number(l.distance) || 0) : [];
      let extraM = 0;
      for (let i = 1; i < tail.length; i++) {
        const seg = kmDist(tail[i - 1], tail[i]) * 1300;
        legs.push(seg);
        extraM += seg;
      }
      const out = { road: true, line, m: r.distance + extraM, s: r.duration + (extraM / 30000) * 3600, legs };
      ROAD.set(key, out);
      return out;
    })
    .catch(() => {
      const fallback = straightRoute(pts);
      ROAD.set(key, fallback);
      setTimeout(() => ROAD.delete(key), 120000);
      return fallback;
    })
    .finally(() => clearTimeout(timer));
  ROAD.set(key, p);
  return p;
}

function loadMapLibre() {
  if (window.maplibregl) return Promise.resolve();
  if (libPromise) return libPromise;
  libPromise = new Promise((ok, fail) => {
    const css = Object.assign(document.createElement('link'), {
      rel: 'stylesheet', href: MAPLIBRE.css, integrity: MAPLIBRE.cssSri, crossOrigin: 'anonymous',
    });
    const js = Object.assign(document.createElement('script'), {
      src: MAPLIBRE.js, integrity: MAPLIBRE.jsSri, crossOrigin: 'anonymous',
    });
    const timeout = setTimeout(() => { css.remove(); js.remove(); libPromise = null; fail(new Error('timeout')); }, 9000);
    js.onload = () => { clearTimeout(timeout); ok(); };
    js.onerror = () => { clearTimeout(timeout); css.remove(); js.remove(); libPromise = null; fail(new Error('load failed')); };
    document.head.append(css, js);
  });
  return libPromise;
}

async function fetchMapStyle(name) {
  if (STYLES[name]) return STYLES[name];
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 8000);
  try {
    const res = await fetch('https://tiles.openfreemap.org/styles/' + name, { signal: ctl.signal });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const s = await res.json();
    for (const l of s.layers || []) {
      if (l.layout && l.layout['text-field']) {
        l.layout['text-field'] = ['coalesce', ['get', 'name:ru'], ['get', 'name']];
      }
    }
    s.attribution = '';
    for (const src of Object.values(s.sources || {})) {
      if (src && typeof src === 'object') src.attribution = '';
    }
    STYLES[name] = s;
    return s;
  } finally {
    clearTimeout(timer);
  }
}

function accCircleGeoJson(lngLat, meters) {
  const [lng, lat] = lngLat;
  const ring = [];
  for (let i = 0; i <= 48; i++) {
    const a = (i / 48) * 2 * Math.PI;
    const dLat = (meters / 111320) * Math.sin(a);
    const dLng = (meters / (111320 * Math.cos((lat * Math.PI) / 180))) * Math.cos(a);
    ring.push([lng + dLng, lat + dLat]);
  }
  return { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [ring] } }] };
}

function yandexMapsUrl(row) {
  if (row.pt) return 'https://yandex.ru/maps/?rtext=~' + encodeURIComponent(row.pt[1] + ',' + row.pt[0]) + '&rtt=auto';
  return 'https://yandex.ru/maps/?text=' + encodeURIComponent(row.addr || '');
}

function yandexNaviUrl(row) {
  if (row.pt) return 'yandexnavi://build_route_on_map?lat_to=' + encodeURIComponent(row.pt[1]) + '&lon_to=' + encodeURIComponent(row.pt[0]);
  return 'yandexnavi://map_search?text=' + encodeURIComponent(row.addr || '');
}


const groundLive = '<div class="gmap" id="atMapHost"><div class="glmap" id="atGlMap"></div><div class="maplegal" id="atLegal"><a href="https://openfreemap.org" target="_blank" rel="noreferrer">OpenFreeMap</a> · <a href="https://openmaptiles.org" target="_blank" rel="noreferrer">OpenMapTiles</a> · <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap</a></div></div>';
const groundOffline = '<canvas class="gstatic"></canvas><canvas class="gline"></canvas><div class="gmarks"></div>' +
  '<div class="maplegal" id="atLegal">OpenFreeMap · OpenMapTiles · © OpenStreetMap contributors (ODbL)</div>';

// Courier pins use the same drop and shadow as Unit Calc. The manager markers stay round.
function tripPin(node,row,selected) {
  node.className='zpin pin-w'+(selected?' focused':'');
  if(!node.firstElementChild)node.innerHTML='<span class="pin"><span class="pin-h"><b></b></span><i class="pin-s"></i></span>';
  node.firstElementChild.className='pin '+row.marker+(selected?' on':'');
  node.querySelector('b').textContent=row.stop;
}
let cachedPaths;
function buildOfflineMap(host, onBreakpoint, trip) {
  trip?.offline();
  host.classList.add('is-offline');
  host.innerHTML = groundOffline;
  const bg = host.querySelector('.gstatic'), line = host.querySelector('.gline'), markers = host.querySelector('.gmarks');
  const limit = (v, min, max) => Math.max(min, Math.min(v, max));
  let pins = [], w, h, scale, ox, oy, current, cache, pad, paint, anim, settle, autoFit, goal, layoutScale;
  const project = ([x, y]) => [(1024 * (x + 180) / 360 - 619) * 4096, (512 * (1 - Math.asinh(Math.tan(y * Math.PI / 180)) / Math.PI) - 320) * 4096];
  const xy = p => { const [x, y] = project(p); return [ox + x * scale, oy + y * scale]; };
  function ctx(c, width, height) {
    const ratio = Math.min(2, devicePixelRatio || 1, Math.sqrt(7200000 / Math.max(1, width * height)));
    const cw = Math.round(width * ratio), ch = Math.round(height * ratio);
    if (c.width !== cw || c.height !== ch) { c.width = cw; c.height = ch; }
    const g = c.getContext('2d');
    g.setTransform(cw / width, 0, 0, ch / height, 0, 0);
    g.clearRect(0, 0, width, height);
    return g;
  }
  function streets() {
    const dark = isDark();
    const width = w + 2 * pad, height = h + 2 * pad;
    Object.assign(bg.style, { left: -pad + 'px', top: -pad + 'px', width: width + 'px', height: height + 'px', transform: 'none' });
    const g = ctx(bg, width, height);
    g.fillStyle = dark ? '#141f32' : '#eaf0f6';
    g.fillRect(0, 0, width, height);
    if (typeof geo !== 'undefined') {
      cachedPaths ??= Object.fromEntries(Object.entries(geo).map(([k, v]) => [k, new Path2D(v)]));
      g.save(); g.translate(ox + pad, oy + pad); g.scale(scale, scale); g.lineJoin = g.lineCap = 'round';
      for (const [k, a, b, t] of [
        ['blocks', '#1e2b43', '#dfe7ef'], ['grass', '#173739', '#d3eddc'], ['park', '#143a38', '#c1e7d2'],
        ['wood', '#16423e', '#b9e3ca'], ['river', '#21537c', '#92ccf5'], ['rail', '#34415a', '#b8c5d2', 1],
        ['minor', '#303e58', '#ffffff', 2.4], ['primary', '#101d33', '#cedae7', 5], ['major', '#0d1729', '#bfcede', 7],
        ['primary', '#3b4b69', '#fff', 3.3], ['major', '#556781', '#fffdf4', 5],
      ]) {
        const path = cachedPaths[k];
        if (!path) continue;
        g.strokeStyle = g.fillStyle = dark ? a : b;
        if (!t) g.fill(path); else { g.lineWidth = t / scale; g.stroke(path); }
      }
      g.restore();
    }
    cache = { scale, ox, oy };
  }
  function layer() {
    clearTimeout(settle);
    if (!cache) return streets();
    const k = scale / cache.scale, dx = ox + pad - (cache.ox + pad) * k, dy = oy + pad - (cache.oy + pad) * k;
    if (dx > pad || dy > pad || dx + (w + 2 * pad) * k < w + pad || dy + (h + 2 * pad) * k < h + pad || k > 2) return streets();
    bg.style.transform = 'translate3d(' + dx + 'px,' + dy + 'px,0) scale(' + k + ')';
    if (Math.abs(k - 1) > 0.0001) settle = setTimeout(streets, 135);
  }
  function layoutPins() {
    layoutScale = scale;
    const used = new Map(), cell = (x, y) => Math.floor(x / 42) + ',' + Math.floor(y / 42);
    for (const pin of pins) {
      let x = pin.world[0] * scale, y = pin.world[1] * scale;
      for (let round = 0; round < 6; round++) {
        let changed = false;
        const nb = [];
        for (let i = -1; i <= 1; i++) for (let j = -1; j <= 1; j++) { const b = used.get(cell(x + i * 42, y + j * 42)); if (b) nb.push(...b); }
        for (const [u, v] of nb.sort((a, b) => a[2] - b[2])) {
          const dx = x - u, dy = y - v, d = Math.hypot(dx, dy);
          if (d >= 41.95) continue;
          const ang = d > 0.01 ? Math.atan2(dy, dx) : pin.index * 2.4;
          x = u + 42 * Math.cos(ang); y = v + 42 * Math.sin(ang); changed = true;
        }
        if (!changed) break;
      }
      const k = cell(x, y);
      if (!used.has(k)) used.set(k, []);
      used.get(k).push([x, y, pin.index]);
      pin.x = x; pin.y = y;
    }
  }
  function draw() {
    paint = 0;
    if (!w || !h || !scale) return;
    layer();
    const g = ctx(line, w, h);
    if (trip) {
      const pts=(mePos?[mePos]:[]).concat(pins.filter(pin=>!pin.preview).map(pin=>pin.pt)).map(xy);
      if(pts.length>1){
        g.save();g.beginPath();g.moveTo(...pts[0]);
        for(const pt of pts.slice(1))g.lineTo(...pt);
        g.setLineDash([6,6]);g.lineWidth=2.5;
        g.strokeStyle=isDark()?'#9db9fb':'#355db4';g.stroke();g.restore();
      }
      if(mePos){
        g.beginPath();g.arc(...pts[0],7,0,Math.PI*2);g.fillStyle='#2671d8';g.fill();
        g.lineWidth=3;g.strokeStyle='#fff';g.stroke();
      }
    }
    if (layoutScale !== scale) layoutPins();
    for (const pin of pins) {
      const a = ox + pin.world[0] * scale, b = oy + pin.world[1] * scale;
      const x = ox + pin.x, y = oy + pin.y;
      if (Math.hypot(x - a, y - b) > 1) {
        g.beginPath(); g.moveTo(a, b); g.lineTo(x, y);
        g.strokeStyle = isDark() ? '#dadffba0' : '#303e5a80'; g.lineWidth = 1.5; g.stroke();
      }
      pin.node.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0) '+(trip?'translate(-50%,calc(2px - 100%))':'translate(-50%,-50%)');
    }
  }
  const schedule = () => { if (!paint) paint = requestAnimationFrame(draw); };
  const stop = () => { cancelAnimationFrame(anim); clearTimeout(autoFit); goal = null; };
  function go(s, x, y, ms = 220) {
    stop();
    if (!scale || !ms || reduceMotion()) { scale = s; ox = x; oy = y; schedule(); return; }
    const start = performance.now(), from = scale, left = ox, top = oy; goal = s;
    function tick(now) {
      const t = limit((now - start) / ms, 0, 1), u = 1 - (1 - t) ** 3;
      scale = from * (s / from) ** u;
      const f = Math.abs(s - from) < 1e-8 ? u : (scale - from) / (s - from);
      ox = left + (x - left) * f; oy = top + (y - top) * f;
      cancelAnimationFrame(paint); draw();
      if (t < 1) anim = requestAnimationFrame(tick); else goal = null;
    }
    anim = requestAnimationFrame(tick);
  }
  function bounds(card = false) {
    if (trip) {
      const pad=trip.padding(card), left=pad.left,right=w-pad.right,top=pad.top,bottom=h-pad.bottom;
      return {left,right,top,bottom,x:(left+right)/2,y:(top+bottom)/2};
    }
    const sidebar = w > 850 && by('atControls')?.classList.contains('expanded');
    const left = sidebar ? 408 : 36, right = w - 74;
    const top = Math.min(h * 0.35, sidebar ? 74 : 110);
    const bottom = h - Math.min(h * 0.38, card ? 200 : 120);
    return { left, right, top, bottom, x: (left + right) / 2, y: (top + bottom) / 2 };
  }
  function fit(ms = 240) {
    if (!w || !h) return;
    const coords=pins.map(p=>p.pt);
    if(trip&&mePos)coords.push(mePos);
    const pts=(coords.length?coords:[ORIGIN]).map(project);
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const l = Math.min(...xs), r = Math.max(...xs), t = Math.min(...ys), b = Math.max(...ys);
    const box = bounds();
    const s = Math.max(0.00005, Math.min((box.right - box.left) / (r - l || 1), (box.bottom - box.top) / (b - t || 1), pins.length ? 0.24 : 0.1));
    go(s, box.x - (r + l) * s / 2, box.y - (t + b) * s / 2, ms);
  }
  function focus(id, fromList) {
    current = id;
    pins.forEach(({node,id:pid})=>{
      node.classList.toggle('focused',current===pid);
      if(trip)node.firstElementChild.classList.toggle('on',current===pid);
      node.setAttribute('aria-pressed',String(current===pid));
    });
    const pin = pins.find(o => o.id === id);
    if (!pin) return;
    const [x, y] = project(pin.pt), box = bounds(true);
    if (trip) {
      // The visible centre can be displaced from the address by another delivery at the same entrance.
      const s=fromList?Math.max(scale,0.28):scale;
      const dx=(pin.x??x*scale)-x*scale,dy=(pin.y??y*scale)-y*scale;
      go(s,box.x-x*s-dx,box.y-y*s-dy,fromList?520:180);
    }
    else if (fromList) { const s = Math.max(scale, 0.18); go(s, box.x - x * s, box.y - y * s, 260); }
    else {
      const [u, v] = xy(pin.pt);
      const dx = limit(u, box.left, box.right) - u, dy = limit(v, box.top, box.bottom) - v;
      if (dx || dy) go(scale, ox + dx, oy + dy, 170);
    }
  }
  function zoom(d, x, y, ms = 180) {
    const box = bounds(); x ??= box.x; y ??= box.y;
    const s = limit((ms && goal || scale) * 2 ** d, Math.min(0.003, scale || 0.05), 0.85), k = s / (scale || 0.05);
    go(s, x + (ox - x) * k, y + (oy - y) * k, ms);
  }
  function update(list) {
    const first = !scale;
    markers.replaceChildren(); layoutScale = null;
    pins = list.map((o, i) => {
      const node = document.createElement('button');
      node.className = 'zpin'; node.style.setProperty('--pin', o.color);
      const number=trip ? o.stop : i+1;
      node.type='button';
      node.ariaLabel=(o.previewLabel||number)+'. '+o.addr;
      if(trip)tripPin(node,o,current===o.id);
      else node.innerHTML = '<i class="mp-ring"></i><b>' + number + '</b>';
      node.dataset.pin = o.id;
      markers.appendChild(node);
      return { node, index: i, pt: o.pt, id: o.id, world: project(o.pt), preview:o.preview };
    });
    stop();
    if (first || trip) fit(first ? 0 : 200); else { schedule(); if (pins.length) autoFit = setTimeout(() => fit(200), 85); }
  }
  function resize() {
    const width = host.clientWidth, height = host.clientHeight;
    if (!width || !height || (w === width && h === height)) return;
    const changed = w && (w > 850) !== (width > 850);
    if (scale) { stop(); ox += (width - w) / 2; oy += (height - h) / 2; }
    w = width; h = height; cache = null; pad = Math.round(limit(Math.max(w, h) * 0.18, 135, 320));
    if (changed) onBreakpoint?.(w > 850);
    if (changed || (!scale && pins.length)) fit(0); else if (scale) schedule();
  }
  resize();
  const obs = new ResizeObserver(resize); obs.observe(host);
  const fingers = new Map(); let moved = false, start;
  const local = e => { const r = host.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const center = () => { const [[x, y], [u, v] = [x, y]] = fingers.values(); return [(x + u) / 2, (y + v) / 2, Math.hypot(u - x, v - y)]; };
  host.onpointerdown = e => { if (e.button !== 0 || e.target.closest('a')) return; stop(); if (!fingers.size) moved = false; fingers.set(e.pointerId, local(e)); start = center(); if (fingers.size > 1) moved = true; e.target.setPointerCapture(e.pointerId); };
  host.onpointermove = e => { if (!fingers.has(e.pointerId)) return; fingers.set(e.pointerId, local(e)); const [x, y, d] = center(), [u, v, prev] = start; if (!moved && Math.hypot(x - u, y - v) < 3) return; moved = true; const s = prev && d ? limit(scale * d / prev, Math.min(0.003, scale), 0.85) : scale; ox = x + (ox - u) * s / scale; oy = y + (oy - v) * s / scale; scale = s; start = [x, y, d]; schedule(); };
  host.onpointercancel = host.onlostpointercapture = host.onpointerup = e => { if (fingers.delete(e.pointerId) && fingers.size) start = center(); };
  host.addEventListener('click', e => { if (moved && e.detail) { e.preventDefault(); e.stopPropagation(); return; } if (!e.target.closest('a,button') && !window.companyOfflineMap) { if(trip)trip.close();else choose(null); } }, true);
  host.addEventListener('wheel', e => { e.preventDefault(); if (!scale) return;
    if (e.ctrlKey) zoom(limit(-e.deltaY * .014, -.55, .55), ...local(e), 0);
    else if (e.deltaMode || (!e.deltaX && [100,120].includes(Math.abs(e.deltaY)))) zoom(-Math.sign(e.deltaY) * .36, ...local(e), 140);
    else { stop(); ox -= e.deltaX; oy -= e.deltaY; schedule(); } }, { passive: false });
  // Safari sends the cumulative pinch scale, unlike Ctrl+wheel in Chromium.
  let pinch = 1;
  host.addEventListener('gesturestart', e => { e.preventDefault(); pinch = 1; }, { passive: false });
  host.addEventListener('gesturechange', e => {
    e.preventDefault();
    if (fingers.size > 1 || !(e.scale > 0) || !scale) return;
    const point = Number.isFinite(e.clientX) && Number.isFinite(e.clientY) ? local(e) : [w / 2, h / 2];
    zoom(Math.log2(e.scale / pinch), ...point, 0);
    pinch = e.scale;
  }, { passive: false });
  host.addEventListener('gestureend', e => { e.preventDefault(); pinch = 1; }, { passive: false });
  return {
    isOffline: true,
    resize,
    setMe(){
      if(!mePos||!scale)return;
      const [x,y]=project(mePos),box=bounds(),s=Math.max(.24,scale);
      go(s,box.x-x*s,box.y-y*s,480);
    },
    update,
    focus,
    fit,
    zoom,
    setTheme() { cache = null; schedule(); },
    dispose() { stop(); clearTimeout(settle); cancelAnimationFrame(paint); obs.disconnect(); },
  };
}

// ---------- Live MapLibre GL + OpenFreeMap + OSRM Engine ----------
function buildLiveMap(trip) {
  const host = by('atMapHost');
  const container = by('atGlMap');
  let map = null;
  let fallback = null;
  let disposed = false;
  let activeStyle = styleName();
  let currentId = null;
  let pinList = [];
  const markers = new Map(); // id -> { marker, el, btn, row }
  let meMarker = null;
  let routeToken = 0;
  let lastFitSig = '';

  function padBox(hasCard = false) {
    if (trip) return trip.padding(hasCard);
    const w = host.clientWidth || window.innerWidth;
    const h = host.clientHeight || window.innerHeight;
    const sidebar = w > 850 && by('atControls')?.classList.contains('expanded');
    if (w > 850) {
      return { left: sidebar ? 400 : 48, right: 76, top: 64, bottom: hasCard ? 190 : 56 };
    }
    return { left: 32, right: 68, top: 76, bottom: hasCard ? 230 : Math.min(130, Math.round(h * 0.22)) };
  }

  function ensureLayers() {
    if (!map || !map.isStyleLoaded() && !map.getStyle()) return;
    if (map.getSource('routes')) return;
    const dark = isDark();
    map.addSource('me-acc', { type: 'geojson', data: EMPTY_FC });
    map.addSource('routes', { type: 'geojson', data: EMPTY_FC });

    map.addLayer({ id: 'me-acc-fill', type: 'fill', source: 'me-acc', paint: { 'fill-color': '#2563eb', 'fill-opacity': 0.14 } });
    map.addLayer({ id: 'me-acc-line', type: 'line', source: 'me-acc', paint: { 'line-color': '#2563eb', 'line-opacity': 0.38, 'line-width': 1.2 } });

    const common = { type: 'line', source: 'routes', layout: { 'line-cap': 'round', 'line-join': 'round' } };
    map.addLayer({
      ...common,
      id: 'routes-case',
      filter: ['==', ['get', 'road'], true],
      paint: {
        'line-color': dark ? '#050814' : '#ffffff',
        'line-opacity': ['coalesce', ['get', 'caseOpacity'], dark ? 0.85 : 0.95],
        'line-width': ['interpolate', ['linear'], ['zoom'], 8, 6, 14, 11],
      },
    });
    map.addLayer({
      ...common,
      id: 'routes-road',
      filter: ['==', ['get', 'road'], true],
      paint: {
        'line-color': ['coalesce', ['get', 'color'], '#2f5bea'],
        'line-opacity': ['coalesce', ['get', 'opacity'], 0.92],
        'line-width': ['interpolate', ['linear'], ['zoom'], 8, 3.2, 14, 6],
      },
    });
    map.addLayer({
      ...common,
      id: 'routes-dash',
      filter: ['!=', ['get', 'road'], true],
      paint: {
        'line-color': ['coalesce', ['get', 'color'], '#2f5bea'],
        'line-opacity': ['coalesce', ['get', 'opacity'], 0.72],
        'line-width': 3.5,
        'line-dasharray': [0.2, 2.2],
      },
    });
  }

  function syncMarkers() {
    if (!map) return;
    const keep = new Set(pinList.map(r => r.id));
    for (const [id, entry] of markers) {
      if (!keep.has(id)) {
        entry.marker.remove();
        markers.delete(id);
      }
    }
    pinList.forEach((row, idx) => {
      const n = trip ? row.stop : idx + 1;
      let entry = markers.get(row.id);
      if (!entry) {
        // Outer wrapper .mp-w has transition:none!important so MapLibre transforms never lag/drift
        const wrap = document.createElement('div');
        wrap.className = 'mp-w';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'zpin';
        btn.dataset.pin = row.id;
        if(!trip)btn.innerHTML = '<i class="mp-ring"></i><b></b>';
        wrap.appendChild(btn);
        const marker = new maplibregl.Marker({ element: wrap, anchor: trip?'bottom':'center' })
          .setLngLat(row.pt)
          .addTo(map);
        entry = { marker, el: wrap, btn, row };
        markers.set(row.id, entry);
      } else {
        entry.row = row;
        entry.marker.setLngLat(row.pt);
      }
      if(trip) {
        tripPin(entry.btn,row,currentId===row.id);
        entry.marker.setOffset([row.offset[0],row.offset[1]+2]);
      }
      entry.btn.style.setProperty('--pin', row.color);
      entry.btn.querySelector('b').textContent = String(n);
      entry.btn.ariaLabel = (row.previewLabel || n) + '. ' + row.addr;
      entry.btn.title = (row.previewLabel || n) + '. ' + row.cb + ' · ' + row.addr;
      const focused = currentId === row.id;
      entry.btn.classList.toggle('focused', focused);
      entry.btn.setAttribute('aria-pressed', String(focused));
      entry.el.classList.toggle('mp-w-focus', focused);
      entry.el.style.zIndex = focused ? '40' : String(Math.max(1, 30 - (idx % 25)));
    });
  }

  function syncMe() {
    if (!map || !mePos) return;
    if (!meMarker) {
      const el = document.createElement('div');
      el.className = 'me-w';
      el.innerHTML = '<div class="me"><i></i></div>';
      meMarker = new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat(mePos).addTo(map);
    } else {
      meMarker.setLngLat(mePos);
    }
    const src = map.getSource('me-acc');
    if (src) src.setData(meAcc > 25 ? accCircleGeoJson(mePos, Math.min(meAcc, 2000)) : EMPTY_FC);
  }

  function pickRouteGroups() {
    if(trip){
      // Shared pins stay visible, but only my own stops belong in the routing request.
      const rows=pinList.filter(r=>!r.preview);
      return rows.length+(mePos?1:0)>=2?
        [{courier:'me',color:isDark()?'#6F8BFF':'#3B5BDB',rows,primary:true}]:[];
    }
    // Decide which courier route(s) to draw cleanly without creating a spiderweb
    const byCourier = new Map();
    for (const r of pinList) {
      if (!byCourier.has(r.courier)) byCourier.set(r.courier, []);
      byCourier.get(r.courier).push(r);
    }
    // If a stop is currently focused, highlight that stop's courier route!
    if (currentId) {
      const sel = pinList.find(r => r.id === currentId);
      if (sel) {
        const grp = byCourier.get(sel.courier) || [];
        if (grp.length >= 2 || (getCaps().isPureCourier && mePos && grp.length >= 1)) {
          return [{ courier: sel.courier, color: sel.color, rows: grp, primary: true }];
        }
      }
    }
    const eligible = [...byCourier.entries()]
      .filter(([, rows]) => rows.length >= 2 || (getCaps().isPureCourier && mePos && rows.length >= 1))
      .map(([courier, rows]) => ({ courier, color: rows[0].color, rows, primary: byCourier.size === 1 }));
    if (!eligible.length) return [];
    // Avoid spaghetti when too many couriers or stops are unfiltered
    if (eligible.length > 5 || pinList.length > 45) return [];
    return eligible;
  }

  async function drawRoutes() {
    if (!map) return;
    if (!map.getSource('routes')) ensureLayers();
    const src = map.getSource('routes');
    if (!src) return;
    const token = ++routeToken;
    const groups = pickRouteGroups();
    if (!groups.length) {
      src.setData(EMPTY_FC);
      const multi = new Set(pinList.map(r => r.courier)).size > 1;
      setRouteMeta(multi && pinList.length > 1 ? 'Выберите курьера или точку для маршрута' : '', true);
      trip?.onRoute?.({ road: false, m: 0, s: 0, legs: [], fromMe: false });
      return;
    }

    const startFromMe = (trip || getCaps().isPureCourier) && mePos;
    const ordered = groups.map(g => {
      const ord = trip ? g.rows : routeOrder(g.rows, startFromMe ? mePos : null);
      const pts = (startFromMe ? [mePos] : []).concat(ord.map(r => r.pt));
      return { ...g, pts };
    });

    // Immediate preview (cached road or dashed pending)
    const previewFeatures = [];
    for (const g of ordered) {
      const cached = (!trip || allowRoad024) && ROAD.get(llKey(g.pts));
      const ready = cached && !(cached instanceof Promise);
      previewFeatures.push({
        type: 'Feature',
        properties: { road: ready ? cached.road : false, color: g.color, opacity: g.primary ? 0.92 : 0.72 },
        geometry: { type: 'LineString', coordinates: ready ? cached.line : g.pts },
      });
    }
    src.setData({ type: 'FeatureCollection', features: previewFeatures });

    // Resolve OSRM driving routes
    const results = await Promise.all(ordered.map(g => roadRoute(g.pts).then(data => ({ ...g, data }))));
    if (disposed || token !== routeToken || !map || !map.getSource('routes')) return;

    let totalM = 0, totalS = 0, allRoad = true;
    const features = results.map(g => {
      totalM += g.data.m || 0;
      totalS += g.data.s || 0;
      if (!g.data.road) allRoad = false;
      return {
        type: 'Feature',
        properties: {
          road: g.data.road,
          color: g.color,
          opacity: g.primary ? 0.92 : 0.74,
          caseOpacity: g.primary ? (isDark() ? 0.85 : 0.95) : 0.65,
        },
        geometry: { type: 'LineString', coordinates: g.data.line },
      };
    });
    map.getSource('routes').setData({ type: 'FeatureCollection', features });
    trip?.onRoute?.({ road: allRoad, m: totalM, s: totalS, legs: results[0]?.data?.legs || [], fromMe: Boolean(startFromMe) });
    if (totalM > 0) {
      if(trip&&!allRoad){
        const m=ordered.reduce((sum,g)=>sum+g.pts.slice(1).reduce((n,p,i)=>n+kmDist(g.pts[i],p)*1000,0),0);
        setRouteMeta(m?kmText(m)+' по прямой':'',true);
        return;
      }
      const suffix = allRoad ? '' : ' · по прямой';
      setRouteMeta(kmText(totalM) + ' · ' + durText(totalS) + suffix, !allRoad);
    } else {
      setRouteMeta('');
    }
  }

  // A persistent MapLibre padding for the open card can make the next fitBounds
  // impossible on short phone screens. Use Unit Calc's temporary pixel offset.
  function tripOffset(card=false,offset=[0,0]){
    const p=padBox(card);
    return [(p.left-p.right)/2-offset[0],(p.top-p.bottom)/2-offset[1]];
  }
  function fit(ms = 320) {
    if (fallback) return fallback.fit(ms);
    if (!map) return;
    const pts = pinList.map(p => p.pt);
    if ((trip || getCaps().isPureCourier) && mePos) pts.push(mePos);
    if (!pts.length) {
      if(trip){map.stop();return}
      map.easeTo({ center: ORIGIN, zoom: 9.5, duration: motionMs(ms) });
      return;
    }
    if (pts.length === 1) {
      const opts={center:pts[0],zoom:13.5,duration:motionMs(ms)};
      if(trip)map.easeTo({...opts,offset:tripOffset()});
      else map.flyTo({...opts,padding:padBox(false)});
      return;
    }
    const b = new maplibregl.LngLatBounds(pts[0], pts[0]);
    for (let i = 1; i < pts.length; i++) b.extend(pts[i]);
    map.fitBounds(b, { padding: padBox(false), maxZoom: 14.5, duration: motionMs(ms),
      ...(trip?{linear:true}:{}) });
  }

  function focus(id, fromList = false) {
    currentId = id || null;
    if (fallback) return fallback.focus(id, fromList);
    if (!map) return;
    syncMarkers();
    drawRoutes();
    if (!id) return;
    const entry = markers.get(id);
    if (!entry) return;
    if(trip){
      map.flyTo({center:entry.row.pt,offset:tripOffset(true,entry.row.offset),
        zoom:Math.max(map.getZoom(),15.2),curve:1.42,duration:motionMs(820),
        easing:t=>1-(1-t)**3,essential:true});
      return;
    }
    const targetZoom = fromList ? Math.max(map.getZoom(), 13.6) : Math.max(map.getZoom(), 11.5);
    map.flyTo({
      center: entry.row.pt,
      zoom: targetZoom,
      padding: padBox(true),
      duration: motionMs(fromList ? 420 : 280),
      essential: true,
    });
  }

  function zoom(delta) {
    if (fallback) return fallback.zoom(delta);
    if (!map) return;
    map.easeTo({ zoom: map.getZoom() + delta, duration: motionMs(200) });
  }

  function update(list) {
    pinList = list.slice();
    if (fallback) return fallback.update(pinList);
    if (!map) return;
    syncMarkers();
    drawRoutes();
    const sig = pinList.map(p => p.id + ':' + p.pt[0].toFixed(4) + ',' + p.pt[1].toFixed(4)).join('|');
    if (sig !== lastFitSig) {
      lastFitSig = sig;
      fit(lastFitSig ? 260 : 0);
    }
  }

  async function setTheme() {
    if (fallback) return fallback.setTheme();
    const next = styleName();
    if (!map || next === activeStyle) return;
    activeStyle = next;
    try {
      const style = await fetchMapStyle(next);
      if (disposed || !map) return;
      map.setStyle(style, { diff: false });
    } catch {}
  }

  function flyToMe() {
    if (!mePos) return;
    if (fallback) return fallback.setMe?.();
    if (!map) return;
    syncMe();
    if(trip){map.easeTo({center:mePos,zoom:Math.max(map.getZoom(),14),offset:tripOffset(),duration:motionMs(480)});return}
    map.flyTo({ center: mePos, zoom: Math.max(map.getZoom(), 13.5), padding: padBox(false), duration: motionMs(420) });
  }

  // Bootstrap MapLibre GL asynchronously; fall back cleanly to offline canvas if CDN/tiles/WebGL fail
  (async () => {
    try {
      await loadMapLibre();
      if (disposed) return;
      activeStyle = styleName();
      const style = await fetchMapStyle(activeStyle);
      if (disposed) return;
      map = new maplibregl.Map({
        container,
        style,
        center: ORIGIN,
        zoom: trip?8.5:9.2,
        attributionControl: false,
        dragRotate: false,
        pitchWithRotate: false,
        touchPitch: false,
        maxPitch: 0,
        fadeDuration: trip?150:120,
      });
      if (!trip) { window.__almalyGeneralMap = map; window.dispatchEvent(new CustomEvent('almaly-map-ready')); }
      map.touchZoomRotate.disableRotation();
      map.keyboard.disableRotation();
      map.on('style.load', () => {
        if (disposed) return;
        ensureLayers();
        syncMe();
        drawRoutes();
      });
      map.on('click', ev => {
        if (!ev.originalEvent.target.closest('.zpin,.mp-w,a,button')) {
          if(trip)trip.close();else choose(null);
        }
      });
      map.on('error', () => {
        // Ignore transient tile errors once map is loaded
      });
      map.once('load', () => {
        if (disposed) return;
        ensureLayers();
        syncMarkers();
        syncMe();
        drawRoutes();
        if (pinList.length) {
          lastFitSig = pinList.map(p => p.id + ':' + p.pt[0].toFixed(4) + ',' + p.pt[1].toFixed(4)).join('|');
          fit(0);
        }
        if (currentId) focus(currentId, true);
      });
    } catch {
      if (disposed) return;
      fallback = buildOfflineMap(host,null,trip);
      fallback.update(pinList);
      if (currentId) fallback.focus(currentId, true);
    }
  })();

  // Watch data-theme changes on <html> so toggling light/dark swaps OpenFreeMap style cleanly
  const themeObs = new MutationObserver(() => { setTheme(); });
  themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  // Keyboard shortcuts when container is focused
  host.tabIndex = 0;
  host.setAttribute('aria-label', 'Карта рейсов. Стрелки перемещают карту, плюс и минус меняют масштаб. Home показывает все адреса.');
  host.onkeydown = e => {
    if (e.altKey || e.ctrlKey || e.metaKey || (trip && e.key === 'Escape')) return;
    if (['+', '=', '-'].includes(e.key)) { zoom(e.key === '-' ? -0.75 : 0.75); e.preventDefault(); }
    else if (e.key === 'Home') { if(trip)trip.close();else choose(null); fit(260); e.preventDefault(); }
    else if (e.key === 'Escape') { if(trip)trip.close();else choose(null); e.preventDefault(); }
  };

  return {
    update,
    focus,
    fit,
    zoom,
    setTheme,
    resize(){if(fallback)fallback.resize();else map?.resize()},
    setMe: flyToMe,
    drawRoutes,
    dispose() {
      disposed = true;
      themeObs.disconnect();
      if (fallback) { fallback.dispose(); fallback = null; }
      for (const entry of markers.values()) entry.marker.remove();
      markers.clear();
      if (meMarker) { meMarker.remove(); meMarker = null; }
      if (!trip && window.__almalyGeneralMap === map) window.__almalyGeneralMap = null;
      if (map) { try { map.remove(); } catch {} map = null; }
    },
  };
}

// Use the original map renderer, streets and camera. Only the courier owns the filtered stop order.
window.createCourierAtlas = ({offline, close, padding, origin, mode, onRoute, autoRoad}) => {
  pane.insertAdjacentHTML('afterbegin', groundLive);
  const host=by('atMapHost');
  mePos=origin;meAcc=0;allowRoad024=Boolean(autoRoad&&!offline);
  const trip={close,padding,offline:()=>mode(true),onRoute};
  const engine=offline?buildOfflineMap(host,null,trip):buildLiveMap(trip);
  let rows=[],signature=null,selected=null;
  function direct(){
    const pts=(mePos?[mePos]:[]).concat(rows.filter(r=>!r.preview).map(r=>r.pt));
    const legs=pts.slice(1).map((p,i)=>kmDist(pts[i],p)*1000);
    const metres=legs.reduce((n,v)=>n+v,0);
    setRouteMeta(metres>0?kmText(metres)+' по прямой':'',true);
    onRoute?.({road:false,m:metres,s:0,legs,fromMe:Boolean(mePos)});
  }
  return {
    update(list){
      const sig=JSON.stringify([mePos,list]);
      if(signature===sig)return;
      signature=sig;
      rows=list;
      direct();
      engine.update(list);
      selected=null;
    },
    roads(on){
      allowRoad024=on;
      engine.drawRoutes?.();
    },
    position(pt,accuracy){
      mePos=pt;meAcc=accuracy||0;
    },
    theme:()=>engine.setTheme(),
    locate:()=>engine.setMe(),
    resize(id){
      engine.resize();
      if(id)engine.focus(id,true);else engine.fit(0);
    },
    fit:()=>engine.fit(520),
    focus(id,move){if(selected===id)return;selected=id;engine.focus(id,move)},
    dispose(){
      engine.dispose();
      mePos=null;meAcc=0;allowRoad024=false;
      ROAD.clear();
    }
  };
};
if (document.documentElement.hasAttribute('data-cs-sample')) return;

// The private order viewer never sends stop coordinates to a third party.
if (document.documentElement.hasAttribute('data-orders-readonly')) {
  window.companyOfflineMap = buildOfflineMap;
  return;
}

let atlas = null;
let all = [], shown = [], selection = null;
window.companyRouteSelection = ids => {
  selection = new Set(ids);
  if (atlas) {
    by('atControls').querySelectorAll('input,select').forEach(el => (el.value = ''));
    refresh();
  }
};

const searchText = value => String(value || '').toLowerCase().replace(/ё/g, 'е').replace(/[^а-яa-z0-9]+/g, ' ').trim();
function sourceName(channel) {
  if (!channel) return '';
  if (/яндекс|yandex|^ym(?:_|$)/i.test(channel)) return 'Яндекс Маркет';
  return typeof channelLabel === 'function' ? channelLabel(channel) : channel;
}

// Действующий заказ: ещё в работе, сборке или доставке. Завершённые, вручённые,
// отменённые и возвраты уходят в архив. Подпись статуса на карте для этого не годится:
// у заказов площадок она заменяется статусом источника («Доставлен»), а у заказов без
// рейса всегда «Нет рейса», поэтому смотрим на состояние рейса и заказа.
const ARCHIVE_SHIP = new Set(['delivered', 'cancelled', 'returned', 'closed']);
const ARCHIVE_TEXT = /^\s*(доставлен|вруч[её]н.*|отмен[её]н|отмена|заверш[её]н|возвращ[её]н|возврат|частичный возврат|done|cancel|cancelled|delivered|returned|closed)\s*$/i;
function isArchived(s, o, boardRow) {
  if (o && (o.state === 'closed' || o.state === 'cancelled')) return true;
  if (ARCHIVE_SHIP.has(s.state)) return true;
  if (boardRow) {
    if (boardRow.active === false) return true;
    if (boardRow.courier026?.stage === 'delivered') return true;
  }
  if (o?.external && ARCHIVE_TEXT.test(String(o.rawStatus || o.sourceStatus || ''))) return true;
  return false;
}
const channelTitle = c => c === 'Дилер' ? 'Дилеры' : c === 'Заявки' ? 'Портал' : c;

function setRouteMeta(text, isEst = false) {
  const el = by('atRouteMeta');
  if (!el) return;
  el.textContent = text || '';
  el.hidden = !text;
  el.classList.toggle('is-est', Boolean(isEst));
}

function rows() {
  const external = window.external020?.() || {};
  const orders = new Map([...state.orders, ...(external.orders || [])].map(o => [o.id, o]));
  const runs = [...state.rawShipments, ...(external.shipments || [])];
  const staff = new Map(state.staff.map(s => [s.id, s.display_name]));
  // The delivery sheet has names only. Merge a filter with a CRM courier
  // solely when the name matches a single member of staff.
  const named = new Map();
  for (const [id, name] of staff) if (name) named.set(name, named.has(name) ? null : id);
  function courierId(s) {
    if (s.method === 'pickup' || s.method === 'carrier') return s.method;
    if (staff.has(s.courier_id)) return s.courier_id;
    const name = String(s.courierName || '').trim();
    return named.get(name) || s.courier_id || name || 'none';
  }
  const drivers = [...new Set(runs.map(courierId).filter(id => id !== 'none'))].sort();
  const boardRows = new Map((state.me?.board?.rows || []).map(r => [String(r.id), r]));
  return runs.map(s => {
    const o = orders.get(s.order_id);
    const addr = s.address || (o?.partial ? '' : o?.address) || 'Без адреса';
    const courier = courierId(s);
    const driver = s.method === 'pickup' ? 'Самовывоз' : s.method === 'carrier' ? 'ТК' :
      staff.get(courier) || s.courierName || (s.courier_id ? 'Курьер' : 'Без курьера');
    const cb = s.number_1c || o?.cb || (o ? '№ ' + o.number : 'Рейс ' + s.id.slice(0, 6));
    const pt = [Number(s.lng), Number(s.lat)];
    const valid = String(s.lng ?? '').trim() && String(s.lat ?? '').trim() && Number.isFinite(pt[0]) &&
      Number.isFinite(pt[1]) && Math.abs(pt[0]) <= 180 && Math.abs(pt[1]) <= 85 && (pt[0] !== 0 || pt[1] !== 0);
    const client = o?.client || s.recipient || '';
    const channel = sourceName(o?.channel);
    const sourceStatus = o?.external && o.sourceStatus;
    const status = o?.state === 'cancelled' ? 'cancelled' : s.state;
    const driverIdx = drivers.indexOf(courier);
    const boardRow = String(s.id).startsWith('ext-') ? boardRows.get(String(s.id).slice(4)) : null;
    const looseOzon = Boolean(boardRow && boardRow.channel === 'Ozon' && boardRow.active && !boardRow.fbs && boardRow.has_courier === false && boardRow.has_cb === false);
    return {
      done: isArchived(s, o, boardRow),
      id: s.id,
      order: s.order_id,
      number: o?.number && cb !== '№ ' + o.number ? o.number : '',
      cb: looseOzon ? 'Без ЦБ' : cb,
      addr,
      courier,
      driver: looseOzon ? 'Без курьера' : driver,
      client,
      pt: valid ? pt : null,
      channel,
      date: s.scheduled_on || 'none',
      time: s.delivery_window || '',
      status: looseOzon ? 'planned' : s.marketOnly ? 'no_trip' : sourceStatus && sourceStatus !== statusLabel(status) ? sourceStatus : status,
      marketStatus: s.marketOnly ? sourceStatus : '',
      color: driverIdx >= 0 ? colors[driverIdx % colors.length] : '#64748b',
      search: searchText([addr, client, s.recipient, cb, o?.number, s.phone || o?.phone, driver, channel, o?.itemsSummary].join(' ')),
    };
  });
}

function select(row) {
  if (!row) return;
  if (row.order?.startsWith('ext-')) return window.openFeedOrder020(row.order);
  if (getCaps().isPureCourier) {
    switchTab('courier');
    AlmalyViews.selectShipment(row.id);
  } else {
    window.companyOpenOrder(row.order);
  }
}

function choose(row, move = true) {
  const card = by('atCard');
  if (!card) return;
  card.hidden = !row;
  pane.classList.toggle('at-has-card', Boolean(row));
  pane.querySelectorAll('[data-focus]').forEach(b => (b.ariaPressed = String(b.dataset.focus === row?.id)));
  atlas?.focus(row?.id, move);
  if (!row) { card.replaceChildren(); return; }

  const stopIdx = shown.findIndex(r => r.id === row.id);
  const stopLabel = stopIdx >= 0 ? String(stopIdx + 1) : '–';
  const chBadge = row.channel ? '<span class="at-badge ch">' + esc(row.channel) + '</span>' : '';
  const noGpsBadge = !row.pt ? '<span class="at-nogps-tag">Без координат</span>' : '';
  const metaParts = [row.cb, row.number, row.client, row.marketStatus || row.driver,
    dayLabel(row.date), row.time || 'Без окна'].filter(Boolean);

  card.innerHTML =
    '<div class="at-card-head">' +
      '<div class="at-card-badges">' +
        '<span class="at-card-num" style="--pin:' + row.color + '">' + stopLabel + '</span>' +
        chBadge +
        '<span class="at-badge">' + esc(statusLabel(row.status)) + '</span>' +
        noGpsBadge +
      '</div>' +
      '<div class="at-card-addr">' + esc(row.addr) + '</div>' +
      '<div class="at-card-meta">' + esc(metaParts.join(' · ')) + '</div>' +
    '</div>' +
    '<div class="at-card-acts">' +
      '<button type="button" class="btn pri sm">' + (getCaps().isPureCourier && !row.order?.startsWith('ext-') ? 'К рейсу' : 'Подробнее') + ' →</button>' +
      '<a class="at-nav" href="' + esc(yandexMapsUrl(row)) + '" target="_blank" rel="noopener">Яндекс Карты</a>' +
      '<a class="at-nav" href="' + esc(yandexNaviUrl(row)) + '">Навигатор</a>' +
    '</div>' +
    '<button type="button" class="at-close" aria-label="Закрыть карточку">×</button>';

  card.querySelector('.btn').onclick = () => select(row);
  card.querySelector('.at-close').onclick = () => choose(null);
}

function locateMe(fly = true) {
  if (!navigator.geolocation) {
    if (fly && typeof showToast === 'function') showToast('Геопозиция недоступна в этом браузере');
    return;
  }
  const btn = by('atLocate');
  btn?.classList.add('is-active');
  navigator.geolocation.getCurrentPosition(
    pos => {
      mePos = [pos.coords.longitude, pos.coords.latitude];
      meAcc = pos.coords.accuracy || 0;
      atlas?.setMe();
      atlas?.drawRoutes();
    },
    () => {
      btn?.classList.remove('is-active');
      if (fly && typeof showToast === 'function') showToast('Нет доступа к геопозиции');
    },
    { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 }
  );
}

function filterState() {
  const terms = searchText(by('atFind')?.value).split(' ').filter(Boolean);
  const accept = (field, v) => !by(field)?.value || by(field).value === v;
  const mode = by('atState')?.value || '';
  const scope = selection ? all.filter(r => selection.has(r.id)) : all;
  const base = scope.filter(r => accept('atDriver', r.courier) && accept('atDay', r.date) && terms.every(t => r.search.includes(t)));
  const inMode = r => mode === 'active' ? !r.done : mode === 'archive' ? r.done : !mode || r.status === mode;
  const byMode = base.filter(inMode);
  const matches = byMode.filter(r => accept('atChannel', r.channel));
  return { scope, base, byMode, matches, mode };
}

function syncPanel(f) {
  const mode = f.mode;
  pane.querySelectorAll('[data-mode]').forEach(b => {
    const on = b.dataset.mode === (mode === 'active' ? 'active' : mode === 'archive' ? 'archive' : mode === '' ? 'all' : '');
    b.setAttribute('aria-pressed', String(on));
  });
  const counts = new Map();
  for (const r of f.byMode) if (r.channel) counts.set(r.channel, (counts.get(r.channel) || 0) + 1);
  const current = by('atChannel')?.value || '';
  if (current && !counts.has(current)) counts.set(current, 0);
  const box = by('atChannels');
  if (box) {
    const chip = (value, label, n) => '<button type="button" class="at-chip" data-channel="' + esc(value) + '" aria-pressed="' +
      String(current === value) + '"><span>' + esc(label) + '</span><b>' + n + '</b></button>';
    box.innerHTML = chip('', 'Все каналы', f.byMode.length) +
      [...counts].sort((a, b) => channelTitle(a[0]).localeCompare(channelTitle(b[0]), 'ru'))
        .map(([c, n]) => chip(c, channelTitle(c), n)).join('');
  }
  const sel = by('atChannel');
  if (sel) {
    const want = ['', ...counts.keys()].join('\u0000');
    const have = [...sel.options].map(o => o.value).join('\u0000');
    if (want !== have) {
      sel.innerHTML = '<option value="">Все каналы</option>' + [...counts.keys()].sort((a, b) => a.localeCompare(b, 'ru'))
        .map(c => '<option value="' + esc(c) + '">' + esc(c) + '</option>').join('');
    }
    sel.value = current;
  }
  const changed = (mode !== 'active' ? 1 : 0) + ['atChannel', 'atDriver', 'atDay'].filter(id => by(id)?.value).length +
    (searchText(by('atFind')?.value) ? 1 : 0);
  const badge = by('atFilterBadge');
  if (badge) {
    badge.textContent = String(changed);
    badge.hidden = !changed;
  }
  by('atToggle')?.setAttribute('aria-label', changed ? 'Фильтры, изменено: ' + changed : 'Фильтры');
}

function refresh() {
  const f = filterState();
  const { scope, matches } = f;
  shown = matches.filter(r => r.pt);
  const missing = matches.filter(r => !r.pt);
  atlas?.update(shown);
  choose(null);
  syncPanel(f);
  const modeName = f.mode === 'active' ? 'действующих' : f.mode === 'archive' ? 'в архиве' : 'всего';
  by('atCount').textContent =
    'На карте ' + shown.length + ' из ' + matches.length + ' ' + modeName + (selection ? ' · из доставки' : '') + (missing.length ? ' · без GPS ' + missing.length : '');
  by('atList').innerHTML = matches.length
    ? [...shown, ...missing]
        .map((r, i) => {
          const hasGps = Boolean(r.pt);
          const num = hasGps ? String(i + 1) : '–';
          const tag = hasGps ? '' : '<span class="at-nogps-tag">Без координат</span>';
          const sub = [r.cb, r.status === 'no_trip' ? 'Нет рейса' : r.driver, r.channel,
            dayLabel(r.date), r.time || r.marketStatus || statusLabel(r.status)].filter(Boolean).join(' · ');
          return (
            '<button type="button" data-focus="' + esc(r.id) + '" style="--pin:' + r.color + '">' +
              '<i class="' + (hasGps ? '' : 'no-gps') + '">' + num + '</i>' +
              '<span><b>' + esc(r.addr) + tag + '</b><small>' + esc(sub) + '</small></span>' +
            '</button>'
          );
        })
        .join('')
    : '<p>' + (f.mode === 'active' ? 'Действующих заказов по фильтру нет' : 'Рейсов по фильтру нет') + '</p>';
}

function reset() {
  selection = null;
  by('atControls')?.querySelectorAll('input,select').forEach(el => (el.value = ''));
  by('atState').value='active';
  refresh();
  atlas?.fit(260);
}

function options(field, label = x => x) {
  const labels = new Map(all.map(r => [r[field], label(r[field], r)]));
  return Array.from(labels)
    .sort()
    .filter(([key]) => key)
    .map(([key, name]) => '<option value="' + esc(key) + '">' + esc(name) + '</option>')
    .join('');
}

// Replace the web shell's map pre-loader as well as its renderer.
ensureOpenFreeMap = () => { loadMapLibre().catch(() => {}); };

window.companyDisposeMap = () => {
  selection = null;
  if (!atlas) return;
  atlas.dispose();
  atlas = null;
  shown = [];
  all = [];
  pane.classList.remove('at-has-card');
  allowRoad024=false;
  pane.replaceChildren();
  pane.onclick = null;
};

renderMap = () => {
  if (state.tab !== 'map' || !getCaps().canSeeMap) return;
  if (getCaps().isPureCourier && window.courierApp) return window.courierApp.render(true);
  const fresh = rows(), theme = document.documentElement.dataset.theme;
  if (atlas && (!state.mapCourier || state.mapCourier === 'all') && JSON.stringify(fresh) === JSON.stringify(all)) {
    if (pane.dataset.palette !== theme) {
      pane.dataset.palette = theme;
      atlas.setTheme();
    }
    return;
  }
  pane.dataset.palette = theme;
  const restore = atlas ? [...by('atControls').querySelectorAll('select,input')].map(el => [el.id, el.value]) : [];
  const keep = selection, keepRoad=allowRoad024;
  window.companyDisposeMap();
  selection = keep;allowRoad024=keepRoad;
  all = fresh;

  const isCourier = getCaps().isPureCourier;
  pane.innerHTML =
    groundLive +
    '<section class="at-ctrl" id="atControls">' +
      '<div class="at-glass at-bar">' +
        '<button type="button" aria-label="Назад" id="atBack">←</button>' +
        '<input type="search" id="atFind" placeholder="Адрес, заказ, клиент, ЦБ" aria-label="Поиск рейса">' +
        '<button type="button" id="atToggle" aria-expanded="false">Фильтры<span class="at-filter-badge" id="atFilterBadge" hidden></span></button>' +
      '</div>' +
      '<div class="at-glass at-box">' +
        '<button type="button" class="at-handle" id="atSheetHandle" aria-label="Раскрыть или свернуть список остановок"><i></i></button>' +
        '<div class="at-info">' +
          '<div class="at-info-meta"><strong id="atCount"></strong><span class="at-pill" id="atRouteMeta" hidden></span></div>' +
          '<button type="button" id="atReset">Сбросить</button>' +
        '</div>' +
        '<div id="atFilters">' +
          '<div class="at-modes" role="group" aria-label="Какие заказы показывать">' +
            '<button type="button" data-mode="active" aria-pressed="true">Действующие</button>' +
            '<button type="button" data-mode="all" aria-pressed="false">Все</button>' +
            '<button type="button" data-mode="archive" aria-pressed="false" title="Архив / завершённые">Архив / завершённые</button>' +
          '</div>' +
          '<div class="at-filter-title">Канал продаж</div>' +
          '<div class="at-channels" id="atChannels" role="group" aria-label="Канал продаж"></div>' +
          '<select id="atChannel" class="at-native-channel" aria-label="Канал" tabindex="-1"><option value="">Все каналы</option>' + options('channel') + '</select>' +
          '<div class="at-filter-title">Этап и курьер</div>' +
          '<div class="at-selects">' +
            '<select id="atState" aria-label="Статус"><option value="active">Действующие</option><option value="">Все статусы</option><option value="archive">Архив / завершённые</option>' + options('status', statusLabel) + '</select>' +
            '<select id="atDriver" aria-label="Курьер" ' + (isCourier ? 'hidden' : '') + '><option value="">Все курьеры</option>' + options('courier', (_, r) => r.driver) + '</select>' +
            '<select id="atDay" aria-label="Дата"><option value="">Все даты</option>' + options('date', dayLabel) + '</select>' +
          '</div>' +
        '</div>' +
        '<button type="button" class="btn sm" id="atRoad024">Маршрут по дорогам</button>' +
        '<div id="atList"></div>' +
      '</div>' +
    '</section>' +
    '<div class="at-glass at-zoom">' +
      '<button type="button" aria-label="Увеличить" id="atPlus">+</button>' +
      '<button type="button" id="atMinus" aria-label="Уменьшить">−</button>' +
      '<button type="button" aria-label="Все точки" title="Показать все точки по фильтру" id="atFit">◎</button>' +
      '<button type="button" aria-label="Моё местоположение" title="Моё местоположение" id="atLocate"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2v4m0 12v4M2 12h4m12 0h4"/></svg></button>' +
      '<button type="button" id="atHelp" aria-label="Как управлять картой" title="Управление картой">?</button>' +
    '</div>' +
    '<section class="at-glass" id="atCard" hidden></section>';

  if(selection) by('atState').value='';
  restore.forEach(([key, v]) => { const el = by(key); if (el) el.value = v; });
  const road=by('atRoad024');
  const label=()=>{road.textContent=allowRoad024?'Отключить дорожный маршрут':'Маршрут по дорогам'};
  label();
  road.onclick=()=>{
    if(!allowRoad024&&!confirm('Передавать координаты точек маршрута сервису OSRM без имён и телефонов, пока открыта карта?'))return;
    allowRoad024=!allowRoad024;
    label();atlas?.drawRoutes?.();
  };
  if (state.mapCourier && state.mapCourier !== 'all') {
    const driver = by('atDriver');
    if (driver && ![...driver.options].some(o => o.value === state.mapCourier)) {
      driver.add(new Option(state.staff.find(s => s.id === state.mapCourier)?.display_name || 'Выбранный курьер', state.mapCourier));
    }
    if (driver) driver.value = state.mapCourier;
    state.mapCourier = 'all';
  }

  by('atHelp').onclick = () => window.companyHelp?.();
  by('atBack').onclick = () => window.companyBack();

  const expand = on => {
    by('atControls').classList.toggle('expanded', on);
    by('atControls').classList.remove('sheet-collapsed');
    by('atToggle').ariaExpanded = String(on);
    by('atToggle').textContent = on ? 'Свернуть' : 'Фильтры';
    if (!on) by('atToggle').insertAdjacentHTML('beforeend', '<span class="at-filter-badge" id="atFilterBadge" hidden></span>');
    if (!on && atlas) syncPanel(filterState());
  };
  expand(window.innerWidth > 850);
  atlas = buildLiveMap();

  by('atToggle').onclick = () => {
    expand(!by('atControls').classList.contains('expanded'));
    if (!by('atCard').hidden) choose(null);
  };
  by('atSheetHandle').onclick = () => {
    const ctrl = by('atControls');
    if (ctrl.classList.contains('expanded')) {
      expand(false);
    } else if (ctrl.classList.contains('sheet-collapsed')) {
      ctrl.classList.remove('sheet-collapsed');
    } else {
      expand(true);
    }
  };

  by('atPlus').onclick = () => atlas?.zoom(0.85);
  by('atMinus').onclick = () => atlas?.zoom(-0.85);
  by('atFit').onclick = () => { atlas?.fit(300); choose(null); };
  by('atLocate').onclick = () => locateMe(true);
  by('atReset').onclick = reset;
  by('atFind').oninput = () => { refresh(); expand(true); };
  pane.querySelectorAll('select').forEach(el => (el.onchange = refresh));
  by('atFilters').onclick = e => {
    const modeBtn = e.target.closest('[data-mode]');
    if (modeBtn) {
      by('atState').value = modeBtn.dataset.mode === 'all' ? '' : modeBtn.dataset.mode;
      refresh();
      return;
    }
    const chip = e.target.closest('[data-channel]');
    if (chip) {
      by('atChannel').value = chip.dataset.channel;
      refresh();
    }
  };
  by('atChannel').onchange = refresh;

  pane.onclick = e => {
    const target = e.target.closest('[data-pin],[data-focus]');
    if (!target) return;
    const key = target.dataset;
    if (window.innerWidth <= 850) expand(false);
    choose(all.find(r => r.id === (key.focus || key.pin)), Boolean(key.focus));
  };

  refresh();
};

flyToOrder = (id, openDrawer = false) => {
  if (getCaps().isPureCourier && window.courierApp) return window.courierApp.locate(id);
  const row = all.find(r => r.id === id || r.order === id);
  if (!row) return showToast('У заказа ещё нет рейса');
  if (!shown.includes(row)) reset();
  // A finished order is hidden by the default «Действующие» filter: show the archive for it.
  if (!shown.includes(row) && row.done) {
    by('atState').value = 'archive';
    refresh();
  }
  if (!shown.includes(row)) {
    by('atState').value = '';
    refresh();
  }
  choose(row, true);
  if (openDrawer) select(row);
};
})();
