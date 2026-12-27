/* company_dispatch.py supplies the manager's templates, date grouping,
   archive controls and search. No storage, external calls or delivery writes. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const channel = raw => {
    const s = String(raw || '');
    if (/яндекс|yandex|^ym(?:_|$)/i.test(s)) return 'Яндекс Маркет';
    if (/ozon|озон/i.test(s)) return 'Ozon';
    if (/avito|авито/i.test(s)) return 'Авито';
    if (/dealer|дилер/i.test(s)) return 'Дилеры';
    if (/showroom|шоурум/i.test(s)) return 'Шоурум';
    if (/manual|обычн/i.test(s)) return 'Обычные';
    return s || 'Прочие';
  };
  const labels = {
    delivered:'Доставлен', in_transit:'В пути', assigned:'Назначен', ready:'Готов к выезду',
    cancelled:'Отменён', partial:'Частично', failed:'Не доставлен', new:'Нужен рейс',
    unassigned:'Без курьера', planned:'Запланирован', issue:'Проблема на складе',
    transfer:'Запрос передачи', closed:'Завершён',
  };
  const warehouseState = {new:'Ждёт сборки', accepted:'Принято', picking:'В сборке',
    packed:'Собрано', issue:'Проблема', shipped:'Отгружено'};
  let tab = 'today', store = 'all', rows = [], showPayment = false, mapCollapsed = false, selectedMapIdx = -1;
  const tabs = {today:'Сегодня', upcoming:'Новые / Впереди', archive:'Архив', any:'Все даты'};
  const STORES = [
    ['all', 'Все'],
    ['almaly_ozon', 'Алмалы Ozon'],
    ['remi_ozon', 'Рэми Ozon'],
    ['ym', 'Яндекс Маркет'],
    ['dealers', 'Дилеры'],
    ['other', 'Авито / Сборка'],
  ];
  function storeOf(r) {
    if (r.source === 'Яндекс Маркет') return 'ym';
    if (r.source === 'Дилеры') return 'dealers';
    if (r.source === 'Ozon') {
      const hint = [r.feed?.shop, r.feed?.store, r.feed?.cabinet, r.feed?.account, r.feed?.source, r.order?.channel].filter(Boolean).join(' ');
      return /remi|рэми/i.test(hint) ? 'remi_ozon' : 'almaly_ozon';
    }
    return 'other';
  }
  function ozonState(r) {
    if (r.source !== 'Ozon') return '';
    return String(r.feed?.ozonStatus || r.feed?.market || '').trim().toLowerCase();
  }
  function isCourierDone(r) {
    return Boolean(r.feed?.courierDelivered || r.feed?.courier026?.stage === 'delivered' || r.state === 'delivered');
  }
  function isWaitingOzon(r) {
    if (r.source !== 'Ozon') return false;
    const oz = ozonState(r);
    if (oz === 'delivered' || oz === 'cancelled') return false;
    return isCourierDone(r);
  }
  function isOzonClosed(r) {
    return r.source === 'Ozon' && ozonState(r) === 'delivered';
  }
  function ozonSellerUrl(r) {
    const q = String(r.order?.number || r.delivery?.cb || '').trim();
    return 'https://seller.ozon.ru/app/postings/rfbs' + (q ? '?search=' + encodeURIComponent(q) : '');
  }
  function pointOf(run, feed) {
    const raw = feed?.pt || run?.pt;
    if (Array.isArray(raw) && raw.length === 2) {
      const x = Number(raw[0]), y = Number(raw[1]);
      if (Number.isFinite(x) && Number.isFinite(y) && (x || y)) return [x, y];
    }
    const lng = Number(run?.lng ?? feed?.lng), lat = Number(run?.lat ?? feed?.lat);
    if (Number.isFinite(lng) && Number.isFinite(lat) && (lng || lat)) return [lng, lat];
    return null;
  }
  function projectPt([lng, lat]) {
    const minLng = 37.08, maxLng = 38.18, minLat = 55.44, maxLat = 56.04;
    const nx = Math.max(0.06, Math.min(0.94, (lng - minLng) / (maxLng - minLng)));
    const ny = Math.max(0.18, Math.min(0.84, 1 - (lat - minLat) / (maxLat - minLat)));
    return [Math.round(nx * 760), Math.round(ny * 240)];
  }
  const plural = new Intl.PluralRules('ru');
  function counts(data) {
    const orders = new Set(data.map(([,i])=>rows[i].order.id)).size;
    const trips = data.filter(([,i])=>rows[i].trip).length;
    const orderUnit = {one:'заказ',few:'заказа'}[plural.select(orders)] || 'заказов';
    const tripUnit = {one:'рейс',few:'рейса'}[plural.select(trips)] || 'рейсов';
    return orders+' '+orderUnit+(trips===orders && trips===data.length ? '' : ' · '+trips+' '+tripUnit);
  }
  const normalizeDriver = value => {
    const text = String(value || '').trim();
    return /^(?:не\s+назначен|без\s+курьера|[-–—])$/i.test(text) ? '' : text;
  };

  // Use one card per shipment, including separate shipments on the same order.
  // The synthetic posting number is private to the in-memory dayBuckets index.
  function adapt(order, run, staff, named, feed) {
    const name = normalizeDriver(run?.courierName);
    const id = normalizeDriver(run?.courier_id);
    const driver = staff.has(id) ? id : named.get(name) || id || name;
    const courier = run?.method === 'pickup' ? 'Самовывоз' :
      run?.method === 'carrier' ? 'Транспортная компания' :
      (driver ? staff.get(driver) || name || 'Курьер' : 'Без курьера');
    const transport = run?.method === 'courier' && driver ? driver :
      run?.method === 'pickup' || run?.method === 'carrier' ? run.method : 'none';
    const jobs = (order.picks || []).filter(j => !run?.warehouse_id || j.warehouse_id === run.warehouse_id);
    const source = channel(order.channel);
    // A marketplace address can have GPS coordinates before a courier trip exists.
    const trip = Boolean(run && !run.marketOnly);
    const otherFinal = order.external && ['closed', 'cancelled'].includes(order.state) &&
      !/^(доставлен|delivered|отмен[её]н|cancelled|cancel)$/i.test(order.rawStatus || order.sourceStatus);
    const state = otherFinal ? 'closed' : order.state === 'cancelled' ? 'cancelled' :
      order.external && order.state === 'closed' ? 'delivered' : trip ? run.state : 'new';
    const needsDriver = state === 'planned' && transport === 'none';
    const date = (run ? run.scheduled_on : order.scheduledOn) || feed?.delivery_date || '';
    const address = run?.address || (!run || !order.partial ? order.address : '') || '';
    const doc = run?.number_1c || (!order.partial ? order.cb : order.docs?.[0]?.num);
    const cb = feed?.has_cb === false || doc === order.number ? '' : String(doc || '').trim();
    const posting = {
      posting_number: run?.id || order.id, order_number: String(order.number),
      status: state === 'cancelled' ? 'cancelled' : state === 'delivered' ? 'delivered' : 'awaiting_packaging',
      customer: {name:[order.client, run?.recipient].filter(Boolean).join(' '), phone:run?.phone || order.phone},
      products: [{name:order.itemsSummary}, ...(!order.partial ? (order.items || feed?.items || []).map(item=>({
        name:item.name || item.product_name, offer_id:item.art || item.offer || item.offer_id || item.sku
      })) : [])]
    };
    const delivery = {date, cb, address, courier, packs:run?.packs_text, comment:[order.salesManager, source].filter(Boolean).join(' ')};
    const pt = pointOf(run, feed);
    const unload = String(feed?.trip024?.unload || '').trim();
    const deliveryPrice = Number(feed?.trip024?.amount || feed?.trip024?.price || run?.delivery_price || 0) || 0;
    return {posting, delivery, order, run, trip, source, transport, jobs, state, needsDriver, feed, pt, unload, deliveryPrice};
  }

  function options(el, title, values) {
    const picked = el.value;
    el.replaceChildren(new Option(title, ''));
    for (const [id, label] of values) el.add(new Option(label, id));
    if (values.has(picked)) el.value = picked;
  }

  function payment(order) {
    // Balances apply to the whole order, never to an individual split load.
    if (!showPayment || order.partial) return '';
    if (order.external) {
      return order.paymentHint ? '<span>'+e(order.paymentHint)+'</span>' : '';
    }
    if (order.hasUnpriced) return '<span class="due">Уточнить цену</span>';
    if (!(order.amount > 0) || !Number.isFinite(order.remaining)) return '';
    const paid = order.remaining === 0;
    const amount = paid ? order.amount : order.remaining;
    const label = paid ? 'Оплачено' : order.paid > 0 ? 'Остаток' : 'К оплате';
    return `<span class="${paid ? 'paid' : 'due'}">${label} · ${amount.toLocaleString('ru-RU')} ₽</span>`;
  }

  // Keep the original label on the shipment for details, search and PDF.
  // An invoice can contain hundreds of lines, including loose pieces with zero packs.
  function cargoSummary(raw) {
    const text=String(raw||'').trim();
    if (!text) return '';
    const [positions,...totals]=text.split(/\s*\|\s*/);
    const lines=positions.split(/;\s*|\n+/).filter(Boolean);
    const pieces=[];
    if (lines.length>1) pieces.push(lines.length+' поз.');
    for (const field of totals) {
      const qty=/^Всего (упаковок|паллет|штук)\s*:\s*(\d+)$/i.exec(field);
      const weight=/^Вес 1[СC]\s*:\s*([\d.,\s]+)\s*кг$/i.exec(field);
      if (qty&&+qty[2]) pieces.push(qty[2]+' '+({упаковок:'уп.',паллет:'палл.',штук:'шт.'})[qty[1].toLowerCase()]);
      if (weight) pieces.push(weight[1].trim().replace('.',',')+' кг');
    }
    if (pieces.length) return pieces.join(' · ');
    return text.length>80 ? text.slice(0,77).trimEnd()+'…' : text;
  }

  function timing(date, value, created) {
    const day = date ? date === todayIso() ? 'Сегодня' : isoToRu(date) :
      created ? 'Заказ от ' + isoToRu(created) : 'Без даты';
    const slot = String(value || '').trim();
    if (!slot) return day;
    if (/^00:00\s*[-–—]\s*(?:00:00|23:59)$/.test(slot)) return day + ' · Время не указано';
    const range = /^(\d\d\.\d\d\.\d{4}),?\s*00:00\s*[-–—]\s*(\d\d\.\d\d\.\d{4}),?\s*(?:23:59|00:00)$/.exec(slot);
    if (range) {
      const [,start,end] = range;
      return start===end ? (date && start===isoToRu(date) ? day : start) : start + ' — ' + end;
    }
    return slot.startsWith(isoToRu(date)) && date ? slot : day + ' · ' + slot;
  }

  function renderCard([, index, info]) {
    const row = rows[index];
    const {order, run, trip, delivery, jobs, state, source, needsDriver, feed} = row;
    const transfer = order.shipments?.find(s => s.id === run?.id)?.pendingTransfer;
    const marker = state !== 'planned' ? state : jobs.some(j => j.state === 'issue') ? 'issue' :
      transfer ? 'transfer' : needsDriver ? 'unassigned' : 'planned';
    const label = labels[marker] || labels.planned;
    const date = delivery.date;
    const when = timing(date,run?.delivery_window || order.delivery_window,order.created);
    const status = order.external && order.sourceStatus || label;
    const warehouse = !order.external && !trip && orderCue.order(order);
    let cue = order.cue || (warehouse?.tone==='problem' ? warehouse :
      orderCue.step(marker,status,trip && date,run?.delivery_window));
    const assembly = feed?.warehouseState || feed?.courier026?.warehouseState ||
      (jobs.length && jobs.every(j=>j.state==='packed') ? 'packed' : jobs.find(j=>j.state!=='packed')?.state);
    if (feed?.ozon_status_mismatch) cue = {tone:'problem',label:'Статусы расходятся'};
    else if (!['problem','done','quiet'].includes(cue.tone) && ['planned','new'].includes(state)) {
      if (assembly === 'packed') cue = {tone:'ready',label:'Можно забирать'};
      else if (['picking','accepted'].includes(assembly)) cue = {tone:'picking',label:'На сборке'};
      else if (assembly === 'issue') cue = {tone:'problem',label:'Проблема на складе'};
    }
    const packs = cargoSummary(delivery.packs || (!order.partial && (order.packs > 0 ? order.packs+' уп.' : order.itemsSummary)));
    const area = Number(run?.m2 ?? (order.partial ? 0 : order.m2));
    const weight = Number(run?.weight_kg ?? (order.partial ? 0 : order.weightKg));
    const cargo = [packs, area > 0 && !/м[²2]/i.test(packs) && area.toLocaleString('ru-RU')+' м²',
      weight > 0 && !/кг/i.test(packs) && weight.toLocaleString('ru-RU')+' кг']
      .filter(Boolean).map(value => `<span>${e(value)}</span>`).join('');
    const wh = [...new Set(jobs.map(j => (j.whName || j.wh || 'Склад') +
      (['ready','picking'].includes(cue.tone) ? '' : ' · ' + (warehouseState[j.state] || j.state))))].join(', ') ||
      [...new Set((feed?.items || []).map(x=>x.wh).filter(Boolean))].join(', ');
    const location = delivery.address !== '—' ? delivery.address : '';
    const parties = [order.client, run?.recipient].filter((x,i,a) => x && a.indexOf(x) === i).join(' · ');
    const item = !order.partial && (order.items?.length === 1 ? order.items[0] : feed?.items?.length === 1 ? feed.items[0] : null);
    const sku = item?.art || item?.offer || item?.offer_id || item?.sku;
    const product = item?.name || item?.product_name || sku || '';
    const mismatch = parent.deliveryMismatch037?.(feed) || '';
    const assign = parent.deliveryAction037?.(feed) || '';
    const driver = trip ? delivery.courier : 'Нет рейса';
    const waitOz = isWaitingOzon(row);
    const closedOz = isOzonClosed(row);
    const ozonBadge = waitOz
      ? `<span class="ld-ozon-badge wait">Курьер доставил — ждёт отметки в Ozon</span>`
      : closedOz
        ? `<span class="ld-ozon-badge ok">Доставлено в Ozon ✓</span>`
        : '';
    const ozonAction = waitOz
      ? `<a class="ld-ozon-btn" href="${e(ozonSellerUrl(row))}" target="_blank" rel="noopener noreferrer" data-ozon-link="1">Отметить в Ozon</a>`
      : '';
    const open = '<button type="button" class="dispatch-open">Подробнее</button>';
    return `<article class="o-card order-card st-${info.kind}${info.late ? ' late' : ''}" data-cue="${cue.tone}" data-card="${index}">
      <header class="o-card-h"><span class="channel">${ic(source==='Дилеры'?'store':'box','s')}${e(source)}</span>
        <span class="state cue-text">${e(cue.label)}</span></header>
      <div class="dispatch-number"><strong>№ ${e(order.number)}</strong><span>${e(delivery.cb || 'Без ЦБ')}</span></div>
      <div class="dispatch-recipient">${e(parties || order.salesManager || '')}</div>
      <div class="o-addr card-address">${ic('pin','s')}<span>${e(location || (run?.method === 'pickup' ? 'Самовывоз' : 'Адрес уточняется'))}</span></div>
      <div class="card-date">${ic('clock','s')}<span>${e(when)}</span></div>
      <div class="cargo">${product && !packs.includes(product) ? '<b>'+e(product)+'</b>' : ''}${cargo}</div>
      <div class="card-warehouse">${wh ? `<span>${ic('box','s')}${e(wh)}</span>` : ''}
        ${cue.label===driver ? '' : `<span class="dispatch-person">${ic('truck','s')}${e(driver)}</span>`}</div>
      <div class="order-footer">${mismatch}${ozonBadge}<div class="order-links">
        <div class="dispatch-doc">${payment(order)}${assign ? open : ''}</div>${ozonAction || assign || open}
      </div></div>
    </article>`;
  }

  function renderDashboardAndMap(allScope, today) {
    const todayActive = allScope.todayWork.length;
    const upcomingCnt = allScope.upcoming.length;
    const deliveredToday = allScope.todayDone.length;
    const waitingOzon = rows.map((r, i) => [r, i]).filter(([r]) => isWaitingOzon(r));

    const dashEl = $('dispatchDash');
    if (dashEl) {
      dashEl.innerHTML = `
        <button type="button" class="ld-kpi k-blue" data-kpi="today">
          <span class="ld-kpi-lbl">Сегодня доставить</span>
          <strong class="ld-kpi-val">${todayActive}</strong>
          <span class="ld-kpi-det">Активные рейсы курьеров</span>
        </button>
        <button type="button" class="ld-kpi k-slate" data-kpi="upcoming">
          <span class="ld-kpi-lbl">Новые / Впереди</span>
          <strong class="ld-kpi-val">${upcomingCnt}</strong>
          <span class="ld-kpi-det">Завтра и следующие дни</span>
        </button>
        <button type="button" class="ld-kpi k-green" data-kpi="archive">
          <span class="ld-kpi-lbl">Доставлено сегодня</span>
          <strong class="ld-kpi-val">${deliveredToday}</strong>
          <span class="ld-kpi-det">Отмечено курьерами</span>
        </button>
        <button type="button" class="ld-kpi k-amber" data-kpi="waiting_ozon">
          <span class="ld-kpi-lbl">Ждут отметки в Ozon</span>
          <strong class="ld-kpi-val">${waitingOzon.length}</strong>
          <span class="ld-kpi-det">${waitingOzon.length ? 'Курьер уже вручил заказ' : 'Все заказы отмечены'}</span>
        </button>`;
    }

    const noticeEl = $('dispatchOzonNotice');
    if (noticeEl) {
      if (waitingOzon.length) {
        const [first] = waitingOzon[0];
        const extra = waitingOzon.length > 1 ? ` · и ещё ${waitingOzon.length - 1}` : '';
        const cb = first.delivery.cb || ('№ ' + first.order.number);
        const addr = first.delivery.address && first.delivery.address !== '—' ? first.delivery.address : 'адрес в карточке';
        noticeEl.hidden = false;
        noticeEl.innerHTML = `
          <div class="ld-ozon-copy">
            <strong>Курьер ${e(first.delivery.courier || 'Курьер')} доставил ${e(cb)} · ${e(addr)}</strong>
            <span>Алмалы Ozon · № ${e(first.order.number)}${e(extra)} · отметьте доставку в кабинете Ozon</span>
          </div>
          <a class="ld-ozon-btn" href="${e(ozonSellerUrl(first))}" target="_blank" rel="noopener noreferrer">Отметить в Ozon</a>`;
      } else {
        noticeEl.hidden = true;
        noticeEl.innerHTML = '';
      }
    }

    const mapEl = $('dispatchMapPanel');
    if (!mapEl) return;
    const candidates = [];
    const seen = new Set();
    const pushIdx = idx => {
      if (seen.has(idx)) return;
      if (!rows[idx]?.pt) return;
      seen.add(idx);
      candidates.push(idx);
    };
    for (const [, i] of allScope.todayWork) pushIdx(i);
    for (const [, i] of waitingOzon) pushIdx(i);
    if (candidates.length < 4) {
      for (const [, i] of allScope.upcoming) { pushIdx(i); if (candidates.length >= 12) break; }
    }
    if (!candidates.length) {
      rows.forEach((r, i) => { if (candidates.length < 10) pushIdx(i); });
    }
    if (!candidates.includes(selectedMapIdx)) selectedMapIdx = candidates[0] ?? -1;

    const pinsSvg = candidates.slice(0, 14).map((idx, n) => {
      const r = rows[idx];
      const [x, y] = projectPt(r.pt);
      const sel = idx === selectedMapIdx;
      const cls = isWaitingOzon(r) ? 'pin-amber' : isCourierDone(r) ? 'pin-green' : 'pin-blue';
      const lbl = r.delivery.cb || ('№ ' + r.order.number);
      return `<g class="ld-pin ${cls}${sel ? ' sel' : ''}" data-map-pin="${idx}">
        ${sel ? `<circle class="ld-pin-ring" cx="${x}" cy="${y}" r="18"/>` : ''}
        <circle class="ld-pin-dot" cx="${x}" cy="${y}" r="${sel ? 12 : 9.5}"/>
        <text class="ld-pin-num" x="${x}" y="${y + 3.5}" text-anchor="middle">${n + 1}</text>
        <text class="ld-pin-lbl" x="${x}" y="${y - (sel ? 16 : 13)}" text-anchor="middle">${e(lbl)}</text>
      </g>`;
    }).join('');

    const selRow = selectedMapIdx >= 0 ? rows[selectedMapIdx] : null;
    const selHtml = selRow ? (() => {
      const waitOz = isWaitingOzon(selRow);
      const closedOz = isOzonClosed(selRow);
      const statusText = waitOz ? 'Ждёт отметки в Ozon' : closedOz ? 'Доставлено в Ozon ✓' : (labels[selRow.state] || selRow.state);
      const statusCls = waitOz ? 'wait' : (closedOz || selRow.state === 'delivered') ? 'ok' : 'work';
      const cb = selRow.delivery.cb || ('№ ' + selRow.order.number);
      const unloadTxt = !selRow.unload ? 'Не указана' : /^(нет|none|без разгрузки|-|—)$/i.test(selRow.unload) ? 'Без разгрузки' : selRow.unload;
      const priceTxt = selRow.deliveryPrice > 0 ? selRow.deliveryPrice.toLocaleString('ru-RU') + ' ₽' : '—';
      return `<div class="ld-sel">
        <div class="ld-sel-k">Выбранный заказ</div>
        <div class="ld-sel-h">
          <strong>${e(cb)}</strong>
          <span class="ld-sel-pill ${statusCls}">${e(statusText)}</span>
        </div>
        <div class="ld-sel-sub">${e(selRow.source)} · № ${e(selRow.order.number)}</div>
        <dl class="ld-sel-meta">
          <dt>Адрес</dt><dd>${e(selRow.delivery.address || 'Адрес уточняется')}</dd>
          <dt>Курьер</dt><dd>${e(selRow.delivery.courier || 'Без курьера')}</dd>
          <dt>Разгрузка</dt><dd>${e(unloadTxt)}</dd>
          <dt>Доставка</dt><dd>${e(priceTxt)}</dd>
        </dl>
        <div class="ld-sel-actions">
          <button type="button" class="m-btn tint sm" data-open-order="${e(selRow.order.id)}">Подробнее</button>
          ${waitOz ? `<a class="ld-ozon-btn" href="${e(ozonSellerUrl(selRow))}" target="_blank" rel="noopener noreferrer">Отметить в Ozon</a>` : ''}
        </div>
      </div>`;
    })() : `<div class="ld-sel"><div class="ld-sel-k">Карта доставок</div><p class="ld-sel-empty">Нет активных точек с координатами на выбранную дату.</p></div>`;

    mapEl.classList.toggle('collapsed', mapCollapsed);
    mapEl.innerHTML = `
      <div class="ld-map-card">
        <div class="ld-map-head">
          <strong>Карта доставок · ${candidates.length} ${candidates.length === 1 ? 'точка' : candidates.length >= 2 && candidates.length <= 4 ? 'точки' : 'точек'}</strong>
          <div class="ld-map-tools">
            <span class="ld-leg"><i class="d-blue"></i>В работе</span>
            <span class="ld-leg"><i class="d-amber"></i>Ждёт Ozon</span>
            <button type="button" class="ld-link-btn" data-map-toggle="1">${mapCollapsed ? 'Развернуть' : 'Свернуть'}</button>
            <button type="button" class="ld-link-btn" data-map-full="1">Открыть карту</button>
          </div>
        </div>
        ${mapCollapsed ? '' : `<div class="ld-map-grid">
          <div class="ld-map-canvas">
            <svg viewBox="0 0 760 240" preserveAspectRatio="xMidYMid slice" class="ld-svg" role="img" aria-label="Карта точек доставки Москвы и области">
              <rect class="ld-svg-bg" width="760" height="240"/>
              <path class="ld-svg-mkad" d="M150 132 C210 56, 300 36, 390 48 C500 62, 590 104, 600 150 C608 194, 540 222, 430 226 C310 230, 190 206, 150 168 C128 148, 128 150, 150 132 Z"/>
              <path class="ld-svg-ttk" d="M250 132 C280 94, 330 82, 385 90 C450 98, 500 124, 498 154 C496 184, 450 200, 390 200 C320 200, 262 184, 248 158 C240 142, 240 142, 250 132 Z"/>
              <path class="ld-svg-river" d="M70 104 C160 118, 230 94, 300 114 C360 132, 400 152, 455 142 C530 128, 600 152, 720 134"/>
              <text class="ld-svg-txt" x="166" y="66">МКАД</text>
              <text class="ld-svg-txt" x="318" y="114">ТТК</text>
              <text class="ld-svg-txt" x="556" y="198">Балашиха</text>
              <text class="ld-svg-txt" x="500" y="46">Мытищи</text>
              ${pinsSvg}
            </svg>
          </div>
          ${selHtml}
        </div>`}
      </div>`;
  }

  function render() {
    const query = $('find').value.trim();
    const matches = orderMatcher(query);
    const courier = $('dispatchCourier').value, source = $('dispatchSource').value;
    const condition = $('dispatchCondition').value;
    const today = todayIso();
    const deliveries = Object.create(null), items = [], closed = [];
    rows.forEach(({posting, delivery, trip, state, needsDriver, transport, source:origin}, i) => {
      if ((source && origin !== source) || (courier && transport !== courier)) return;
      if (query && !matches(delivery, posting)) return;
      if (condition==='nocb' && delivery.cb) return;
      if (condition==='other' && delivery.date===today) return;
      if (condition==='nodate' && delivery.date) return;
      // Native dayBuckets knows only delivered and cancelled. A return or
      // unspecified closure is neither, even when scheduled for today.
      if (state === 'closed') {
        closed.push([posting, i, {kind:'other', day:delivery.date}]);
        return;
      }
      if ((trip && !needsDriver) || state === 'cancelled' || state === 'delivered') {
        deliveries[posting.posting_number] = delivery;
      }
      items.push([posting, i]);
    });

    const b = dayBuckets(items, deliveries, today);
    const other = [];
    for (const item of closed) (item[2].day === today ? other : b.archive).push(item);
    // The creation date can help locate a closed order without implying a planned trip.
    for (const [,i,info] of b.archive) info.day ||= rows[i].order.created || '';
    const sections = [];
    b.today.work.sort(([,i],[,j]) => {
      const a = rows[i], c = rows[j];
      return a.delivery.date.localeCompare(c.delivery.date) ||
        String(a.run?.delivery_window || '~').localeCompare(c.run?.delivery_window || '~', 'ru', {numeric:true});
    });
    const freshList = [...b.fresh.send, ...b.fresh.nodate];
    const aheadList = Object.keys(b.upcoming).sort().flatMap(day => b.upcoming[day]);
    const todayDoneList = [...b.today.done, ...b.today.cancel, ...other];
    const archiveAll = [...todayDoneList, ...b.archive];
    const upcomingAll = [...freshList, ...aheadList];
    const todayAll = [...b.today.work, ...b.today.done.filter(([,i]) => rows[i].delivery.date === today)];
    const activeAll = [...b.today.work, ...upcomingAll];
    const anyAll = [...activeAll, ...archiveAll];

    renderDashboardAndMap({
      todayWork: b.today.work,
      todayDone: b.today.done,
      upcoming: upcomingAll,
    }, today);

    const archivePeriodList = archiveRange(archiveAll, ...archivePeriod());
    const rawByTab = {
      today: todayAll,
      upcoming: upcomingAll,
      archive: archivePeriodList,
      any: anyAll,
    };

    const activePeriodRows = rawByTab[tab] || todayAll;
    const storeCounts = {all: activePeriodRows.length, almaly_ozon: 0, remi_ozon: 0, ym: 0, dealers: 0, other: 0};
    for (const [, i] of activePeriodRows) storeCounts[storeOf(rows[i])] += 1;
    const storeTabsEl = $('storeTabs');
    if (storeTabsEl) {
      storeTabsEl.innerHTML = STORES.map(([k, lbl]) =>
        `<button type="button" role="tab" class="ld-store" data-store="${k}" aria-selected="${store === k}">${lbl}<em>${storeCounts[k]}</em></button>`
      ).join('');
    }

    const byStore = list => store === 'all' ? list : list.filter(([, i]) => storeOf(rows[i]) === store);
    const scope = {
      today: byStore(todayAll),
      upcoming: byStore(upcomingAll),
      archive: byStore(archivePeriodList),
      any: byStore(anyAll),
      active: byStore(activeAll),
    };
    const archive = scope.archive;
    const button = (key, title, count, selected) => `<button type="button" role="tab" data-otab="${key}"
      aria-selected="${selected}">${title}<em>${count}</em></button>`;
    $('otabs').innerHTML = Object.entries(tabs).map(([k, v]) => button(k, v, rawByTab[k].length, tab === k)).join('');
    $('dispatchClear').hidden = !(query || courier || source || condition || store !== 'all' || tab !== 'today');
    const applied=[courier,source,condition,store!=='all',tab!=='today'&&!(query&&tab==='any')].filter(Boolean).length;
    filters.textContent=applied?'Фильтры · '+applied:'Фильтры';
    filters.classList.toggle('has-filter',applied>0);
    const section = (cls, icon, title, data) => {
      if (!data.length) return;
      sections.push(`<section class="o-sec ${cls}"><h2 class="o-sh">${ic(icon,'s')}<span>${e(title)}</span>
        <em>${counts(data)}</em></h2><div class="o-cards">${data.map(renderCard).join('')}</div></section>`);
    };
    let toolbar = '';
    if (tab === 'any') {
      section('s-work', 'truck', 'Активные заказы', scope.active);
      section('', 'orders', 'Завершённые заказы', scope.archive);
    } else if (tab === 'today') {
      section('s-work', 'truck', 'Сегодня и просроченные', byStore(b.today.work));
      section('s-done', 'checkc', 'Доставлено сегодня', byStore(b.today.done));
      section('s-cancel', 'x', 'Отменено сегодня', byStore(b.today.cancel));
      section('', 'orders', 'Другие завершённые', byStore(other));
    } else if (tab === 'upcoming') {
      section('s-send', 'send', 'Нужно назначить доставку', byStore(b.fresh.send));
      section('s-nodate', 'cal', 'Рейсы без даты', byStore(b.fresh.nodate));
      for (const day of Object.keys(b.upcoming).sort()) section('s-day', 'cal', dayTitle(day), byStore(b.upcoming[day]));
    } else {
      toolbar = `<div class="o-arch"><div class="o-seg">${[['1','Вчера'],['7','7 дней'],['30','30 дней'],['all','Всё']]
        .map(([k,v]) => `<button type="button" data-arch="${k}" aria-pressed="${ARCH.preset===k}">${v}</button>`).join('')}</div></div>`;
      const waitingInArch = archive.filter(([, i]) => isWaitingOzon(rows[i]));
      const restInArch = archive.filter(([, i]) => !isWaitingOzon(rows[i]));
      if (waitingInArch.length) section('s-send', 'send', 'Курьер доставил — ждут отметки в Ozon', waitingInArch);
      section('', 'orders', 'Архив доставок', restInArch);
    }
    const emptyMsg = store === 'remi_ozon'
      ? `<div class="m-empty"><div class="m-empty-ic">${ic('store')}</div><b>Синхронизация кабинета Рэми Ozon пока не подключена</b>
        <p>Вкладка готова — заказы Рэми Ozon появятся здесь автоматически, как только добавим API-ключ кабинета в sync020.</p></div>`
      : `<div class="m-empty"><div class="m-empty-ic">${ic('cal')}</div><b>Доставок нет</b>
        <p>Выберите другой период или магазин.</p></div>`;
    $('orders').innerHTML = toolbar + (sections.join('') || emptyMsg);
  }

  // CRM has a plain-text comment, not an Apps Script metadata envelope.
  window.deliveryDetails = comment => ({note:comment || ''});
  window.setCompanyDispatch = ({orders = [], shipments = [], staff = [], theme, canPay = false}) => {
    showPayment = canPay === true;
    document.documentElement.dataset.theme = theme === 'dark' ? 'dark' : 'light';
    const users = new Map(staff.map(s => [s.id,s.display_name]));
    // Delivery exports use names, while CRM shipments use staff IDs. Never
    // collapse two distinct staff members sharing the same display name.
    const named = new Map();
    for (const [id, name] of users) if (name) named.set(name, named.has(name) ? null : id);
    const grouped = new Map();
    for (const s of shipments) {
      if (!grouped.has(s.order_id)) grouped.set(s.order_id, []);
      grouped.get(s.order_id).push(s);
    }
    const board = parent.deliveryRows037?.();
    rows = orders.flatMap(o => {
      const feed = o.external && board?.get(o.id);
      const runs = grouped.get(o.id) || o.shipments || [];
      if (runs.length) return runs.map(run => adapt(o,run,users,named,feed));
      return o.state === 'open' || o.external ? [adapt(o,null,users,named,feed)] : [];
    });
    options($('dispatchSource'), 'Все каналы', new Map(rows.map(r => [r.source,r.source])));
    options($('dispatchCourier'), 'Все курьеры', new Map(rows.map(r => [r.transport,r.delivery.courier])));
    render();
  };

  ARCH.preset = 'all';
  const filters=document.createElement('button');
  filters.type='button';
  filters.id='dispatchFilters';
  filters.setAttribute('aria-expanded','false');
  filters.setAttribute('aria-controls','otabs dispatchTools');
  const tools=document.querySelector('.dispatch-tools');
  tools.id='dispatchTools';
  const condition=document.createElement('select');
  condition.id='dispatchCondition';
  condition.setAttribute('aria-label','Уточнить подборку');
  options(condition,'Все условия',new Map([['nocb','Без ЦБ'],['other','Не сегодня'],['nodate','Без даты']]));
  $('dispatchCourier').after(condition);
  const done=document.createElement('button');
  done.type='button';
  done.id='dispatchDone';
  done.textContent='Готово';
  tools.append(done);
  $('searchBox').after(filters);
  filters.onclick=done.onclick=()=>{
    const open=filters.getAttribute('aria-expanded')!=='true';
    filters.setAttribute('aria-expanded',String(open));
    if(!open)filters.focus({preventScroll:true});
  };
  document.addEventListener('keydown',ev=>{
    if(ev.key==='Escape'&&filters.getAttribute('aria-expanded')==='true')filters.click();
  });
  for (const icon of document.querySelectorAll('[data-ic]')) icon.outerHTML = ic(icon.dataset.ic);
  $('searchBox').onsubmit = ev => ev.preventDefault();
  $('find').placeholder = 'ЦБ, адрес, клиент, телефон или № заказа';
  $('find').oninput = () => { tab = $('find').value.trim() ? 'any' : 'today'; render(); };
  $('dispatchSource').onchange = $('dispatchCourier').onchange = condition.onchange = render;
  $('dispatchMap').onclick = () => {
    const ids = [...$('orders').querySelectorAll('[data-card]')].map(el=>rows[+el.dataset.card].run?.id).filter(Boolean);
    parent.companyMap(ids);
  };
  $('dispatchClear').onclick = () => {
    condition.value = $('dispatchSource').value = $('dispatchCourier').value = $('find').value = '';
    ARCH.preset = 'all';
    tab = 'today';
    store = 'all';
    render();
  };
  $('dispatchDash').onclick = ev => {
    const kpi = ev.target.closest('[data-kpi]')?.dataset.kpi;
    if (!kpi) return;
    if (kpi === 'waiting_ozon') { tab = 'archive'; store = 'almaly_ozon'; }
    else { tab = kpi; store = 'all'; }
    render();
  };
  $('storeTabs').onclick = ev => {
    const s = ev.target.closest('[data-store]')?.dataset.store;
    if (!s) return;
    store = s;
    render();
  };
  $('dispatchMapPanel').onclick = ev => {
    if (ev.target.closest('[data-map-toggle]')) { mapCollapsed = !mapCollapsed; render(); return; }
    if (ev.target.closest('[data-map-full]')) {
      const ids = rows.map(r => r.run?.id).filter(Boolean);
      parent.companyMap(ids);
      return;
    }
    const openId = ev.target.closest('[data-open-order]')?.dataset.openOrder;
    if (openId) { parent.companyOpenOrder(openId); return; }
    const pin = ev.target.closest('[data-map-pin]');
    if (pin) { selectedMapIdx = Number(pin.dataset.mapPin); render(); }
  };
  $('otabs').onclick = ev => {
    const key = ev.target.closest('[data-otab]')?.dataset.otab;
    if (!key) return;
    tab = key;
    render();
    $('otabs').querySelector('[aria-selected="true"]')?.focus({preventScroll:true});
    scrollTo(0,0);
  };
  $('orders').onclick = ev => {
    if (ev.target.closest('[data-ozon-link]')) return;
    const assign=ev.target.closest('[data-db28-assign]');
    if (assign) return parent.deliveryPicker037?.(assign);
    const preset = ev.target.closest('[data-arch]')?.dataset.arch;
    const card = ev.target.closest('[data-card]');
    if (preset) { ARCH.preset = preset; render(); }
    else if (card) parent.companyOpenOrder(rows[+card.dataset.card].order.id);
  };
})();
