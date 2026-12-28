/* Company dispatch. Use the same Moscow delivery windows as the order feeds. */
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
  let tab = 'active', store = 'all', rows = [], showPayment = false, mapCollapsed = true, selectedMapIdx = -1;
  const chips = {active:'Все активные', today:'На сегодня', nocb:'Без ЦБ', ahead:'На другую дату', free:'Без курьера'};
  const tabs = {...chips, any:'Все даты', fresh:OTABS.fresh, archive:OTABS.archive};
  const metrics = {today:'На сегодня', drivers:'У курьеров', missing:'Без ЦБ / Без курьера', overdue:'Просрочено'};
  const extra={upcoming:'Новые / Впереди',todayDone:'Доставлено сегодня',waiting_ozon:'Ждут отметки в Ozon'};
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
  const plural = new Intl.PluralRules('ru');
  function counts(data) {
    const orders = new Set(data.map(([,i])=>rows[i].order.id)).size;
    const trips = data.filter(([,i])=>rows[i].trip).length;
    const orderUnit = {one:'заказ',few:'заказа'}[plural.select(orders)] || 'заказов';
    const tripUnit = {one:'рейс',few:'рейса'}[plural.select(trips)] || 'рейсов';
    const cards = data.length!==orders && data.length!==trips ?
      data.length+' '+({one:'карточка',few:'карточки'}[plural.select(data.length)]||'карточек')+' · ' : '';
    return cards+orders+' '+orderUnit+(trips===orders && trips===data.length ? '' : ' · '+trips+' '+tripUnit);
  }
  const normalizeDriver = value => {
    const text = String(value || '').trim();
    return /^(?:не\s+назначен|без\s+курьера|[-–—])$/i.test(text) ? '' : text;
  };

  // Use one card per shipment, including separate shipments on the same order.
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
    const state = otherFinal || run?.state === 'returned' ? 'closed' : order.state === 'cancelled' ? 'cancelled' :
      order.external && order.state === 'closed' ? 'delivered' : trip ? run.state : 'new';
    const needsDriver = state === 'planned' && transport === 'none';
    const date = (run ? run.scheduled_on : order.scheduledOn) || feed?.delivery_date || '';
    const address = run?.address || (!run || !order.partial ? order.address : '') || '';
    const doc = run?.number_1c || (!order.partial ? order.cb : order.docs?.[0]?.num);
    const cb = feed?.has_cb === false || doc === order.number ? '' : String(doc || '').trim();
    const posting = {
      posting_number: run?.id || order.id, order_number: String(order.number),
      customer: {name:[order.client, run?.recipient].filter(Boolean).join(' '), phone:run?.phone || order.phone},
      products: [{name:order.itemsSummary}, ...(!order.partial ? (order.items || feed?.items || []).map(item=>({
        name:item.name || item.product_name, offer_id:item.art || item.offer || item.offer_id || item.sku
      })) : [])]
    };
    const slot = run?.delivery_window || order.delivery_window || '';
    const delivery = {date, slot, cb, address, courier, packs:run?.packs_text, comment:[order.salesManager, source].filter(Boolean).join(' ')};
    return {posting, delivery, order, run, trip, source, transport, jobs, state, needsDriver, feed, pt:pointOf(run,feed)};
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

  function timing({date,slot}, created, bucket) {
    const day = (date && date.slice(0,4)===todayIso().slice(0,4) ? isoToRu(date).slice(0,5) : isoToRu(date)) ||
      (created ? 'Заказ от ' + isoToRu(created) : '');
    const range = orderCue.shortWindow(slot);
    const value = /^00:00\s*[-–—]\s*(?:00:00|23:59)$/.test(range) ? '' : range;
    const label = {today:'Сегодня', overdue:'Просрочен', other:'Другая дата', none:'Без даты'}[bucket];
    const text = range!==slot || value.includes(day) || bucket==='today' ? value : [day,value].filter(Boolean).join(' · ');
    return [label,text].filter(Boolean).join(' · ') || 'Без даты';
  }

  function renderCard([, index, info]) {
    const {order, run, trip, delivery, jobs, state, source, needsDriver, feed} = rows[index];
    const transfer = order.shipments?.find(s => s.id === run?.id)?.pendingTransfer;
    const marker = state !== 'planned' ? state : jobs.some(j => j.state === 'issue') ? 'issue' :
      transfer ? 'transfer' : needsDriver ? 'unassigned' : 'planned';
    const label = labels[marker] || labels.planned;
    const date = delivery.date;
    const when = timing(delivery,order.created,info.bucket);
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
    const items = run?.items?.length ? run.items : order.partial ? [] : feed?.items?.length ? feed.items : order.items;
    const item = items?.[0];
    const summary = delivery.packs || (!order.partial && order.itemsSummary) || '';
    const thumb = parent.orderThumb039?.(items, summary,
      order.partial || run?.items?.length ? 0 : order.itemsCount) || '';
    const sku = item?.art || item?.offer || item?.offer_id || item?.sku;
    const product = item?.name || item?.product_name || sku ||
      summary.split(/[;|\n]/,1)[0].replace(/^\d+\s*(уп|шт|палл)\.?\s*·\s*/i,'').trim();
    const mismatch = parent.deliveryMismatch037?.(feed) || '';
    const assign = parent.deliveryAction037?.(feed) || '';
    const driver = trip || info.bucket ? delivery.courier : 'Нет рейса';
    const row = rows[index];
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
    const open = '<button type="button" class="dispatch-open">Открыть заказ</button>';
    const stage = info.bucket==='overdue' ? String(cue.label||label).replace(/^Просрочен · /,'') : cue.label;
    return `<article class="o-card order-card st-${info.kind}" data-cue="${cue.tone}" data-card="${index}">
      <header class="o-card-h"><span class="channel">${ic(source==='Дилеры'?'store':'box','s')}${e(source)}</span>
        <span class="state cue-text">${e(stage)}</span></header>
      <div class="dispatch-number"><strong>№ ${e(order.number)}</strong><span class="${!delivery.cb&&info.bucket?'missing':''}">${e(delivery.cb || 'Без ЦБ')}</span></div>
      <div class="dispatch-recipient">${e(parties || order.salesManager || '')}</div>
      <div class="o-addr card-address">${ic('pin','s')}<span>${e(location || (run?.method === 'pickup' ? 'Самовывоз' : 'Адрес уточняется'))}</span></div>
      <div class="card-date ${info.bucket||''}">${ic('clock','s')}<span title="${e(delivery.slot||when)}">${e(when)}</span></div>
      <div class="dispatch-product">${thumb}<div class="cargo">${product && !packs.includes(product) ? '<b>'+e(product)+'</b>' : ''}${cargo}</div></div>
      <div class="card-warehouse">${wh ? `<span>${ic('box','s')}${e(wh)}</span>` : ''}
        ${stage===driver ? '' : `<span class="dispatch-person${driver==='Без курьера'&&info.bucket?' missing':''}">${ic('truck','s')}${e(driver)}</span>`}</div>
      <div class="order-footer">${mismatch}${ozonBadge}<div class="order-links">
        <div class="dispatch-doc">${payment(order)}</div>${open}${ozonAction || assign}
      </div></div>
    </article>`;
  }

  // Static preview, same projection and local OpenStreetMap layer as atlas.js.
  // Never send customer locations to another service or capture scroll gestures.
  const mapButton = $('dispatchTodayMap'), canvas = mapButton.querySelector('canvas');
  let paths, points = [], todayIds = [], lastMap;
  const point = ({lng,lat}) => {
    const x=Number(lng), y=Number(lat);
    if (!String(lng??'').trim() || !String(lat??'').trim() ||
        !(Math.abs(x)<=180 && Math.abs(y)<=85 && (x||y))) return null;
    return [(1024*(x+180)/360-619)*4096, (512*(1-Math.asinh(Math.tan(y*Math.PI/180))/Math.PI)-320)*4096];
  };
  function drawMap() {
    const w=canvas.clientWidth, h=canvas.clientHeight, ratio=Math.min(devicePixelRatio||1,2);
    if (!w || !h || !points.length) return;
    const dark=document.documentElement.dataset.theme==='dark';
    const signature=JSON.stringify([w,h,ratio,dark,points]);
    if (signature===lastMap) return;
    lastMap=signature;
    canvas.width=w*ratio;
    canvas.height=h*ratio;
    const ctx=canvas.getContext('2d');
    ctx.scale(ratio,ratio);
    const xs=points.map(p=>p[0]), ys=points.map(p=>p[1]);
    const l=Math.min(...xs), r=Math.max(...xs), t=Math.min(...ys), b=Math.max(...ys);
    const scale=Math.min(.09,(w-32)/Math.max(1,r-l),(h-36)/Math.max(1,b-t));
    ctx.translate((w-(l+r)*scale)/2,(h-10-(t+b)*scale)/2);
    ctx.save();
    ctx.scale(scale,scale);
    paths ??= Object.fromEntries(Object.entries(parent.deliveryStreets?.() || {})
      .filter(([name])=>['river','major','primary','park','wood'].includes(name))
      .map(([name,value])=>[name,new Path2D(value)]));
    for (const [layer,light,night,width] of [
      ['wood','#d8e3df','#21363c'],['park','#d8e3df','#21363c'],['river','#accde4','#325278'],
      ['primary','#fff','#435066',1],['major','#fff','#59677e',2]
    ]) {
      if (!paths[layer]) continue;
      ctx.fillStyle=ctx.strokeStyle=dark?night:light;
      if (width) {ctx.lineWidth=width/scale;ctx.stroke(paths[layer]);}
      else ctx.fill(paths[layer]);
    }
    ctx.restore();
    ctx.fillStyle=dark?'#a4bcff':'#2f55b0';
    ctx.strokeStyle=dark?'#191e27':'#fff';
    ctx.lineWidth=2;
    for (const [x,y] of points) {
      ctx.beginPath();
      ctx.arc(x*scale,y*scale,5,0,Math.PI*2);
      ctx.fill();ctx.stroke();
    }
  }
  new ResizeObserver(drawMap).observe(canvas);
  mapButton.onclick=()=>parent.companyMap(todayIds);
  function dashboard(scope) {
    $('dispatchExtra').innerHTML=Object.entries(extra).map(([key,title])=>
      `<button type="button" data-kpi="${key}" aria-pressed="${tab===key}">${title}<b>${scope[key].length}</b></button>`).join('');
    $('dispatchMetrics').innerHTML=Object.entries(metrics).map(([key,title])=>
      `<button type="button" data-metric="${key}" aria-pressed="${tab===key}" class="${scope[key].length?'':'zero'}">
        <span>${title}</span><b>${scope[key].length}</b></button>`).join('');
    const runs=scope.today.map(([,i])=>rows[i].run).filter(Boolean);
    todayIds=runs.map(run=>run.id);
    points=scope.today.map(([,i])=>rows[i].pt).filter(Boolean).map(([lng,lat])=>point({lng,lat})).filter(Boolean);
    mapButton.classList.toggle('empty',!points.length);
    $('dispatchMapped').textContent=points.length ? `На карте ${points.length} из ${scope.today.length}` :
      scope.today.length ? 'Нет координат' : 'Нет доставок';
    mapButton.disabled=!todayIds.length;
    drawMap();
  }

  function dispatchNotice(scope){
    const waitingOzon=scope.waiting_ozon.map(([,i])=>[rows[i],i]);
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
            <span>${storeOf(first)==='remi_ozon'?'Рэми':'Алмалы'} Ozon · № ${e(first.order.number)}${e(extra)} · отметьте доставку в кабинете Ozon</span>
          </div>
          <a class="ld-ozon-btn" href="${e(ozonSellerUrl(first))}" target="_blank" rel="noopener noreferrer">Отметить в Ozon</a>`;
      } else {
        noticeEl.hidden = true;
        noticeEl.innerHTML = '';
      }
    }

  }

  let dashMap = null;
  let dashMarkers = [];
  let dashMapLoading = null;
  let mapCandidates = [];
  let lastFitSig = '';

  let mapCourierFilter = 'all';
  let mapStatusFilter = 'all';
  let baseMapIndexes = [];
  let courierPlaces = [];
  let courierPlacesLoaded = 0;
  let dashStyleName = '';
  let courierMarkers = [];

  function ensureMapShell(mapEl) {
    if (mapEl.querySelector('#ldRealMap')) return;
    mapEl.innerHTML = '<div class="ld-map-card">' +
      '<div class="ld-map-head"><strong id="ldMapTitle">Карта доставок</strong>' +
      '<div class="ld-map-tools">' +
      '<button type="button" class="ld-link-btn" data-map-toggle="1" aria-controls="ldRealMap ldMapFilters ldSelHost">Свернуть</button>' +
      '<button type="button" class="ld-link-btn" data-map-full="1">Открыть карту</button>' +
      '</div></div>' +
      '<div class="ld-map-filters" id="ldMapFilters"></div>' +
      '<div class="ld-map-grid">' +
      '<div class="ld-map-canvas" id="ldRealMap" role="region" aria-label="Карта доставок Москвы и области">' +
      '<div class="ld-map-ctrls">' +
      '<button type="button" data-map-screen="1" title="Весь экран" aria-label="Весь экран">⛶</button>' +
      '<button type="button" data-map-fit="1" title="Показать все точки" aria-label="Показать все точки">◎</button>' +
      '<button type="button" data-map-zoom="in" title="Приблизить" aria-label="Приблизить">+</button>' +
      '<button type="button" data-map-zoom="out" title="Отдалить" aria-label="Отдалить">−</button>' +
      '</div></div>' +
      '<div id="ldSelHost"></div>' +
      '</div></div>';
  }

  function cueLabel(r) {
    return String((r.order && r.order.cue && r.order.cue.label) || (r.feed && r.feed.status) || '');
  }

  function mapKind(r) {
    const cue = cueLabel(r);
    const stage = String((r.feed && r.feed.courier026 && r.feed.courier026.stage) || '');
    const agreed = /согласован|в пути|на месте|вручён|доставлен/i.test(cue)
      || ['agreed', 'departed', 'arrived', 'delivered'].includes(stage)
      || Boolean(r.feed && r.feed.trip024 && r.feed.trip024.agreed)
      || r.state === 'in_transit'
      || r.state === 'delivered';
    const courierName = String((r.delivery && r.delivery.courier) || '');
    const waitingSend = !agreed && (
      !r.trip || courierName === 'Без курьера' || r.state === 'new' || (r.feed && r.feed.has_courier === false)
    );
    if (waitingSend) return 'send';
    if (agreed) return 'agreed';
    return 'wait';
  }

  function courierKey(r) {
    const name = String((r.delivery && r.delivery.courier) || '').trim();
    if (/рашад/i.test(name)) return 'rashad';
    if (/михаил/i.test(name)) return 'mikhail';
    return 'other';
  }

  function filteredMapIndexes() {
    return baseMapIndexes.filter(idx => {
      const r = rows[idx];
      if (!r) return false;
      if (mapCourierFilter !== 'all' && courierKey(r) !== mapCourierFilter) return false;
      if (mapStatusFilter !== 'all' && mapKind(r) !== mapStatusFilter) return false;
      return true;
    });
  }

  function renderMapFilters() {
    const box = $('ldMapFilters');
    if (!box) return;
    const countC = key => baseMapIndexes.filter(i => key === 'all' || courierKey(rows[i]) === key).length;
    const countS = key => baseMapIndexes.filter(i => key === 'all' || mapKind(rows[i]) === key).length;
    const pill = (attr, key, label, n, on) =>
      '<button type="button" class="ld-map-pill" data-' + attr + '="' + key + '" aria-pressed="' + (on ? 'true' : 'false') + '">' +
      label + '<em>' + n + '</em></button>';
    box.innerHTML =
      pill('map-courier', 'all', 'Все', countC('all'), mapCourierFilter === 'all') +
      pill('map-courier', 'rashad', 'Рашад', countC('rashad'), mapCourierFilter === 'rashad') +
      pill('map-courier', 'mikhail', 'Михаил', countC('mikhail'), mapCourierFilter === 'mikhail') +
      '<span class="ld-map-split"></span>' +
      pill('map-status', 'agreed', 'Согласован', countS('agreed'), mapStatusFilter === 'agreed') +
      pill('map-status', 'wait', 'Не согласован', countS('wait'), mapStatusFilter === 'wait') +
      pill('map-status', 'send', 'Ждёт отправки', countS('send'), mapStatusFilter === 'send');
  }

  function selectedCardHtml(selRow) {
    if (!selRow) return '';
    const waitOz = isWaitingOzon(selRow);
    const closedOz = isOzonClosed(selRow);
    const statusText = waitOz ? 'Ждёт отметки в Ozon' : closedOz ? 'Доставлено в Ozon ✓' : (cueLabel(selRow) || labels[selRow.state] || selRow.state);
    const statusCls = waitOz ? 'wait' : (closedOz || selRow.state === 'delivered') ? 'ok' : 'work';
    const cb = selRow.delivery.cb || ('№ ' + selRow.order.number);
    return '<div class="ld-sel">' +
      '<div class="ld-sel-k">Выбранный заказ</div>' +
      '<div class="ld-sel-h"><strong>' + e(cb) + '</strong><span class="ld-sel-pill ' + statusCls + '">' + e(statusText) + '</span></div>' +
      '<div class="ld-sel-sub">' + e(selRow.source) + ' · № ' + e(selRow.order.number) + '</div>' +
      '<div class="ld-sel-addr">' + e(selRow.delivery.address || 'Адрес уточняется') + '</div>' +
      '<div class="ld-sel-sub">' + e(selRow.delivery.courier || 'Без курьера') + '</div>' +
      '<div class="ld-sel-actions">' +
        '<button type="button" class="m-btn tint sm" data-open-order="' + e(selRow.order.id) + '">Открыть заказ</button>' +
        (waitOz ? '<a class="ld-ozon-btn" href="' + e(ozonSellerUrl(selRow)) + '" target="_blank" rel="noopener noreferrer">Отметить в Ozon</a>' : '') +
      '</div></div>';
  }

  function pointCardsHtml() {
    const withCourier = mapCandidates.filter(i => ['rashad', 'mikhail'].includes(courierKey(rows[i]))).length;
    const n = mapCandidates.length;
    const word = n === 1 ? 'точка' : n >= 2 && n <= 4 ? 'точки' : 'точек';
    let html = '<div class="ld-points-sum"><b>' + n + ' ' + word + '</b> · у курьеров ' + withCourier + '</div>';
    html += selectedCardHtml(selectedMapIdx >= 0 ? rows[selectedMapIdx] : null);
    html += '<div class="ld-point-list">';
    mapCandidates.forEach((idx, n0) => {
      const r = rows[idx];
      const kind = mapKind(r);
      const mark = kind === 'agreed' ? String(n0 + 1) : '!';
      const cb = r.delivery.cb || ('№ ' + r.order.number);
      const addr = r.delivery.address || 'Адрес уточняется';
      html += '<button type="button" class="ld-point' + (idx === selectedMapIdx ? ' on' : '') + '" data-map-card="' + idx + '">' +
        '<span class="ld-point-n ' + kind + '">' + mark + '</span>' +
        '<span class="ld-point-t"><b>' + e(cb) + '</b><small>' + e(addr) + '</small><small>' + e(r.delivery.courier || 'Без курьера') + ' · ' + e(r.source) + '</small></span>' +
        '</button>';
    });
    if (!mapCandidates.length) html += '<p class="ld-sel-empty">Нет точек с координатами в выбранном разделе.</p>';
    html += '</div>';
    return html;
  }

  function loadDashMapLibre() {
    if (window.maplibregl) return Promise.resolve();
    if (dashMapLoading) return dashMapLoading;
    dashMapLoading = new Promise((ok, fail) => {
      const css = Object.assign(document.createElement('link'), {
        rel: 'stylesheet',
        href: 'https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.css',
        integrity: 'sha384-uTttxo/aOKbdE5RlD/SPzSDoDmNvGlUYPjONi2MN/b7c9HPSvW07OIuyP7uL6jxK',
        crossOrigin: 'anonymous',
      });
      const script = Object.assign(document.createElement('script'), {
        src: 'https://unpkg.com/maplibre-gl@5.24.0/dist/maplibre-gl.js',
        integrity: 'sha384-5+cfbwT0iiub6VsQAdn6yz16nr6sDiQoHx6tm4O8OVYXHYOxcffFmCJBL0dgdvGp',
        crossOrigin: 'anonymous',
      });
      script.onload = () => ok();
      script.onerror = () => { dashMapLoading = null; fail(new Error('maplibre')); };
      document.head.append(css, script);
    });
    return dashMapLoading;
  }

  function wantedStyleName() {
    return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'positron';
  }

  async function dashStyle() {
    const name = wantedStyleName();
    const res = await fetch('https://tiles.openfreemap.org/styles/' + name);
    if (!res.ok) throw new Error('style');
    const style = await res.json();
    for (const layer of style.layers || []) {
      if (layer.layout && layer.layout['text-field']) {
        layer.layout['text-field'] = ['coalesce', ['get', 'name:ru'], ['get', 'name']];
      }
    }
    dashStyleName = name;
    return style;
  }

  function clearDashMarkers() {
    for (const m of dashMarkers) m.remove();
    dashMarkers = [];
    for (const m of courierMarkers) m.remove();
    courierMarkers = [];
  }

  function paintDashMarkers() {
    if (!dashMap || !window.maplibregl) return;
    clearDashMarkers();
    mapCandidates.forEach((idx, n) => {
      const r = rows[idx];
      if (!r || !r.pt) return;
      const kind = mapKind(r);
      const el = document.createElement('button');
      el.type = 'button';
      el.className = 'ld-real-pin ' + kind + (idx === selectedMapIdx ? ' sel' : '');
      el.dataset.mapPin = String(idx);
      el.setAttribute('aria-label', r.delivery.cb || ('Заказ ' + r.order.number));
      el.textContent = kind === 'agreed' ? String(n + 1) : '!';
      const marker = new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat(r.pt).addTo(dashMap);
      dashMarkers.push(marker);
    });
    for (const p of courierPlaces) {
      const el = document.createElement('div');
      el.className = 'ld-courier-ava';
      const letter = (p.name || '?').trim().charAt(0).toUpperCase();
      el.innerHTML = '<span>' + e(letter) + '</span><small>' + e(p.name || 'Курьер') + '</small>';
      const marker = new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat([p.lng, p.lat]).addTo(dashMap);
      courierMarkers.push(marker);
    }
  }

  function fitDashMap() {
    if (!dashMap || !window.maplibregl) return;
    const pts = mapCandidates.map(i => rows[i] && rows[i].pt).filter(Boolean);
    for (const p of courierPlaces) pts.push([p.lng, p.lat]);
    if (!pts.length) {
      dashMap.easeTo({ center: [37.62, 55.75], zoom: 9, duration: 300 });
      return;
    }
    if (pts.length === 1) {
      dashMap.easeTo({ center: pts[0], zoom: 12, duration: 350 });
      return;
    }
    const bounds = new maplibregl.LngLatBounds(pts[0], pts[0]);
    for (const pt of pts) bounds.extend(pt);
    dashMap.fitBounds(bounds, { padding: 48, maxZoom: 12.2, duration: 400 });
  }

  function focusDashOrder(idx, fly) {
    if (idx < 0 || !rows[idx]) return;
    selectedMapIdx = idx;
    const host = $('ldSelHost');
    if (host) host.innerHTML = pointCardsHtml();
    paintDashMarkers();
    document.querySelectorAll('#orders [data-card]').forEach(card => {
      card.classList.toggle('ld-card-on', Number(card.dataset.card) === idx);
    });
    if (fly && dashMap && rows[idx].pt) {
      dashMap.easeTo({ center: rows[idx].pt, zoom: Math.max(dashMap.getZoom(), 12), duration: 450 });
    }
  }

  async function loadCourierPlaces() {
    if (courierPlacesLoaded && Date.now() - courierPlacesLoaded < 60000) return;
    courierPlacesLoaded = Date.now();
    try {
      const data=await parent.AlmalyApi.req('GET','/api/company/staff-locations');
      courierPlaces = (data.staff || []).filter(p => p.group === 'courier' && p.lat != null && p.lng != null && /рашад|михаил/i.test(p.name || p.display_name || ''))
        .map(p => ({ name: p.name || p.display_name, lat: Number(p.lat), lng: Number(p.lng) }));
    } catch (e) {}
  }

  async function syncDashMap(indexes) {
    const mapEl = $('dispatchMapPanel');
    if (!mapEl) return;
    ensureMapShell(mapEl);
    mapEl.classList.toggle('collapsed', mapCollapsed);
    const toggle = mapEl.querySelector('[data-map-toggle]');
    if (toggle) {
      toggle.textContent = mapCollapsed ? 'Развернуть' : 'Свернуть';
      toggle.setAttribute('aria-expanded',String(!mapCollapsed));
    }
    if (mapCollapsed) return;

    const seen = new Set();
    baseMapIndexes = [];
    for (const idx of indexes) {
      if (seen.has(idx) || !rows[idx] || !rows[idx].pt) continue;
      seen.add(idx);
      baseMapIndexes.push(idx);
    }
    mapCandidates = filteredMapIndexes();
    renderMapFilters();
    const title = $('ldMapTitle');
    if (title) title.textContent = 'Карта доставок';
    if (!mapCandidates.includes(selectedMapIdx)) selectedMapIdx = mapCandidates.length ? mapCandidates[0] : -1;
    const host = $('ldSelHost');
    if (host) host.innerHTML = pointCardsHtml();

    try {
      await loadDashMapLibre();
      await loadCourierPlaces();
      const container = $('ldRealMap');
      if (!container) return;
      if (!dashMap) {
        const style = await dashStyle();
        dashMap = new maplibregl.Map({
          container: container,
          style: style,
          center: [37.62, 55.75],
          zoom: 9,
          attributionControl: false,
          dragRotate: false,
          pitchWithRotate: false,
          touchPitch: false,
        });
        dashMap.addControl(new maplibregl.AttributionControl({
          compact: true,
          customAttribution: '© OpenStreetMap',
        }));
        dashMap.on('load', () => {
          dashMap.resize();
          paintDashMarkers();
          fitDashMap();
        });
      } else {
        const want = wantedStyleName();
        if (want !== dashStyleName) {
          const style = await dashStyle();
          dashMap.setStyle(style);
          dashMap.once('styledata', () => { paintDashMarkers(); });
        }
        dashMap.resize();
        paintDashMarkers();
      }
      const sig = mapCandidates.join(',') + '|' + tab + '|' + store + '|' + mapCourierFilter + '|' + mapStatusFilter;
      if (sig !== lastFitSig) {
        lastFitSig = sig;
        if (dashMap.loaded()) fitDashMap();
      }
    } catch (err) {
      const container = $('ldRealMap');
      if (container && !container.querySelector('.ld-map-fail')) {
        const note = document.createElement('div');
        note.className = 'ld-map-fail';
        note.textContent = 'Карта временно недоступна. Откройте полную карту.';
        container.append(note);
      }
    }
  }


  function render() {
    const query = $('find').value.trim();
    const matches = orderMatcher(query);
    const courier = $('dispatchCourier').value, source = $('dispatchSource').value;
    const condition = $('dispatchCondition').value;
    const today = todayIso();
    const active=[], closed=[];
    rows.forEach(({posting, delivery, trip, state, needsDriver, transport, source:origin}, i) => {
      if ((source && origin !== source) || (courier && transport !== courier)) return;
      if (query && !matches(delivery, posting)) return;
      const bucket=orderCue.bucket(delivery.date,delivery.slot,today);
      if (condition==='nocb' && delivery.cb) return;
      if (condition==='other' && bucket==='today') return;
      if (condition==='nodate' && bucket!=='none') return;
      const day=orderCue.validDay(delivery.date)?delivery.date:dayIso(delivery.slot);
      const final={closed:'other',delivered:'done',cancelled:'cancel'}[state];
      if (final) closed.push([posting,i,{kind:final,day:day || rows[i].order.created || ''}]);
      else active.push([posting,i,{kind:!trip||needsDriver?'new':'work',day,bucket}]);
    });

    // One scoped item per card. A split order has several trips; a marketplace
    // order can have a promised date even before it gets a courier.
    active.sort(([,i,a],[,j,b])=>a.day.localeCompare(b.day) ||
      String(rows[i].delivery.slot || '~').localeCompare(rows[j].delivery.slot || '~','ru',{numeric:true}));
    const due = active.filter(([, ,info])=>info.bucket==='today');
    const withoutCB = ([,i])=>!rows[i].delivery.cb;
    const withoutDriver = ([,i])=>rows[i].transport==='none';
    const unfiltered = {
      active, today:due, any:[...active,...closed], archive:archiveRange(closed,...archivePeriod()),
      fresh:active.filter(([, ,info])=>info.kind==='new'||info.bucket==='none'),
      ahead:active.filter(([, ,info])=>info.bucket==='other'),
      overdue:active.filter(([, ,info])=>info.bucket==='overdue'),
      nocb:active.filter(withoutCB), free:active.filter(withoutDriver),
      drivers:due.filter(([,i])=>rows[i].run?.method==='courier' && rows[i].transport!=='none'),
      missing:due.filter(item=>withoutCB(item)||withoutDriver(item)),
      waiting_ozon:[...active,...closed].filter(([,i])=>isWaitingOzon(rows[i])),
      todayDone:closed.filter(([,i,info])=>info.kind==='done' && (dayIso(rows[i].feed?.courier026?.deliveredAt)||info.day)===today),
      upcoming:active.filter(([, ,info])=>info.kind==='new'||info.bucket==='none'||info.bucket==='other')
    };
    const activePeriodRows=unfiltered[tab];
    const storeCounts = {all: activePeriodRows.length, almaly_ozon: 0, remi_ozon: 0, ym: 0, dealers: 0, other: 0};
    for (const [, i] of activePeriodRows) storeCounts[storeOf(rows[i])] += 1;
    const storeTabsEl = $('storeTabs');
    if (storeTabsEl) {
      storeTabsEl.innerHTML = STORES.map(([k, lbl]) =>
        `<button type="button" role="tab" class="ld-store" data-store="${k}" aria-selected="${store === k}">${lbl}<em>${storeCounts[k]}</em></button>`
      ).join('');
    }

    const byStore = list => store === 'all' ? list : list.filter(([, i]) => storeOf(rows[i]) === store);
    const scope=Object.fromEntries(Object.entries(unfiltered).map(([key,list])=>[key,byStore(list)]));
    dashboard(scope);
    dispatchNotice(scope);
    syncDashMap(scope[tab].map(([,i])=>i));
    $('otabs').innerHTML = Object.entries(tabs).map(([key,title]) =>
      `<button type="button" role="tab" data-otab="${key}" aria-selected="${tab===key}"
        class="${key in chips?'':'extra'}">${title}<em>${scope[key].length}</em></button>`).join('');
    const sections=[];
    $('dispatchClear').hidden = !(query || courier || source || condition || store !== 'all' || tab !== 'active');
    const applied=[courier,source,condition,store!=='all'].filter(Boolean).length;
    filters.textContent=applied?'Фильтры · '+applied:'Фильтры';
    filters.classList.toggle('has-filter',applied>0);
    const section = (cls, icon, title, data) => {
      if (!data.length) return;
      sections.push(`<section class="o-sec ${cls}"><h2 class="o-sh">${ic(icon,'s')}<span>${e(title)}</span>
        <em>${counts(data)}</em></h2><div class="o-cards">${data.map(renderCard).join('')}</div></section>`);
    };
    let toolbar = '';
    if (tab === 'active') {
      section('s-today', 'truck', 'На сегодня', scope.today);
      section('s-overdue', 'clock', 'Просрочено', scope.overdue);
      section('s-nodate', 'cal', 'Без даты', scope.active.filter(([, ,info])=>info.bucket==='none'));
      const upcoming = new Map();
      for (const item of scope.ahead) {
        const {day} = item[2];
        if (!upcoming.has(day)) upcoming.set(day,[]);
        upcoming.get(day).push(item);
      }
      for (const [day,list] of upcoming) section('s-day','cal',dayTitle(day),list);
    } else if (tab === 'any') {
      section('s-work', 'truck', 'Активные заказы', scope.active);
      section('', 'orders', 'Завершённые заказы', archiveRange(byStore(closed)));
    } else if (tab !== 'archive') {
      section('s-'+tab, 'truck', metrics[tab] || tabs[tab] || extra[tab], scope[tab]);
    } else {
      toolbar = `<div class="o-arch"><div class="o-seg">${[['1','Вчера'],['7','7 дней'],['30','30 дней'],['all','Всё']]
        .map(([k,v]) => `<button type="button" data-arch="${k}" aria-pressed="${ARCH.preset===k}">${v}</button>`).join('')}</div></div>`;
      const waiting=scope.archive.filter(([,i])=>isWaitingOzon(rows[i]));
      section('s-send', 'send', 'Ждут отметки в Ozon', waiting);
      section('', 'orders', 'Архив по дате доставки или заказа', scope.archive.filter(([,i])=>!isWaitingOzon(rows[i])));
    }
    const emptyMsg = store === 'remi_ozon' && !rows.some(r=>storeOf(r)==='remi_ozon')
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
  $('find').oninput = () => { tab = $('find').value.trim() ? 'any' : 'active'; render(); };
  $('dispatchSource').onchange = $('dispatchCourier').onchange = condition.onchange = render;
  $('dispatchMap').onclick = () => {
    const ids = [...$('orders').querySelectorAll('[data-card]')].map(el=>rows[+el.dataset.card].run?.id).filter(Boolean);
    parent.companyMap(ids);
  };
  $('dispatchClear').onclick = () => {
    condition.value = $('dispatchSource').value = $('dispatchCourier').value = $('find').value = '';
    ARCH.preset = 'all';
    tab = 'active';
    store='all';
    mapStatusFilter=mapCourierFilter='all';
    render();
  };
  $('storeTabs').onclick = ev => {
    const s = ev.target.closest('[data-store]')?.dataset.store;
    if (!s) return;
    store = s;
    render();
  };
  $('dispatchMapPanel').onclick = ev => {
    if (ev.target.closest('[data-map-toggle]')) {
      mapCollapsed = !mapCollapsed;
      render();
      if (!mapCollapsed && dashMap) setTimeout(() => dashMap.resize(), 60);
      return;
    }
    if (ev.target.closest('[data-map-full]')) {
      $('dispatchMap').click();
      return;
    }
    const openId = ev.target.closest('[data-open-order]')?.dataset.openOrder;
    if (openId) { parent.companyOpenOrder(openId); return; }
    const courierPill = ev.target.closest('[data-map-courier]');
    if (courierPill) {
      mapCourierFilter = courierPill.dataset.mapCourier;
      lastFitSig = '';
      render();
      return;
    }
    const statusPill = ev.target.closest('[data-map-status]');
    if (statusPill) {
      const key = statusPill.dataset.mapStatus;
      mapStatusFilter = mapStatusFilter === key ? 'all' : key;
      lastFitSig = '';
      render();
      return;
    }
    if (ev.target.closest('[data-map-fit]')) { fitDashMap(); return; }
    if (ev.target.closest('[data-map-zoom]')) {
      const dir = ev.target.closest('[data-map-zoom]').dataset.mapZoom;
      if (dashMap) dashMap.easeTo({ zoom: dashMap.getZoom() + (dir === 'in' ? 1 : -1), duration: 200 });
      return;
    }
    if (ev.target.closest('[data-map-screen]')) {
      const card = document.querySelector('#dispatchMapPanel .ld-map-card') || $('dispatchMapPanel');
      if (!document.fullscreenElement) Promise.resolve(card.requestFullscreen?.()).catch(() => {});
      else Promise.resolve(document.exitFullscreen?.()).catch(() => {});
      setTimeout(() => { if (dashMap) { dashMap.resize(); fitDashMap(); } }, 280);
      return;
    }
    const pointCard = ev.target.closest('[data-map-card]');
    if (pointCard) { focusDashOrder(Number(pointCard.dataset.mapCard), true); return; }
    const pin = ev.target.closest('[data-map-pin]');
    if (pin) { focusDashOrder(Number(pin.dataset.mapPin), false); }
  };
  $('dispatchExtra').onclick = $('otabs').onclick = $('dispatchMetrics').onclick = ev => {
    const button = ev.target.closest('button');
    const key = button?.dataset.otab || button?.dataset.metric || button?.dataset.kpi;
    if (!key) return;
    tab = key;
    render();
    ev.currentTarget.querySelector('[aria-selected="true"],[aria-pressed="true"]')?.focus({preventScroll:true});
    scrollTo(0,0);
  };
  $('orders').onclick = ev => {
    if(ev.target.closest('[data-ozon-link]'))return;
    const assign=ev.target.closest('[data-db28-assign]');
    if (assign) return parent.deliveryPicker037?.(assign);
    const preset = ev.target.closest('[data-arch]')?.dataset.arch;
    const card = ev.target.closest('[data-card]');
    if (preset) { ARCH.preset = preset; render(); }
    else if (card) {
      const idx=Number(card.dataset.card);
      if(mapCollapsed || !mapCandidates.includes(idx) || ev.target.closest('button,a')){
        parent.companyOpenOrder(rows[idx].order.id);
        return;
      }
      focusDashOrder(idx,true);
      $('dispatchMapPanel').scrollIntoView({behavior:'smooth',block:'nearest'});
    }
  };
})();
