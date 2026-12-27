/* Transfer packing-list upload & parsed detail UI */
(function () {
  'use strict';

  const OFFICE_ROLES = new Set(['director', 'operations', 'coordinator']);
  let metaMap = {};
  let loadedEpoch = -1;
  let loadingPromise = null;

  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function getState() {
    return window.state || null;
  }

  function toast(msg) {
    if (typeof window.toast === 'function') window.toast(msg);
    else if (window.AlmalyOps?.hooks?.toast) window.AlmalyOps.hooks.toast(msg);
  }

  function isOffice() {
    const me = window.AlmalyOps?.hooks?.getMe?.() || window.AlmalyViews?.hooks?.getMe?.() || getState()?.me;
    const roles = me?.roles || [];
    return roles.some(r => OFFICE_ROLES.has(r));
  }

  function isWarehouseOrOffice() {
    const me = window.AlmalyOps?.hooks?.getMe?.() || window.AlmalyViews?.hooks?.getMe?.() || getState()?.me;
    const roles = me?.roles || [];
    return roles.some(r => OFFICE_ROLES.has(r) || r === 'warehouse');
  }

  function authHeaders() {
    const tok = window.AlmalyApi?.getToken?.() || localStorage.getItem('almaly_crm_token') || '';
    const hdr = {};
    if (tok) hdr['Authorization'] = 'Bearer ' + tok;
    const preview = window.AlmalyApi?.getPreview?.();
    if (preview) hdr['X-CRM-Preview'] = preview;
    return hdr;
  }

  function apiBase() {
    return (window.AlmalyApi?.getBaseUrl?.() || '').replace(/\/+$/, '');
  }

  function fmtSize(bytes) {
    const n = Number(bytes || 0);
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' МБ';
    if (n >= 1024) return Math.round(n / 1024) + ' КБ';
    return n + ' Б';
  }

  function fileTag(mime, name) {
    const lo = String(name || '').toLowerCase();
    if (mime === 'application/pdf' || lo.endsWith('.pdf')) return 'PDF';
    if ((mime || '').startsWith('image/') || /\.(png|jpe?g|webp|heic)$/i.test(lo)) return 'IMG';
    return 'DOC';
  }

  function todayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return y + '-' + m + '-' + day;
  }

  async function loadTransferMeta(force) {
    const epoch = window.AlmalyApi?.getSessionEpoch?.() ?? 0;
    if (!force && loadedEpoch === epoch && !loadingPromise) return metaMap;
    if (loadingPromise) return loadingPromise;
    loadingPromise = (async () => {
      try {
        const resp = await fetch(apiBase() + '/api/company/transfers/upload-meta', {
          headers: authHeaders(),
          credentials: 'same-origin'
        });
        if (!resp.ok) return metaMap;
        const res = await resp.json();
        if ((window.AlmalyApi?.getSessionEpoch?.() ?? 0) === epoch) {
          metaMap = res?.items || {};
          loadedEpoch = epoch;
        }
      } catch {
        // Best-effort
      } finally {
        loadingPromise = null;
      }
      return metaMap;
    })();
    return loadingPromise;
  }

  async function openTransferFile(fileId, filename, download) {
    try {
      const url = apiBase() + '/api/company/transfers/upload-files/' + encodeURIComponent(fileId) + (download ? '?download=1' : '');
      const resp = await fetch(url, { headers: authHeaders(), credentials: 'same-origin' });
      if (!resp.ok) throw new Error('Не удалось загрузить файл (' + resp.status + ')');
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      if (download) {
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = filename || 'file';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 60000);
      } else {
        const win = window.open(objUrl, '_blank', 'noopener,noreferrer');
        if (!win) {
          const a = document.createElement('a');
          a.href = objUrl;
          a.download = filename || 'file';
          a.click();
        }
        setTimeout(() => URL.revokeObjectURL(objUrl), 120000);
      }
    } catch (err) {
      toast(err?.message || 'Ошибка открытия файла');
    }
  }

  function closeTuModal() {
    document.getElementById('tuModalBack')?.remove();
  }

  function getWarehouses() {
    const whs = window.AlmalyOps?.hooks?.getWarehouses?.() || window.AlmalyViews?.hooks?.getWarehouses?.() || getState()?.warehouses || [];
    if (whs.length) return whs;
    return [
      { id: 'balashikha', code: 'balashikha', name: 'Балашиха' },
      { id: 'tver', code: 'tver', name: 'Тверь' }
    ];
  }

  function openTransferUploadModal() {
    closeTuModal();
    const warehouses = getWarehouses();
    const bal = warehouses.find(w => w.code === 'balashikha') || warehouses[0];
    const tver = warehouses.find(w => w.code === 'tver' && w.id !== bal?.id) || warehouses.find(w => w.id !== bal?.id) || warehouses[0];
    const picked = [];

    const back = document.createElement('div');
    back.id = 'tuModalBack';
    back.className = 'tu-modal-back';
    back.innerHTML =
      '<div class="tu-modal" role="dialog" aria-modal="true" aria-label="Создать перемещение по накладным">' +
      '  <div class="tu-modal-head">' +
      '    <h3>Перемещение по упаковочным накладным</h3>' +
      '    <button type="button" class="tu-close" data-tu-close aria-label="Закрыть">✕</button>' +
      '  </div>' +
      '  <div style="font-size:13px;color:var(--mut)">Прикрепите упаковочные накладные (PDF 1С/ЦБ, фото, документы). Артикулы, упаковки, м² и вес разберутся автоматически — вводить вручную не нужно.</div>' +
      '  <div class="tu-route-grid">' +
      '    <div class="tu-field">' +
      '      <label for="tuFromWh">Откуда (склад-отправитель)</label>' +
      '      <select id="tuFromWh">' +
             warehouses.map(w => '<option value="' + esc(w.id) + '"' + (bal && w.id === bal.id ? ' selected' : '') + '>' + esc(w.name) + '</option>').join('') +
      '      </select>' +
      '    </div>' +
      '    <button type="button" class="tu-swap-btn" id="tuSwapBtn" title="Поменять местами">⇄</button>' +
      '    <div class="tu-field">' +
      '      <label for="tuToWh">Куда (склад-получатель)</label>' +
      '      <select id="tuToWh">' +
             warehouses.map(w => '<option value="' + esc(w.id) + '"' + (tver && w.id === tver.id ? ' selected' : '') + '>' + esc(w.name) + '</option>').join('') +
      '      </select>' +
      '    </div>' +
      '  </div>' +
      '  <div class="tu-dropzone" id="tuDropzone">' +
      '    <strong>Перетащите файлы сюда или нажмите для выбора</strong>' +
      '    <small>Упаковочные накладные 1С/ЦБ (PDF), фото паллет и документы · до 12 файлов (до 16 МБ каждый)</small>' +
      '    <input type="file" id="tuFileInput" multiple accept=".pdf,image/*,.xlsx,.xls,.doc,.docx" hidden>' +
      '  </div>' +
      '  <div class="tu-picked-list" id="tuPickedList"></div>' +
      '  <div style="display:grid;grid-template-columns:1fr 1.6fr;gap:10px">' +
      '    <div class="tu-field">' +
      '      <label for="tuDate">Плановая дата</label>' +
      '      <input id="tuDate" type="date" value="' + esc(todayIso()) + '">' +
      '    </div>' +
      '    <div class="tu-field">' +
      '      <label for="tuComment">Комментарий (необязательно)</label>' +
      '      <input id="tuComment" type="text" placeholder="Водитель, срочность, пометка складу">' +
      '    </div>' +
      '  </div>' +
      '  <div class="tu-err" id="tuErr" hidden></div>' +
      '  <div class="tu-modal-foot">' +
      '    <button type="button" class="btn ghost sm" data-tu-close>Отмена</button>' +
      '    <button type="button" class="btn pri sm" id="tuSubmitBtn">Создать перемещение</button>' +
      '  </div>' +
      '</div>';

    document.body.appendChild(back);

    const fromSel = back.querySelector('#tuFromWh');
    const toSel = back.querySelector('#tuToWh');
    const swapBtn = back.querySelector('#tuSwapBtn');
    const dz = back.querySelector('#tuDropzone');
    const inp = back.querySelector('#tuFileInput');
    const listEl = back.querySelector('#tuPickedList');
    const errEl = back.querySelector('#tuErr');
    const submitBtn = back.querySelector('#tuSubmitBtn');

    function syncOtherSelect(changed, other) {
      if (warehouses.length < 2) return;
      if (changed.value === other.value) {
        const alt = warehouses.find(w => String(w.id) !== changed.value);
        if (alt) other.value = String(alt.id);
      }
    }
    fromSel.addEventListener('change', () => syncOtherSelect(fromSel, toSel));
    toSel.addEventListener('change', () => syncOtherSelect(toSel, fromSel));
    swapBtn.addEventListener('click', () => {
      const tmp = fromSel.value;
      fromSel.value = toSel.value;
      toSel.value = tmp;
    });

    function renderPicked() {
      listEl.innerHTML = picked.map((f, i) =>
        '<div class="tu-picked-row">' +
        '  <span><span class="tu-badge accent">' + esc(fileTag(f.type, f.name)) + '</span> ' +
        '  <strong>' + esc(f.name) + '</strong> <small style="color:var(--mut)">(' + esc(fmtSize(f.size)) + ')</small></span>' +
        '  <button type="button" class="btn ghost xs" data-tu-rm="' + i + '">Удалить</button>' +
        '</div>'
      ).join('');
      for (const b of listEl.querySelectorAll('[data-tu-rm]')) {
        b.onclick = () => {
          picked.splice(Number(b.dataset.tuRm), 1);
          renderPicked();
        };
      }
    }

    function addFiles(fileList) {
      for (const f of Array.from(fileList || [])) {
        if (picked.length >= 12) break;
        if (!picked.some(x => x.name === f.name && x.size === f.size)) picked.push(f);
      }
      errEl.hidden = true;
      renderPicked();
    }

    dz.onclick = () => inp.click();
    inp.onchange = () => { addFiles(inp.files); inp.value = ''; };
    dz.ondragover = e => { e.preventDefault(); dz.classList.add('drag'); };
    dz.ondragleave = () => dz.classList.remove('drag');
    dz.ondrop = e => { e.preventDefault(); dz.classList.remove('drag'); addFiles(e.dataTransfer?.files); };

    back.onclick = e => { if (e.target === back) closeTuModal(); };
    for (const c of back.querySelectorAll('[data-tu-close]')) c.onclick = closeTuModal;

    submitBtn.onclick = async () => {
      if (!picked.length) {
        errEl.textContent = 'Добавьте хотя бы один файл накладной (PDF или фото).';
        errEl.hidden = false;
        return;
      }
      if (fromSel.value === toSel.value) {
        errEl.textContent = 'Склад-отправитель и склад-получатель должны различаться.';
        errEl.hidden = false;
        return;
      }
      errEl.hidden = true;
      submitBtn.disabled = true;
      submitBtn.textContent = 'Разбираем и создаём…';
      try {
        const fd = new FormData();
        fd.append('from_warehouse', fromSel.value);
        fd.append('to_warehouse', toSel.value);
        const dt = back.querySelector('#tuDate')?.value;
        if (dt) fd.append('scheduled_on', dt);
        const cm = (back.querySelector('#tuComment')?.value || '').trim();
        if (cm) fd.append('comment', cm);
        for (const f of picked) fd.append('files', f, f.name);

        const resp = await fetch(apiBase() + '/api/company/transfers/upload', {
          method: 'POST',
          headers: authHeaders(),
          body: fd,
          credentials: 'same-origin'
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(data?.detail || ('Ошибка создания перемещения (' + resp.status + ')'));
        }
        const tid = data?.transfer?.id;
        if (tid && data?.meta) metaMap[tid] = data.meta;
        closeTuModal();
        toast('Перемещение создано по накладным (' + picked.length + ' файл.)');
        if (window.AlmalyOps?.syncMovesLive) {
          await window.AlmalyOps.syncMovesLive();
          if (tid) {
            window.AlmalyOps.selectedMoveId = tid;
            delete window.AlmalyOps.moveDetailsCache?.[tid];
          }
          await loadTransferMeta(true);
          window.AlmalyOps.renderMoves();
        }
      } catch (err) {
        errEl.textContent = err?.message || 'Не удалось создать перемещение';
        errEl.hidden = false;
        submitBtn.disabled = false;
        submitBtn.textContent = 'Создать перемещение';
      }
    };
  }

  function openAttachFilesModal(transferId, docLabel) {
    closeTuModal();
    const picked = [];
    const back = document.createElement('div');
    back.id = 'tuModalBack';
    back.className = 'tu-modal-back';
    back.innerHTML =
      '<div class="tu-modal" role="dialog" aria-modal="true" aria-label="Добавить файлы к перемещению">' +
      '  <div class="tu-modal-head">' +
      '    <h3>Добавить накладные · ' + esc(docLabel || 'Перемещение') + '</h3>' +
      '    <button type="button" class="tu-close" data-tu-close aria-label="Закрыть">✕</button>' +
      '  </div>' +
      '  <div class="tu-dropzone" id="tuDropzone">' +
      '    <strong>Выберите или перетащите файлы</strong>' +
      '    <small>PDF 1С/ЦБ, фото отгрузки или документы · до 12 файлов</small>' +
      '    <input type="file" id="tuFileInput" multiple accept=".pdf,image/*,.xlsx,.xls,.doc,.docx" hidden>' +
      '  </div>' +
      '  <div class="tu-picked-list" id="tuPickedList"></div>' +
      '  <div class="tu-err" id="tuErr" hidden></div>' +
      '  <div class="tu-modal-foot">' +
      '    <button type="button" class="btn ghost sm" data-tu-close>Отмена</button>' +
      '    <button type="button" class="btn pri sm" id="tuSubmitBtn">Загрузить файлы</button>' +
      '  </div>' +
      '</div>';

    document.body.appendChild(back);
    const dz = back.querySelector('#tuDropzone');
    const inp = back.querySelector('#tuFileInput');
    const listEl = back.querySelector('#tuPickedList');
    const errEl = back.querySelector('#tuErr');
    const submitBtn = back.querySelector('#tuSubmitBtn');

    function renderPicked() {
      listEl.innerHTML = picked.map((f, i) =>
        '<div class="tu-picked-row">' +
        '  <span><span class="tu-badge accent">' + esc(fileTag(f.type, f.name)) + '</span> ' +
        '  <strong>' + esc(f.name) + '</strong> <small style="color:var(--mut)">(' + esc(fmtSize(f.size)) + ')</small></span>' +
        '  <button type="button" class="btn ghost xs" data-tu-rm="' + i + '">Удалить</button>' +
        '</div>'
      ).join('');
      for (const b of listEl.querySelectorAll('[data-tu-rm]')) {
        b.onclick = () => { picked.splice(Number(b.dataset.tuRm), 1); renderPicked(); };
      }
    }

    function addFiles(fileList) {
      for (const f of Array.from(fileList || [])) {
        if (picked.length >= 12) break;
        if (!picked.some(x => x.name === f.name && x.size === f.size)) picked.push(f);
      }
      errEl.hidden = true;
      renderPicked();
    }

    dz.onclick = () => inp.click();
    inp.onchange = () => { addFiles(inp.files); inp.value = ''; };
    dz.ondragover = e => { e.preventDefault(); dz.classList.add('drag'); };
    dz.ondragleave = () => dz.classList.remove('drag');
    dz.ondrop = e => { e.preventDefault(); dz.classList.remove('drag'); addFiles(e.dataTransfer?.files); };

    back.onclick = e => { if (e.target === back) closeTuModal(); };
    for (const c of back.querySelectorAll('[data-tu-close]')) c.onclick = closeTuModal;

    submitBtn.onclick = async () => {
      if (!picked.length) {
        errEl.textContent = 'Выберите хотя бы один файл.';
        errEl.hidden = false;
        return;
      }
      errEl.hidden = true;
      submitBtn.disabled = true;
      submitBtn.textContent = 'Загружаем…';
      try {
        const fd = new FormData();
        for (const f of picked) fd.append('files', f, f.name);
        const resp = await fetch(apiBase() + '/api/company/transfers/' + encodeURIComponent(transferId) + '/files', {
          method: 'POST',
          headers: authHeaders(),
          body: fd,
          credentials: 'same-origin'
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data?.detail || ('Ошибка загрузки (' + resp.status + ')'));
        if (data?.meta) metaMap[transferId] = data.meta;
        closeTuModal();
        toast('Файлы добавлены (' + picked.length + ' шт.)');
        if (window.AlmalyOps) {
          delete window.AlmalyOps.moveDetailsCache?.[transferId];
          window.AlmalyOps.renderMoves();
          window.AlmalyOps.loadMoveExtras?.(transferId);
        }
      } catch (err) {
        errEl.textContent = err?.message || 'Ошибка загрузки файлов';
        errEl.hidden = false;
        submitBtn.disabled = false;
        submitBtn.textContent = 'Загрузить файлы';
      }
    };
  }

  function buildCardStrip(meta) {
    const p = meta.parsed || {};
    const strip = document.createElement('div');
    strip.className = 'tu-card-strip';
    const parts = [];
    if (p.total_packs) parts.push('<span class="tu-badge accent">' + esc(p.total_packs) + ' уп</span>');
    if (p.total_m2) parts.push('<span class="tu-badge">' + esc(p.total_m2) + ' м²</span>');
    if (p.total_weight_kg) parts.push('<span class="tu-badge">' + esc(p.total_weight_kg) + ' кг</span>');
    for (const fmt of (p.formats || [])) {
      parts.push('<span class="tu-badge">' + esc(fmt) + '</span>');
    }
    const fcnt = (meta.files || []).length;
    if (fcnt) parts.push('<span class="tu-badge">📎 ' + fcnt + ' файл.</span>');
    strip.innerHTML = parts.join('');
    return strip;
  }

  function buildFilesChips(files) {
    const wrap = document.createElement('div');
    wrap.className = 'tu-files';
    for (const f of (files || [])) {
      const chip = document.createElement('div');
      chip.className = 'tu-file-chip';
      chip.innerHTML =
        '<span class="tu-badge accent">' + esc(fileTag(f.mime, f.filename)) + '</span>' +
        '<span class="tu-file-name" title="' + esc(f.filename) + '">' + esc(f.filename) + '</span>' +
        '<small style="color:var(--mut)">' + esc(fmtSize(f.size_bytes)) + '</small>' +
        '<button type="button" data-tu-open>Открыть</button>' +
        '<button type="button" data-tu-dl>Скачать</button>';
      chip.querySelector('[data-tu-open]').onclick = e => {
        e.stopPropagation();
        openTransferFile(f.id, f.filename, false);
      };
      chip.querySelector('[data-tu-dl]').onclick = e => {
        e.stopPropagation();
        openTransferFile(f.id, f.filename, true);
      };
      wrap.appendChild(chip);
    }
    return wrap;
  }

  function enhanceMovesPane() {
    const pane = document.getElementById('pane-moves');
    if (!pane || !getState()?.live) return;

    const office = isOffice();
    const canAttach = isWarehouseOrOffice();

    // Inject quick upload button into #pane-moves .bar
    if (office) {
      const bar = pane.querySelector('.bar');
      if (bar && !bar.querySelector('[data-tu-create]')) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn pri sm tu-bar-btn';
        btn.dataset.tuCreate = '1';
        btn.textContent = '+ По накладным (PDF)';
        btn.onclick = () => openTransferUploadModal();
        bar.appendChild(btn);
      }
    }

    // Enhance each transfer card in the left list
    for (const card of pane.querySelectorAll('.ocard[data-entity-id]')) {
      const tid = card.dataset.entityId;
      const meta = metaMap[tid];
      if (meta && !card.querySelector('.tu-card-strip')) {
        card.appendChild(buildCardStrip(meta));
      }
    }

    // Enhance the right detail card
    const selId = window.AlmalyOps?.selectedMoveId;
    const detailCard = pane.querySelector('.crm-right .detail-card');
    if (selId && detailCard && !detailCard.querySelector('[data-tu-detail-done]')) {
      const marker = document.createElement('span');
      marker.dataset.tuDetailDone = selId;
      marker.hidden = true;
      detailCard.appendChild(marker);

      const move = (window.AlmalyOps?.moves || []).find(m => m.id === selId);
      const meta = metaMap[selId];
      const anchor = detailCard.querySelector('.optrack') || detailCard.querySelector('.detail-head');

      if (meta) {
        const p = meta.parsed || {};
        const items = p.items || [];
        const itemsHtml = items.map(it => {
          const sub = [
            it.sku,
            it.format,
            it.m2 ? it.m2 + ' м²' : '',
            it.weight_kg ? it.weight_kg + ' кг' : ''
          ].filter(Boolean).join(' · ');
          return '<div class="tu-item-row"><div><div class="tu-item-name">' + esc(it.name || it.sku) + '</div>' +
            '<div class="tu-item-meta">' + esc(sub) + '</div></div>' +
            '<div class="tu-item-qty">' + (it.packs ? esc(it.packs) + ' уп' : '—') + '</div></div>';
        }).join('');

        const box = document.createElement('div');
        box.className = 'tu-detail-box';
        box.innerHTML =
          '<div class="tu-detail-title">' +
          '  <span>Разобрано из накладной' + (meta.cb_number ? ' · ' + esc(meta.cb_number) : '') + '</span>' +
          '  <span>Создал: ' + esc(meta.created_by_name || 'Офис') + '</span>' +
          '</div>' +
          (meta.comment ? '<div style="font-size:13px"><b>Комментарий:</b> ' + esc(meta.comment) + '</div>' : '') +
          '<div class="tu-kpis">' +
          '  <div class="tu-kpi"><small>Упаковки</small><b>' + (p.total_packs ? esc(p.total_packs) + ' уп' : '—') + '</b></div>' +
          '  <div class="tu-kpi"><small>Площадь</small><b>' + (p.total_m2 ? esc(p.total_m2) + ' м²' : '—') + '</b></div>' +
          '  <div class="tu-kpi"><small>Вес</small><b>' + (p.total_weight_kg ? esc(p.total_weight_kg) + ' кг' : '—') + '</b></div>' +
          '  <div class="tu-kpi"><small>Форматы</small><b>' + ((p.formats || []).length ? esc(p.formats.join(', ')) : '—') + '</b></div>' +
          '</div>' +
          (itemsHtml ? '<div class="tu-items">' + itemsHtml + '</div>' : '') +
          '<div class="tu-files-head">' +
          '  <span style="font-size:11.5px;font-weight:700;color:var(--mut);text-transform:uppercase">Прикреплённые файлы (' + (meta.files || []).length + ')</span>' +
             (canAttach ? '<button type="button" class="btn ghost xs" data-tu-add-file>+ Добавить файл</button>' : '') +
          '</div>';

        box.appendChild(buildFilesChips(meta.files || []));
        const addBtn = box.querySelector('[data-tu-add-file]');
        if (addBtn) {
          addBtn.onclick = () => openAttachFilesModal(selId, move?.document_ref || meta.cb_number);
        }
        if (anchor) anchor.after(box);
        else detailCard.appendChild(box);
      } else if (canAttach) {
        const attachBar = document.createElement('div');
        attachBar.className = 'tu-attach-bar';
        attachBar.innerHTML =
          '<span style="color:var(--mut)">Упаковочные накладные к этому перемещению не загружены</span>' +
          '<button type="button" class="btn ghost xs" data-tu-add-file>+ Добавить накладную (PDF)</button>';
        attachBar.querySelector('[data-tu-add-file]').onclick = () =>
          openAttachFilesModal(selId, move?.document_ref || 'Перемещение');
        if (anchor) anchor.after(attachBar);
        else detailCard.appendChild(attachBar);
      }
    }
  }

  function enhanceManualMoveModal() {
    const card = document.getElementById('modalBody');
    if (!card || !isOffice() || !getState()?.live) return;
    if (card.querySelector('[data-tu-manual-banner]')) return;
    const itemsWrap = card.querySelector('#mvItemsWrap');
    if (!itemsWrap) return;

    const banner = document.createElement('div');
    banner.className = 'tu-manual-banner';
    banner.dataset.tuManualBanner = '1';
    banner.innerHTML =
      '<div><strong style="font-size:13.5px">Есть PDF упаковочной накладной 1С/ЦБ?</strong>' +
      '<div style="font-size:12px;color:var(--mut)">Загрузите файлы — артикулы, упаковки и вес заполнятся автоматически</div></div>' +
      '<button type="button" class="btn pri sm" data-tu-switch>Загрузить накладные</button>';
    banner.querySelector('[data-tu-switch]').onclick = () => {
      if (typeof window.closeModal === 'function') window.closeModal();
      else document.getElementById('modalBack')?.classList.remove('open');
      openTransferUploadModal();
    };
    const firstForm = card.querySelector('form') || card.firstElementChild;
    if (firstForm) firstForm.before(banner);
    else card.prepend(banner);
  }

  function installHooks() {
    const ops = window.AlmalyOps;
    if (ops && typeof ops.renderMoves === 'function' && !ops._tuHooked) {
      ops._tuHooked = true;
      const origRender = ops.renderMoves.bind(ops);
      ops.renderMoves = function (...args) {
        const res = origRender(...args);
        if (getState()?.live && isWarehouseOrOffice()) {
          const epoch = window.AlmalyApi?.getSessionEpoch?.() ?? 0;
          if (loadedEpoch !== epoch) {
            loadTransferMeta(false).then(() => enhanceMovesPane());
          }
          enhanceMovesPane();
        }
        return res;
      };
    }
    if (ops && typeof ops.openNewMoveModal === 'function' && !ops._tuModalHooked) {
      ops._tuModalHooked = true;
      const origModal = ops.openNewMoveModal.bind(ops);
      ops.openNewMoveModal = async function (...args) {
        const res = await origModal(...args);
        enhanceManualMoveModal();
        return res;
      };
    }
  }

  window.openTransferUploadModal = openTransferUploadModal;
  window.openTransferAttachModal = openAttachFilesModal;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', installHooks);
  else installHooks();
  setTimeout(installHooks, 200);
})();
