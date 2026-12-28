// Fast file-upload warehouse assembly orders + post-packing courier handoff
(() => {
  'use strict';

  const OFFICE_ROLES = new Set(['director', 'operations', 'coordinator']);
  let uploadMap = {};
  let loadedEpoch = -1;
  let loadedJobs;
  let loading = null;
  let activeModal = null;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, v => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[v]));

  const getState = () => (typeof state !== 'undefined' ? state : window.state);
  const marketplaceJob = jobId => getState()?.me?.board?.marketplaceJobs?.[jobId];
  const toast = msg => { if (typeof showToast === 'function') showToast(msg); else if (window.showToast) window.showToast(msg); };
  const syncLive = async () => { if (typeof syncFromLiveApi === 'function') await syncFromLiveApi({ silent: true }); };

  function isOffice() {
    const me = window.AlmalyViews?.hooks?.getMe?.() || getState()?.me;
    return (me?.roles || []).some(r => OFFICE_ROLES.has(r));
  }

  function isWarehouseOrOffice() {
    const me = window.AlmalyViews?.hooks?.getMe?.() || getState()?.me;
    return (me?.roles || []).some(r => OFFICE_ROLES.has(r) || r === 'warehouse');
  }

  function authHeaders() {
    const tok = (window.AlmalyApi?.token || localStorage.getItem('almaly_crm_api_token') || '').trim();
    const h = {};
    if (tok) h['Authorization'] = 'Bearer ' + tok;
    const preview = window.AlmalyApi?.preview;
    if (preview) h['X-CRM-Preview'] = preview;
    return h;
  }

  function apiBase() {
    return (window.AlmalyApi?.baseUrl || location.origin).replace(/\/+$/, '');
  }

  function fmtSize(bytes) {
    if (!bytes) return '';
    if (bytes < 1024) return bytes + ' Б';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' КБ';
    return (bytes / (1024 * 1024)).toFixed(1) + ' МБ';
  }

  function fileTag(mime, name) {
    const m = String(mime || '').toLowerCase();
    const n = String(name || '').toLowerCase();
    if (m === 'application/pdf' || n.endsWith('.pdf')) return 'PDF';
    if (m.startsWith('image/') || /\.(png|jpe?g|webp|heic|gif)$/.test(n)) return 'ФОТО';
    return 'ФАЙЛ';
  }

  async function loadUploadMeta(force) {
    if (!getState()?.live || !isWarehouseOrOffice()) return uploadMap;
    const epoch = window.AlmalyApi?.getSessionEpoch?.() ?? 0;
    const jobs = getState().rawJobs;
    // The office can correct quantities without changing the document ID.
    // Refresh metadata once per new jobs snapshot, never per keystroke.
    if (loadedEpoch !== epoch || loadedJobs !== jobs) {
      uploadMap = {};
      loadedEpoch = -1;
    }
    if (loading?.epoch === epoch && loading.jobs === jobs) return loading.promise;
    if (!force && loadedEpoch === epoch) return uploadMap;
    const request = loading = {epoch, jobs};
    request.promise = (async () => {
      try {
        const res = await window.AlmalyApi.req('GET', '/api/company/warehouse/upload-orders');
        if ((window.AlmalyApi?.getSessionEpoch?.() ?? 0) === epoch && jobs === getState()?.rawJobs) {
          uploadMap = res?.items || {};
          loadedEpoch = epoch;
          loadedJobs = jobs;
        }
      } catch {
        // Best-effort
      } finally {
        if (loading === request) loading = null;
      }
      return uploadMap;
    })();
    return request.promise;
  }

  async function openUploadFile(fileId, filename, download) {
    try {
      const url = apiBase() + '/api/company/warehouse/upload-files/' + encodeURIComponent(fileId) + (download ? '?download=1' : '');
      const resp = await fetch(url, { headers: authHeaders(), credentials: 'same-origin' });
      if (!resp.ok) throw new Error('Не удалось загрузить файл (' + resp.status + ')');
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objUrl;
      if (download) a.download = filename || 'file';
      else { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(objUrl), 120000);
    } catch (err) {
      toast(err?.message || 'Ошибка открытия файла');
    }
  }

  function rerenderActiveWarehouseViews(selectJobId) {
    const paneAsm = document.getElementById('pane-assembly');
    if (paneAsm && paneAsm.classList.contains('active') && typeof window.companyAssembly === 'function') {
      window.companyAssembly(paneAsm);
    }
    const paneWh = document.getElementById('pane-warehouse');
    if (window.AlmalyViews) {
      if (selectJobId) window.AlmalyViews.selectedJobId = selectJobId;
      if (paneWh && paneWh.classList.contains('active')) window.AlmalyViews.renderWarehouse();
    }
  }

  function closeWuModal() {
    if (activeModal) { activeModal.remove(); activeModal = null; }
  }

  function openUploadModal() {
    closeWuModal();
    const warehouses = window.AlmalyViews?.hooks?.getWarehouses?.() || getState()?.warehouses || [];
    const defaultWh = warehouses.find(w => w.code === 'balashikha') || warehouses[0];
    const picked = [];

    const whOptions = warehouses.map(w =>
      '<option value="' + esc(w.id) + '"' + (defaultWh && w.id === defaultWh.id ? ' selected' : '') + '>' + esc(w.name || w.code) + '</option>'
    ).join('');

    const back = document.createElement('div');
    back.className = 'wu-modal-back';
    back.innerHTML = [
      '<div class="wu-modal" role="dialog" aria-modal="true" aria-labelledby="wuUpTitle">',
      '  <div class="wu-modal-head">',
      '    <h3 id="wuUpTitle">Создать заказ на сборку</h3>',
      '    <button type="button" class="wu-close" data-wu-close aria-label="Закрыть">×</button>',
      '  </div>',
      '  <div class="wu-dropzone" data-wu-drop tabindex="0">',
      '    <strong>Прикрепите накладную и упаковочный лист</strong>',
      '    <small>Выберите оба PDF вместе. На один комплект создаётся один заказ. Упаковки, площадь и вес учитываются один раз. Можно добавить фото.</small>',
      '    <input type="file" multiple accept=".pdf,image/*,.xlsx,.xls,.doc,.docx,.txt" data-wu-input hidden>',
      '  </div>',
      '  <div class="wu-picked-list" data-wu-list></div>',
      '  <div class="wu-field">',
      '    <label for="wuWhSelect">Склад сборки</label>',
      '    <select id="wuWhSelect">' + whOptions + '</select>',
      '  </div>',
      '  <div class="wu-field">',
      '    <label for="wuComment">Комментарий для склада (необязательно)</label>',
      '    <textarea id="wuComment" rows="2" maxlength="2000" placeholder="Например: срочно собрать к 15:00"></textarea>',
      '  </div>',
      '  <div class="wu-err" data-wu-err role="alert"></div>',
      '  <div class="wu-modal-foot">',
      '    <button type="button" class="btn ghost" data-wu-close>Отмена</button>',
      '    <button type="button" class="btn pri" data-wu-submit disabled>Создать заказ на сборку</button>',
      '  </div>',
      '</div>'
    ].join('\n');
    document.body.appendChild(back);
    activeModal = back;

    const drop = back.querySelector('[data-wu-drop]');
    const input = back.querySelector('[data-wu-input]');
    const list = back.querySelector('[data-wu-list]');
    const submit = back.querySelector('[data-wu-submit]');
    const errEl = back.querySelector('[data-wu-err]');
    let creating = false;

    function renderPicked() {
      submit.disabled = picked.length === 0;
      submit.textContent = picked.length ? ('Создать заказ (' + picked.length + ' файл.)') : 'Создать заказ на сборку';
      list.innerHTML = picked.map((f, idx) =>
        '<div class="wu-picked-row">' +
        '  <div class="wu-file-info">' +
        '    <span class="wu-file-tag">' + fileTag(f.type, f.name) + '</span>' +
        '    <span class="wu-file-name" title="' + esc(f.name) + '">' + esc(f.name) + '</span>' +
        '    <span class="wu-file-size">' + fmtSize(f.size) + '</span>' +
        '  </div>' +
        '  <button type="button" class="btn ghost xs" data-wu-rm="' + idx + '">Убрать</button>' +
        '</div>'
      ).join('');
    }

    function addFiles(fileList) {
      if (creating) return;
      errEl.textContent = '';
      for (const f of fileList || []) {
        if (!f.size) continue;
        if (picked.length >= 12) { errEl.textContent = 'Можно прикрепить не более 12 файлов'; break; }
        picked.push(f);
      }
      renderPicked();
    }

    drop.onclick = () => input.click();
    drop.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } };
    drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
    drop.ondragleave = () => drop.classList.remove('over');
    drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); addFiles(e.dataTransfer?.files); };
    input.onchange = () => { addFiles(input.files); input.value = ''; };

    back.addEventListener('click', e => {
      if (creating) return;
      if (e.target === back || e.target.closest('[data-wu-close]')) { closeWuModal(); return; }
      const rm = e.target.closest('[data-wu-rm]');
      if (rm) { picked.splice(Number(rm.dataset.wuRm), 1); renderPicked(); }
    });

    submit.onclick = async () => {
      if (creating || !picked.length) return;
      creating = true;
      errEl.textContent = '';
      submit.disabled = true;
      submit.textContent = 'Загружаем и разбираем…';
      try {
        const fd = new FormData();
        for (const f of picked) fd.append('files', f, f.name);
        const whId = back.querySelector('#wuWhSelect')?.value || '';
        if (whId) fd.append('warehouse_id', whId);
        const comment = (back.querySelector('#wuComment')?.value || '').trim();
        if (comment) fd.append('comment', comment);

        const resp = await fetch(apiBase() + '/api/company/warehouse/upload-orders', {
          method: 'POST', headers: authHeaders(), credentials: 'same-origin', body: fd,
        });
        const data = await uploadResponse(resp);
        if (data.meta?.job_id) uploadMap[data.meta.job_id] = data.meta;
        closeWuModal();
        await syncLive();
        await loadUploadMeta(true);
        rerenderActiveWarehouseViews(data.job?.id);
        const p = data.parsed || {};
        const parts = [p.cb_number || 'Заказ создан'];
        if (p.total_packs) parts.push(p.total_packs + ' уп');
        if (p.total_m2) parts.push(p.total_m2 + ' м²');
        if (p.total_weight_kg) parts.push(p.total_weight_kg + ' кг');
        toast(data?.meta?.packs_review ? 'Заказ создан. Сверьте упаковки, площадь и вес' : 'Заказ на сборку создан: ' + parts.join(' · '));
      } catch (err) {
        creating = false;
        errEl.textContent = uploadErrorText(err);
        renderPicked();
      }
    };
  }

  async function openHandoffModal(jobId) {
    if (marketplaceJob(jobId)) return toast('Заказ уже связан с доставкой маркетплейса.');
    closeWuModal();
    const meta = uploadMap[jobId] || null;
    if (meta?.packs_review) return toast('Сначала сверьте упаковки с накладной');
    const prev = meta?.handoff || null;
    let unloading = prev ? Boolean(prev.unloading) : false;
    let selectedCourierId = prev?.courier_id || '';

    const back = document.createElement('div');
    back.className = 'wu-modal-back';
    back.innerHTML = [
      '<div class="wu-modal" role="dialog" aria-modal="true" aria-labelledby="wuHandTitle">',
      '  <div class="wu-modal-head">',
      '    <h3 id="wuHandTitle">Передать заказ курьеру' + (meta?.cb_number ? ' · ' + esc(meta.cb_number) : '') + '</h3>',
      '    <button type="button" class="wu-close" data-wu-close aria-label="Закрыть">×</button>',
      '  </div>',
      '  <div class="wu-field">',
      '    <label for="wuAddr">Адрес доставки *</label>',
      '    <input id="wuAddr" type="text" maxlength="500" placeholder="Москва, ул. ... д. ..." value="' + esc(prev?.address || '') + '">',
      '  </div>',
      '  <div class="wu-field">',
      '    <label>Разгрузка</label>',
      '    <div class="wu-seg" data-wu-unload>',
      '      <button type="button" data-val="false" aria-pressed="' + (!unloading) + '">Без разгрузки</button>',
      '      <button type="button" data-val="true" aria-pressed="' + unloading + '">С разгрузкой</button>',
      '    </div>',
      '  </div>',
      '  <div class="wu-field">',
      '    <label for="wuPrice">Цена / сумма доставки (₽) *</label>',
      '    <input id="wuPrice" type="number" min="0" step="1" placeholder="Например, 3500" value="' + (prev?.price_rub ?? '') + '">',
      '  </div>',
      '  <div class="wu-field">',
      '    <label>Выберите курьера *</label>',
      '    <div class="wu-courier-grid" data-wu-couriers><span style="font-size:13px;color:var(--mut)">Загружаем курьеров…</span></div>',
      '  </div>',
      '  <div class="wu-field">',
      '    <label for="wuPhone">Телефон клиента (необязательно)</label>',
      '    <input id="wuPhone" type="tel" maxlength="60" placeholder="+7 (999) 000-00-00" value="' + esc(prev?.phone || '') + '">',
      '  </div>',
      '  <div class="wu-field">',
      '    <label for="wuNote">Комментарий для курьера (необязательно)</label>',
      '    <input id="wuNote" type="text" maxlength="1000" placeholder="Подъезд, этаж, прораб, время" value="' + esc(prev?.comment || '') + '">',
      '  </div>',
      '  <div class="wu-err" data-wu-err role="alert"></div>',
      '  <div class="wu-modal-foot">',
      '    <button type="button" class="btn ghost" data-wu-close>Отмена</button>',
      '    <button type="button" class="btn pri" data-wu-send>Передать курьеру</button>',
      '  </div>',
      '</div>'
    ].join('\n');
    document.body.appendChild(back);
    activeModal = back;

    const courierWrap = back.querySelector('[data-wu-couriers]');
    const errEl = back.querySelector('[data-wu-err]');
    const sendBtn = back.querySelector('[data-wu-send]');

    back.querySelector('[data-wu-unload]').addEventListener('click', e => {
      const btn = e.target.closest('button[data-val]');
      if (!btn) return;
      unloading = btn.dataset.val === 'true';
      back.querySelectorAll('[data-wu-unload] button').forEach(b =>
        b.setAttribute('aria-pressed', String((b.dataset.val === 'true') === unloading))
      );
    });

    back.addEventListener('click', e => {
      if (e.target === back || e.target.closest('[data-wu-close]')) { closeWuModal(); return; }
      const cbtn = e.target.closest('[data-wu-cid]');
      if (cbtn) {
        selectedCourierId = cbtn.dataset.wuCid;
        courierWrap.querySelectorAll('[data-wu-cid]').forEach(b =>
          b.setAttribute('aria-pressed', String(b === cbtn))
        );
      }
    });

    try {
      const res = await window.AlmalyApi.req('GET', '/api/company/warehouse/couriers');
      const couriers = res?.couriers || [];
      if (!couriers.length) {
        courierWrap.innerHTML = '<span class="wu-err">Нет активных курьеров</span>';
      } else {
        if (!selectedCourierId && couriers.length === 1) selectedCourierId = couriers[0].id;
        courierWrap.innerHTML = couriers.map(c =>
          '<button type="button" class="wu-courier-pill" data-wu-cid="' + esc(c.id) + '" aria-pressed="' + (c.id === selectedCourierId) + '">' + esc(c.name) + '</button>'
        ).join('');
      }
    } catch {
      courierWrap.innerHTML = '<span class="wu-err">Не удалось загрузить список курьеров</span>';
    }

    sendBtn.onclick = async () => {
      if (marketplaceJob(jobId)) {
        closeWuModal();
        return toast('Заказ уже связан с доставкой маркетплейса.');
      }
      errEl.textContent = '';
      const address = (back.querySelector('#wuAddr').value || '').trim();
      const priceRaw = back.querySelector('#wuPrice').value;
      const price = Number(priceRaw);
      const phone = (back.querySelector('#wuPhone').value || '').trim();
      const comment = (back.querySelector('#wuNote').value || '').trim();

      if (address.length < 3) { errEl.textContent = 'Укажите адрес доставки'; return; }
      if (priceRaw === '' || !Number.isFinite(price) || price < 0) { errEl.textContent = 'Укажите цену доставки'; return; }
      if (!selectedCourierId) { errEl.textContent = 'Выберите курьера'; return; }

      sendBtn.disabled = true;
      sendBtn.textContent = 'Передаём…';
      try {
        const res = await window.AlmalyApi.req('POST', '/api/company/warehouse/upload-orders/' + encodeURIComponent(jobId) + '/handoff-courier', {
          address, unloading, price_rub: price, courier_id: selectedCourierId, phone, comment,
        });
        if (res?.meta?.job_id) uploadMap[res.meta.job_id] = res.meta;
        closeWuModal();
        await syncLive();
        await loadUploadMeta(true);
        rerenderActiveWarehouseViews(jobId);
        toast('Заказ передан курьеру: ' + (res?.meta?.handoff?.courier_name || 'курьеру'));
      } catch (err) {
        errEl.textContent = window.AlmalyApi?.friendlyError?.(err) || err?.message || 'Ошибка передачи курьеру';
        sendBtn.disabled = false;
        sendBtn.textContent = 'Передать курьеру';
      }
    };
  }

  function reviewNote(meta) {
    return '<div class="wu-review"><b>Сверить накладную</b> ' + esc(meta.packs_review) +
      ' До сверки офисом выдача закрыта.</div>';
  }

  function protectIssue(card, meta) {
    if (!meta?.packs_review) return;
    for (const b of card.querySelectorAll('[data-field-step="packed"],[data-field-step="shipped"],[data-wh-act="packed"],[data-wh-act="shipped"]')) {
      b.disabled = true;
      // field.js honours this marker when releasing its double-tap cooldown.
      b.dataset.awaitingCourier = '';
      b.title = meta.packs_review;
      b.textContent = 'Ждём сверки';
    }
  }

  function quantityLabel(it) {
    return [it.packs && it.packs + ' уп', it.pieces && it.pieces + ' шт', it.pallets && it.pallets + ' пал.'].filter(Boolean).join(' + ');
  }

  const amount = n => Number(n).toLocaleString('ru-RU', {maximumFractionDigits: 3});

  function buildCardStrip(meta) {
    const p = meta.parsed || {};
    const strip = document.createElement('div');
    strip.className = 'wu-card-strip';
    if (p.items?.length || meta.packs_review) strip.classList.add('wu-has-cargo');
    if (meta.packs_review) {
      strip.innerHTML = reviewNote(meta);
      return strip;
    }
    const badges = [];
    if (p.total_packs) badges.push('<span class="wu-badge pri">' + esc(p.total_packs) + ' уп</span>');
    if (p.total_m2) badges.push('<span class="wu-badge">' + amount(p.total_m2) + ' м²</span>');
    if (p.total_weight_kg) badges.push('<span class="wu-badge">' + amount(p.total_weight_kg) + ' кг</span>');
    if (p.formats?.length) badges.push('<span class="wu-badge">' + esc(p.formats.join(', ')) + '</span>');
    if (meta.files?.length) badges.push('<span class="wu-badge">Файлов ' + meta.files.length + '</span>');
    if (meta.handoff) badges.push('<span class="wu-badge ok">Курьер: ' + esc(meta.handoff.courier_name) + '</span>');
    const first = p.items?.[0];
    const itemsPreview = first && [first.sku, first.name !== first.sku && first.name,
      (p.items.length > 1 || first.pieces || first.pallets || !p.total_packs) && quantityLabel(first)].filter(Boolean).join(' · ');
    strip.innerHTML =
      (itemsPreview ? '<div class="oc-job-line">' + (window.orderThumb039?.(p.items) || '') +
        '<span class="wu-card-items">' + esc(itemsPreview) + '</span></div>' : '') +
      (badges.length ? '<div class="wu-card-metrics">' + badges.join('') + '</div>' : '') +
      '<div class="wu-card-author"><span>От: ' + esc(meta.created_by_name || 'Офис') +
      (meta.customer ? ' · ' + esc(meta.customer) : '') + '</span></div>';
    return strip;
  }

  function buildFilesChips(files) {
    if (!files?.length) return null;
    const wrap = document.createElement('div');
    wrap.className = 'wu-files-grid';
    wrap.style.marginTop = '6px';
    wrap.innerHTML = files.map(f =>
      '<div class="wu-file-chip">' +
      '  <div class="wu-file-info">' +
      '    <span class="wu-file-tag">' + fileTag(f.mime, f.filename) + '</span>' +
      '    <span class="wu-file-name" title="' + esc(f.filename) + '">' + esc(f.filename) + '</span>' +
      '    <span class="wu-file-size">' + fmtSize(f.size_bytes) + '</span>' +
      '  </div>' +
      '  <div class="wu-file-acts">' +
      '    <span role="button" tabindex="0" class="btn pri xs" data-wu-open="' + esc(f.id) + '" data-wu-fname="' + esc(f.filename) + '">Открыть</span>' +
      '    <span role="button" tabindex="0" class="btn ghost xs" data-wu-dl="' + esc(f.id) + '" data-wu-fname="' + esc(f.filename) + '">Скачать</span>' +
      '  </div>' +
      '</div>'
    ).join('');
    wrap.addEventListener('keydown', e => {
      if ((e.key === 'Enter' || e.key === ' ') && e.target.closest('[data-wu-open],[data-wu-dl]')) {
        e.preventDefault(); e.stopPropagation(); e.target.click();
      }
    });
    wrap.addEventListener('click', e => {
      const openBtn = e.target.closest('[data-wu-open]');
      if (openBtn) { e.stopPropagation(); e.preventDefault(); return openUploadFile(openBtn.dataset.wuOpen, openBtn.dataset.wuFname, false); }
      const dlBtn = e.target.closest('[data-wu-dl]');
      if (dlBtn) { e.stopPropagation(); e.preventDefault(); return openUploadFile(dlBtn.dataset.wuDl, dlBtn.dataset.wuFname, true); }
    });
    return wrap;
  }

  // A marketplace job already has a route. Show its owner, never offer a second handoff.
  function showMarketplace(card, jobId) {
    const trip = marketplaceJob(jobId);
    if (!trip) return false;
    const channel = card.querySelector('.field-channel, .oc-tag');
    if (channel && trip.channel) channel.textContent = trip.channel;
    const header = card.querySelector('.detail-head, .field-open-card, .oc-number') || card.querySelector('.ocard-top');
    const title = header?.querySelector('h2, .pill.cb');
    if (title && trip.cb) title.textContent = trip.cb;
    const ref = header?.textContent || '';
    const waiting = trip.managed && !trip.ownerName;
    const ship = card.querySelector('[data-field-step="shipped"], [data-wh-act="shipped"]');
    if (ship && waiting) {
      ship.disabled = true;
      ship.dataset.awaitingCourier = '';
      ship.textContent = 'Ждём курьера';
      ship.classList.replace('ok', 'ghost');
      const tip = card.querySelector('.field-tip');
      if (tip) tip.textContent = 'После назначения сверьте имя курьера перед выдачей.';
    }
    let strip = card.querySelector('[data-wu-market]');
    if (!strip) {
      strip = document.createElement('span');
      strip.className = 'wu-card-strip';
      strip.dataset.wuMarket = jobId;
      strip.style.overflowWrap = 'anywhere';
      if (header) header.after(strip); else card.prepend(strip);
    }
    const ids = [
      !channel && trip.channel,
      trip.number && !ref.includes('№ ' + trip.number) && '№ ' + trip.number,
      trip.cb && !ref.includes(trip.cb) && trip.cb,
    ].filter(Boolean);
    if (trip.ownerName) ids.push('Курьер · ' + trip.ownerName);
    else if ((!waiting || !ship) && !['shipped','cancelled','returned'].includes(trip.state)) {
      ids.push(waiting ? 'Ждём курьера' : 'Курьер не назначен');
    }
    strip.textContent = ids.join(' · ');
    if (!ids.length) strip.remove();
    return true;
  }

  // Enhance Office 'Склады' tab (#pane-assembly)
  function enhanceAssemblyPane(pane) {
    if (!pane || !getState()?.live) return;
    const office = isOffice();
    if (office) {
      const cap = pane.querySelector('.ct-caption');
      if (cap && !cap.querySelector('[data-wu-create]')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn pri sm wu-bar-btn';
        btn.dataset.wuCreate = '1';
        btn.textContent = '+ Создать заказ на сборку';
        btn.onclick = () => openUploadModal();
        cap.appendChild(btn);
      }
    }

    const jobs = getState()?.rawJobs || [];
    const jobById = new Map(jobs.map(j => [j.id, j]));
    for (const card of pane.querySelectorAll('.oc-job[data-job-id]')) {
      if (card.querySelector('.wu-asm-done')) continue;
      const job = jobById.get(card.dataset.jobId);
      if (!job) continue;
      if (office) window.AlmalyViews.addJobExceptions(card, job);
      if (showMarketplace(card, job.id)) continue;
      const meta = uploadMap[job.id];
      // Meta loads asynchronously. Do not freeze the card before the list arrives,
      // otherwise the edit button and the "changed by office" badge never appear.
      if (!meta && loadedEpoch < 0) continue;

      const marker = document.createElement('span');
      marker.className = 'wu-asm-done';
      marker.hidden = true;
      card.appendChild(marker);

      if (meta) {
        card.appendChild(buildCardStrip(meta));
        const note = buildUpdatedNote(meta);
        if (note) card.appendChild(note);
        const chips = buildFilesChips(meta.files);
        if (chips) card.appendChild(chips);
        if (office && EDITABLE_STATES.has(job.state) && !card.querySelector('[data-wu-edit]')) {
          const row = document.createElement('div');
          row.className = 'wu-card-handoff-row';
          row.appendChild(makeEditButton(job.id));
          card.appendChild(row);
        }
      }

      if (meta?.handoff) {
        const h = meta.handoff;
        const hinfo = document.createElement('div');
        hinfo.className = 'wu-handoff-card';
        hinfo.innerHTML =
          '<div class="wu-detail-title"><span>Передан курьеру · ' + esc(h.courier_name) + '</span>' +
          (office ? '<button type="button" class="btn ghost xs" data-wu-go-hand="' + esc(job.id) + '">Изменить</button>' : '') + '</div>' +
          '<div style="font-size:12.5px;text-align:left"><b>' + esc(h.address) + '</b> · ' +
          (h.unloading ? 'С разгрузкой' : 'Без разгрузки') + ' · <b>' + Number(h.price_rub || 0).toLocaleString('ru-RU') + ' ₽</b></div>';
        hinfo.addEventListener('click', e => {
          const b = e.target.closest('[data-wu-go-hand]');
          if (b) { e.stopPropagation(); e.preventDefault(); openHandoffModal(job.id); }
        });
        card.appendChild(hinfo);
      } else if (!meta?.packs_review && office && (job.state === 'packed' || job.state === 'shipped')) {
        const row = document.createElement('div');
        row.className = 'wu-card-handoff-row';
        const hbtn = document.createElement('button');
        hbtn.type = 'button';
        hbtn.className = 'btn pri sm';
        hbtn.dataset.wuGoHand = job.id;
        hbtn.textContent = 'Передать курьеру';
        hbtn.onclick = e => { e.stopPropagation(); e.preventDefault(); openHandoffModal(job.id); };
        row.appendChild(hbtn);
        card.appendChild(row);
      }
    }
  }

  // Enhance Warehouse worker 'Склады' tab (#pane-warehouse)
  function enhanceWarehousePane() {
    const pane = document.getElementById('pane-warehouse');
    if (!pane || !getState()?.live) return;

    const office = isOffice();
    const rawJobs = window.AlmalyViews?.hooks?.getRawJobs?.() || [];
    const jobById = new Map(rawJobs.map(j => [j.id, j]));

    if (office) {
      const chips = pane.querySelector('.bar .chips');
      if (chips && !chips.querySelector('[data-wu-create]')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn pri sm wu-bar-btn';
        btn.dataset.wuCreate = '1';
        btn.textContent = '+ Создать заказ на сборку';
        btn.onclick = () => openUploadModal();
        btn.style.marginLeft = 'auto';
        chips.appendChild(btn);
      }
    }

    for (const card of pane.querySelectorAll('.ocard[data-entity-id]')) {
      const jobId = card.dataset.entityId;
      const job = jobById.get(jobId);
      const meta = uploadMap[jobId];
      if (!job || showMarketplace(card, jobId)) continue;
      protectIssue(card, meta);

      if (meta && !card.querySelector('.wu-card-strip')) {
        const strip = buildCardStrip(meta);
        const foot = card.querySelector('.ocard-foot') || card.querySelector('.field-actions');
        if (foot) foot.before(strip); else card.appendChild(strip);
      }
      if (meta?.updated_at && !card.querySelector('.wu-updated')) {
        const note = buildUpdatedNote(meta);
        const strip = card.querySelector('.wu-card-strip');
        if (note && strip) strip.after(note);
        else if (note) card.appendChild(note);
      }
      if (meta && office && EDITABLE_STATES.has(job.state) && !card.querySelector('[data-wu-edit]')) {
        const row = document.createElement('div');
        row.className = 'wu-card-handoff-row';
        row.appendChild(makeEditButton(jobId));
        card.appendChild(row);
      }

      if (!meta?.packs_review && office && (job.state === 'packed' || job.state === 'shipped') && !card.querySelector('[data-wu-card-handoff]')) {
        const row = document.createElement('div');
        row.className = 'wu-card-handoff-row';
        const hbtn = document.createElement('button');
        hbtn.type = 'button';
        hbtn.className = meta?.handoff ? 'btn ghost xs' : 'btn pri xs';
        hbtn.dataset.wuCardHandoff = jobId;
        hbtn.textContent = meta?.handoff ? ('Курьер: ' + meta.handoff.courier_name + ' (изменить)') : 'Передать курьеру';
        hbtn.onclick = e => { e.stopPropagation(); openHandoffModal(jobId); };
        row.appendChild(hbtn);
        card.appendChild(row);
      }
    }

    const selId = window.AlmalyViews?.selectedJobId;
    const detailCard = pane.querySelector('.crm-right .detail-card');
    if (selId && detailCard && showMarketplace(detailCard, selId)) return;
    if (loadedEpoch < 0 && !uploadMap[selId]) return;
    if (selId && detailCard) protectIssue(detailCard, uploadMap[selId]);
    if (selId && detailCard && !detailCard.querySelector('[data-wu-detail-done]')) {
      const marker = document.createElement('span');
      marker.dataset.wuDetailDone = selId; marker.hidden = true;
      detailCard.appendChild(marker);

      const job = jobById.get(selId);
      const meta = uploadMap[selId];
      const anchor = detailCard.querySelector('.facts') || detailCard.querySelector('.detail-head');

      if (meta) {
        const p = meta.parsed || {};
        const items = p.items || [];
        const itemsHtml = items.map(it => {
          const sub = [it.sku !== it.name && it.name && it.sku, it.format, it.m2 ? amount(it.m2) + ' м²' : '', it.weight_kg ? amount(it.weight_kg) + ' кг' : ''].filter(Boolean).join(' · ');
          return '<div class="wu-item-row"><div><div class="wu-item-name">' + esc(it.name || it.sku) + '</div>' +
            '<div class="wu-item-meta">' + esc(sub) + '</div></div>' +
            '<div class="wu-item-qty">' + esc(quantityLabel(it) || '—') + '</div></div>';
        }).join('');

        const box = document.createElement('div');
        box.className = 'wu-detail-box';
        if (items.length || meta.packs_review) box.classList.add('wu-has-cargo');
        const metrics = [['Упаковки', p.total_packs, ' уп'], ['Площадь', p.total_m2, ' м²'], ['Вес', p.total_weight_kg, ' кг'], ['Форматы', p.formats?.join(', '), '']]
          .filter(([, value]) => value)
          .map(([label, value, unit]) => '<div class="wu-kpi"><small>' + label + '</small><b>' + (unit ? amount(value) + unit : esc(value)) + '</b></div>').join('');
        box.innerHTML =
          '<div class="wu-detail-title"><span>Состав заказа' + (meta.cb_number ? ' · ' + esc(meta.cb_number) : '') + '</span>' +
          '<span>Создал: ' + esc(meta.created_by_name || 'Офис') + '</span></div>' +
          (meta.customer ? '<div style="font-size:13px"><b>Клиент:</b> ' + esc(meta.customer) + '</div>' : '') +
          (meta.packs_review ? reviewNote(meta) : (metrics ? '<div class="wu-kpis">' + metrics + '</div>' : '') +
          (itemsHtml ? '<div class="wu-items-list">' + itemsHtml + '</div>' : ''));
        const chips = buildFilesChips(meta.files);
        if (chips) {
          const ft = document.createElement('div');
          ft.className = 'wu-detail-title';
          ft.innerHTML = '<span>Прикреплённые файлы (' + meta.files.length + ')</span>';
          box.appendChild(ft);
          box.appendChild(chips);
        }
        const note = buildUpdatedNote(meta);
        if (note) box.appendChild(note);
        if (office && job && EDITABLE_STATES.has(job.state)) {
          const erow = document.createElement('div');
          erow.className = 'wu-card-handoff-row';
          erow.appendChild(makeEditButton(selId));
          box.appendChild(erow);
        }
        if (anchor) anchor.after(box); else detailCard.appendChild(box);
        if (chips) {
          const stale = detailCard.querySelector(':scope > .detail-box + div');
          if (stale?.firstElementChild?.textContent === 'Накладная 1С (PDF)') stale.hidden = true;
        }
      }

      if (meta?.handoff) {
        const h = meta.handoff;
        const hcard = document.createElement('div');
        hcard.className = 'wu-handoff-card';
        hcard.innerHTML =
          '<div class="wu-detail-title"><span>Передан курьеру · ' + esc(h.courier_name) + '</span>' +
          (office ? '<button type="button" class="btn ghost xs" data-wu-rehand>Изменить</button>' : '') + '</div>' +
          '<div style="font-size:13px;display:grid;gap:4px">' +
          '  <div><b>Адрес:</b> ' + esc(h.address) + '</div>' +
          '  <div><b>Условия:</b> ' + (h.unloading ? 'С разгрузкой' : 'Без разгрузки') + ' · <b>' + Number(h.price_rub || 0).toLocaleString('ru-RU') + ' ₽</b></div>' +
          (h.phone ? '<div><b>Телефон:</b> ' + esc(h.phone) + '</div>' : '') +
          (h.comment ? '<div><b>Комментарий:</b> ' + esc(h.comment) + '</div>' : '') +
          '</div>';
        const reBtn = hcard.querySelector('[data-wu-rehand]');
        if (reBtn) reBtn.onclick = () => openHandoffModal(selId);
        if (anchor) anchor.after(hcard); else detailCard.appendChild(hcard);
      } else if (!meta?.packs_review && office && job && (job.state === 'packed' || job.state === 'shipped')) {
        const cta = document.createElement('div');
        cta.className = 'wu-handoff-cta';
        cta.innerHTML =
          '<div><b style="font-size:13.5px">Заказ собран на складе</b>' +
          '<div style="font-size:12px;color:var(--mut)">Укажите адрес, разгрузку, цену и курьера</div></div>' +
          '<button type="button" class="btn pri sm" data-wu-go-hand>Передать курьеру</button>';
        cta.querySelector('[data-wu-go-hand]').onclick = () => openHandoffModal(selId);
        if (anchor) anchor.after(cta); else detailCard.appendChild(cta);
      }
    }
  }


  const EDITABLE_STATES = new Set(['new', 'accepted', 'picking', 'packed', 'issue']);

  function fmtUpdated(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleString('ru-RU', {
      timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'
    });
  }

  function buildUpdatedNote(meta) {
    if (!meta?.updated_at) return null;
    const note = document.createElement('div');
    note.className = 'wu-updated';
    const who = meta.updated_by_name || 'Офис';
    const what = meta.last_change || 'данные заказа';
    note.innerHTML =
      '<span class="wu-updated-badge">Изменён офисом · ' + esc(fmtUpdated(meta.updated_at)) + '</span>' +
      '<span class="wu-updated-text">' + esc(who) + ': ' + esc(what) + '</span>';
    return note;
  }

  function makeEditButton(jobId) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn ghost sm wu-edit-btn';
    btn.dataset.wuEdit = jobId;
    btn.textContent = 'Изменить заказ';
    btn.onclick = e => { e.stopPropagation(); e.preventDefault(); openEditModal(jobId); };
    return btn;
  }

  async function uploadResponse(resp) {
    const data = await resp.json().catch(() => ({}));
    if (resp.ok) return data;
    const detail = typeof data.detail === 'string' ? data.detail : data.detail?.code || data.detail?.message;
    const error = new Error(detail || resp.statusText || 'Ошибка загрузки');
    error.status = resp.status;
    throw error;
  }

  function uploadErrorText(err) {
    const raw = String(err?.message || err?.detail || '');
    const map = {
      warehouse_upload_exists: 'Заказ на сборку по этим документам уже создан. Откройте его и нажмите «Изменить заказ», чтобы добавить файл.',
      warehouse_documents_mismatch: 'Номера в документах не совпадают. Оставьте накладную и упаковочный лист одного заказа.',
      warehouse_totals_conflict: 'Сначала сохраните PDF без ручной правки состава и итогов. Затем откройте заказ и сверьте упаковки, площадь и вес.',
      warehouse_packs_review: 'Перед выдачей сверьте упаковки, площадь и вес с оригиналами',
      shipment_items_locked: 'Позиции связаны с рейсом. Выдача приостановлена. Передайте координатору номер ЦБ и оба документа для совместной сверки задания и рейса. Не создавайте повторный заказ.',
      invalid_total_packs: 'Введите целое число упаковок',
      job_not_editable: 'Заказ уже отгружен или отменён — изменить его нельзя',
      files_required: 'В заказе должен остаться хотя бы один файл',
      file_not_found: 'Файл уже удалён, обновите страницу',
      warehouse_not_found: 'Склад не найден',
      too_many_files: 'Слишком много файлов',
      forbidden: 'Создавать и изменять заказы на сборку может только офис',
    };
    for (const [k, v] of Object.entries(map)) if (raw.includes(k)) return v;
    return window.AlmalyApi?.friendlyError?.(err) || raw || 'Не удалось сохранить изменения';
  }

  function openEditModal(jobId) {
    const meta = uploadMap[jobId];
    if (!meta) { toast('Данные заказа ещё не загружены'); return; }
    closeWuModal();
    const jobs = [
      ...(getState()?.rawJobs || []),
      ...(window.AlmalyViews?.hooks?.getRawJobs?.() || []),
    ];
    const job = jobs.find(j => j.id === jobId) || {};
    const warehouses = window.AlmalyViews?.hooks?.getWarehouses?.() || getState()?.warehouses || [];
    const currentWh = job.warehouse_id || '';
    const parsed = meta.parsed || {};
    const removed = new Set();
    const added = [];

    const whOptions = warehouses.map(w =>
      '<option value="' + esc(w.id) + '"' + (w.id === currentWh ? ' selected' : '') + '>' + esc(w.name || w.code) + '</option>'
    ).join('');

    const items = parsed.items || [];
    const itemsHtml = items.length
      ? '<div class="wu-edit-items">' + items.map((it, i) =>
          '<div class="wu-item-row"><div><div class="wu-item-name">' + esc(it.name || it.sku || 'Позиция') + '</div>' +
          '<div class="wu-item-meta">' + esc([it.sku, it.format].filter(Boolean).join(' · ')) + '</div></div>' +
          (meta.packs_review ? '<label class="wu-pack-label">Уп.<input type="number" inputmode="numeric" min="0" step="1" data-wu-pack="' + i + '" value="' +
            esc(it.packs || (it.pieces || it.pallets ? '0' : '')) + '" aria-label="Упаковок в позиции ' + (i + 1) + '"></label>' :
            '<div class="wu-item-qty">' + esc(quantityLabel(it) || '—') + '</div>') + '</div>'
        ).join('') + '</div>'
      : '<div class="wu-edit-empty">Позиции появятся после разбора PDF</div>';

    const back = document.createElement('div');
    back.className = 'wu-modal-back';
    back.innerHTML = [
      '<div class="wu-modal wu-edit-modal" role="dialog" aria-modal="true" aria-labelledby="wuEditTitle">',
      '  <div class="wu-modal-head">',
      '    <h3 id="wuEditTitle">Изменить заказ' + (meta.cb_number ? ' · ' + esc(meta.cb_number) : '') + '</h3>',
      '    <button type="button" class="wu-close" data-wu-close aria-label="Закрыть">×</button>',
      '  </div>',
      '  <div class="wu-edit-grid">',
      '    <div class="wu-field"><label for="wuEditWh">Склад</label><select id="wuEditWh">' + whOptions + '</select></div>',
      '    <div class="wu-field"><label for="wuEditCb">Номер ЦБ</label><input id="wuEditCb" maxlength="64" value="' + esc(meta.cb_number || '') + '"></div>',
      '  </div>',
      '  <div class="wu-field"><label for="wuEditCustomer">Клиент</label><input id="wuEditCustomer" maxlength="160" value="' + esc(meta.customer || '') + '"></div>',
      '  <div class="wu-field"><label for="wuEditComment">Комментарий для склада</label><textarea id="wuEditComment" rows="2" maxlength="2000">' + esc(meta.comment || '') + '</textarea></div>',
      meta.packs_review ? reviewNote(meta) : '',
      '  <div class="wu-edit-grid wu-edit-totals">',
      '    <div class="wu-field"><label for="wuEditPacks">Упаковки</label><input id="wuEditPacks" inputmode="decimal" value="' + esc(parsed.total_packs || '') + '"></div>',
      '    <div class="wu-field"><label for="wuEditM2">м²</label><input id="wuEditM2" inputmode="decimal" value="' + esc(parsed.total_m2 || '') + '"></div>',
      '    <div class="wu-field"><label for="wuEditKg">Вес, кг</label><input id="wuEditKg" inputmode="decimal" value="' + esc(parsed.total_weight_kg || '') + '"></div>',
      '  </div>',
      '  <div class="wu-field"><label>Позиции</label>' + itemsHtml + '</div>',
      meta.packs_review && items.length ? '<div class="wu-review-help">Укажите упаковки для каждой позиции. Для повтора укажите 0. Введите общую площадь в м² и вес в кг по оригиналу. Не складывайте итоги двух документов.</div>' +
        '<label><input id="wuConfirmPacks" type="checkbox"> Сверил состав с оригиналами</label>' : '',
      '  <div class="wu-field"><label>Прикреплённые файлы</label><div class="wu-edit-files" data-wu-edit-files></div></div>',
      '  <div class="wu-dropzone" data-wu-edit-drop tabindex="0">',
      '    <strong>Добавить документы или фото</strong>',
      '    <small>Прикрепите накладную и упаковочный лист вместе или добавьте недостающий PDF. Для этого заказа будет один итог по упаковкам, площади и весу.</small>',
      '    <input type="file" multiple accept=".pdf,image/*,.xlsx,.xls,.doc,.docx,.txt" data-wu-edit-input hidden>',
      '  </div>',
      '  <div class="wu-picked-list" data-wu-edit-added></div>',
      '  <div class="wu-err" data-wu-err role="alert"></div>',
      '  <div class="wu-modal-foot">',
      '    <button type="button" class="btn ghost" data-wu-close>Отмена</button>',
      '    <button type="button" class="btn pri" data-wu-edit-save>Сохранить изменения</button>',
      '  </div>',
      '</div>'
    ].join('\n');
    document.body.appendChild(back);
    activeModal = back;

    const filesBox = back.querySelector('[data-wu-edit-files]');
    const addedBox = back.querySelector('[data-wu-edit-added]');
    const drop = back.querySelector('[data-wu-edit-drop]');
    const input = back.querySelector('[data-wu-edit-input]');
    const errEl = back.querySelector('[data-wu-err]');
    const saveBtn = back.querySelector('[data-wu-edit-save]');

    function renderExisting() {
      const files = meta.files || [];
      filesBox.innerHTML = files.map(f => {
        const gone = removed.has(f.id);
        return '<div class="wu-file-chip' + (gone ? ' wu-file-removed' : '') + '">' +
          '<div class="wu-file-info">' +
          '<span class="wu-file-tag">' + fileTag(f.mime, f.filename) + '</span>' +
          '<span class="wu-file-name" title="' + esc(f.filename) + '">' + esc(f.filename) + (gone ? ' · будет удалён' : '') + '</span>' +
          '<span class="wu-file-size">' + fmtSize(f.size_bytes) + '</span></div>' +
          '<div class="wu-file-acts">' +
          (!gone ? '<button type="button" class="btn ghost xs" data-wu-view="' + esc(f.id) + '">Открыть</button>' : '') +
          (gone
            ? '<button type="button" class="btn ghost xs" data-wu-restore="' + esc(f.id) + '">Вернуть</button>'
            : '<button type="button" class="btn ghost xs wu-del" data-wu-remove="' + esc(f.id) + '">Удалить</button>') +
          '</div></div>';
      }).join('') || '<div class="wu-edit-empty">Файлов нет</div>';
    }

    function renderAdded() {
      addedBox.innerHTML = added.map((f, idx) =>
        '<div class="wu-picked-row"><div class="wu-file-info">' +
        '<span class="wu-file-tag">' + fileTag(f.type, f.name) + '</span>' +
        '<span class="wu-file-name">' + esc(f.name) + '</span>' +
        '<span class="wu-file-size">' + fmtSize(f.size) + '</span></div>' +
        '<button type="button" class="btn ghost xs" data-wu-drop-added="' + idx + '">Убрать</button></div>'
      ).join('');
    }

    function addFiles(fileList) {
      for (const f of fileList || []) added.push(f);
      renderAdded();
    }

    renderExisting();
    filesBox.addEventListener('click', e => {
      const view = e.target.closest('[data-wu-view]');
      if (view) return openUploadFile(view.dataset.wuView, '', false);
      const rm = e.target.closest('[data-wu-remove]');
      if (rm) { removed.add(rm.dataset.wuRemove); renderExisting(); return; }
      const rs = e.target.closest('[data-wu-restore]');
      if (rs) { removed.delete(rs.dataset.wuRestore); renderExisting(); }
    });
    addedBox.addEventListener('click', e => {
      const b = e.target.closest('[data-wu-drop-added]');
      if (!b) return;
      added.splice(Number(b.dataset.wuDropAdded), 1);
      renderAdded();
    });
    drop.addEventListener('click', () => input.click());
    drop.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
    input.addEventListener('change', () => { addFiles(input.files); input.value = ''; });
    ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
    ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
    drop.addEventListener('drop', e => addFiles(e.dataTransfer?.files));
    back.querySelectorAll('[data-wu-close]').forEach(b => b.onclick = () => closeWuModal());
    back.addEventListener('click', e => { if (e.target === back) closeWuModal(); });

    saveBtn.onclick = async () => {
      if (saveBtn.disabled) return;
      errEl.textContent = '';
      const left = (meta.files || []).filter(f => !removed.has(f.id)).length + added.length;
      if (left < 1) { errEl.textContent = 'В заказе должен остаться хотя бы один файл'; return; }
      const fd = new FormData();
      fd.append('warehouse_id', back.querySelector('#wuEditWh').value || '');
      // Unchanged values would override the fields parsed from the new PDF.
      for (const [field, selector] of [['cb_number', '#wuEditCb'], ['customer', '#wuEditCustomer']]) {
        const input = back.querySelector(selector);
        if (input.value.trim() !== input.defaultValue.trim()) fd.append(field, input.value.trim());
      }
      fd.append('comment', back.querySelector('#wuEditComment').value);
      const packs = back.querySelector('#wuEditPacks').value.trim();
      const m2 = back.querySelector('#wuEditM2').value.trim();
      const kg = back.querySelector('#wuEditKg').value.trim();
      const confirm = back.querySelector('#wuConfirmPacks');
      const inputs = [...back.querySelectorAll('[data-wu-pack]')];
      const changed = inputs.some(input => input.value !== input.defaultValue);
      if (confirm && !confirm.checked && changed) {
        errEl.textContent = 'Подтвердите сверку состава с оригиналами'; return;
      }
      if (confirm?.checked) {
        if (added.length || removed.size) { errEl.textContent = 'Сначала сохраните файлы, затем сверьте состав'; return; }
        if (inputs.some(input => !input.value || !input.validity.valid)) {
          errEl.textContent = 'Заполните все количества. Для дубля укажите 0'; return;
        }
        const reviewed = items.map((item, i) => {
          const n = Number(inputs[i].value);
          return n === item.packs ? item : {...item, packs: n, m2: 0, weight_kg: 0};
        }).filter(item => item.packs || item.pieces || item.pallets);
        if (!reviewed.length || reviewed.reduce((sum, item) => sum + item.packs, 0) !== Number(packs)) {
          errEl.textContent = 'Сумма по позициям должна совпадать с итогом упаковок'; return;
        }
        fd.append('items', JSON.stringify(reviewed));
      }
      if (packs !== String(parsed.total_packs || '') || confirm?.checked) fd.append('total_packs', packs);
      if (m2 !== String(parsed.total_m2 || '') || confirm?.checked) fd.append('total_m2', m2);
      if (kg !== String(parsed.total_weight_kg || '') || confirm?.checked) fd.append('total_weight_kg', kg);
      if (removed.size) fd.append('remove_file_ids', JSON.stringify([...removed]));
      for (const f of added) fd.append('files', f, f.name);
      saveBtn.disabled = true;
      saveBtn.textContent = 'Сохраняем…';
      try {
        const resp = await fetch(apiBase() + '/api/company/warehouse/upload-orders/' + encodeURIComponent(jobId) + '/update', {
          method: 'POST',
          headers: authHeaders(),
          credentials: 'same-origin',
          body: fd,
        });
        const data = await uploadResponse(resp);
        if (data?.meta?.job_id) uploadMap[data.meta.job_id] = data.meta;
        closeWuModal();
        await syncLive();
        await loadUploadMeta(true);
        rerenderActiveWarehouseViews(jobId);
        if (data.changed === false) {
          toast(added.some(f => fileTag(f.type, f.name) === 'PDF') ? 'PDF уже прикреплён. Заказ не изменился' : 'Изменений нет');
        } else {
          toast(data.meta?.packs_review ? 'Заказ сохранён. Сверьте упаковки, площадь и вес' : 'Заказ изменён, склад уведомлён');
        }
      } catch (err) {
        errEl.textContent = uploadErrorText(err);
        saveBtn.disabled = false;
        saveBtn.textContent = 'Сохранить изменения';
      }
    };
  }

  function installHooks() {
    const views = window.AlmalyViews;
    if (views && typeof views.renderWarehouse === 'function' && !views._wuHooked) {
      views._wuHooked = true;
      const origWh = views.renderWarehouse.bind(views);
      views.renderWarehouse = function (...args) {
        const res = origWh(...args);
        if (getState()?.live && isWarehouseOrOffice()) {
          const epoch = window.AlmalyApi?.getSessionEpoch?.() ?? 0;
          if (loadedEpoch !== epoch || loadedJobs !== getState().rawJobs) loadUploadMeta(false).then(() => enhanceWarehousePane());
          enhanceWarehousePane();
        }
        return res;
      };
    }
    if (typeof window.companyAssembly === 'function' && !window.companyAssembly._wuHooked) {
      const origAsm = window.companyAssembly;
      const wrapped = function (pane) {
        const res = origAsm(pane);
        if (getState()?.live && isWarehouseOrOffice()) {
          const epoch = window.AlmalyApi?.getSessionEpoch?.() ?? 0;
          if (loadedEpoch !== epoch || loadedJobs !== getState().rawJobs) {
            loadUploadMeta(false).then(() => enhanceAssemblyPane(pane));
          }
          enhanceAssemblyPane(pane);
          const container = pane?.querySelector('.oc-jobs');
          if (container && !container._wuObs) {
            container._wuObs = new MutationObserver(() => enhanceAssemblyPane(pane));
            container._wuObs.observe(container, { childList: true });
          }
        }
        return res;
      };
      wrapped._wuHooked = true;
      window.companyAssembly = wrapped;
    }
  }

  window.openWarehouseUploadOrder = openUploadModal;
  window.openWarehouseHandoffCourier = openHandoffModal;
  window.openWarehouseEditOrder = openEditModal;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', installHooks);
  else installHooks();
  setTimeout(installHooks, 200);
})();
