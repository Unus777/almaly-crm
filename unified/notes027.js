/* 027: Личные приватные заметки сотрудника + 1-шаговая задача складу с PDF. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const Api = window.AlmalyApi;

  let notesCache = [];
  let notesLoadedEpoch = -1;
  let notesQuery = '';
  let notesBusy = false;

  const fmtDate = iso => {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16);
    return d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  };

  window.resetNotes027 = () => {
    notesCache = [];
    notesLoadedEpoch = -1;
    notesQuery = '';
    notesBusy = false;
    const pane = $('pane-notes');
    if (pane) pane.replaceChildren();
  };

  async function loadNotes(force = false) {
    if (!state.live || !Api?.token) return;
    const epoch = Api.getSessionEpoch();
    if (!force && notesLoadedEpoch === epoch) return;
    if (notesBusy) return;
    notesBusy = true;
    try {
      const list = await Api.listNotes();
      if (epoch !== Api.getSessionEpoch()) return;
      notesCache = Array.isArray(list) ? list : [];
      notesLoadedEpoch = epoch;
    } catch (e) {
      if (epoch === Api.getSessionEpoch()) showToast(Api.friendlyError(e));
    } finally {
      notesBusy = false;
    }
  }

  function openNoteModal(note = null) {
    const body = $('modalBody');
    body.classList.remove('wide-m');
    body.innerHTML = `
      <div class="sh-head" style="margin:0">
        <h2>${note ? 'Редактировать заметку' : 'Новая личная заметка'}</h2>
        <button type="button" class="xbtn" aria-label="Закрыть" onclick="closeModal()">×</button>
      </div>
      <p class="n27-hint">Заметку видите только вы — другие сотрудники и руководство не имеют к ней доступа.</p>
      <form id="noteForm027" style="display:grid;gap:12px">
        <label class="field">Заголовок (необязательно)
          <input id="n27Title" maxlength="200" placeholder="Например: позвонить клиенту, проверить остаток" value="${esc(note?.title || '')}">
        </label>
        <label class="field">Текст заметки *
          <textarea id="n27Body" rows="6" maxlength="8000" required placeholder="Введите текст заметки…">${esc(note?.body || '')}</textarea>
        </label>
        <label style="display:flex;align-items:center;gap:8px;font-size:13.5px;cursor:pointer">
          <input id="n27Pin" type="checkbox" ${note?.pinned ? 'checked' : ''} style="width:16px;height:16px">
          <span>Закрепить вверху списка</span>
        </label>
        <div style="display:flex;justify-content:flex-end;gap:8px">
          <button type="button" class="btn ghost" onclick="closeModal()">Отмена</button>
          <button type="submit" class="btn pri" id="n27SaveBtn">${note ? 'Сохранить' : 'Создать'}</button>
        </div>
      </form>`;
    $('modal').classList.add('show');
    $('n27Body')?.focus();
    $('noteForm027').onsubmit = async e => {
      e.preventDefault();
      const btn = $('n27SaveBtn');
      const payload = {
        title: ($('n27Title').value || '').trim(),
        body: ($('n27Body').value || '').trim(),
        pinned: Boolean($('n27Pin').checked),
      };
      if (!payload.body) { showToast('Введите текст заметки'); return; }
      btn.disabled = true;
      try {
        if (note) {
          const updated = await Api.updateNote(note.id, payload);
          notesCache = notesCache.map(n => n.id === note.id ? updated : n);
        } else {
          const created = await Api.createNote(payload);
          notesCache = [created, ...notesCache];
        }
        notesCache.sort((a, b) => Number(b.pinned) - Number(a.pinned) || String(b.updated_at).localeCompare(String(a.updated_at)));
        closeModal();
        window.renderNotes027(false);
        showToast(note ? 'Заметка обновлена' : 'Заметка сохранена');
      } catch (err) {
        showToast(Api.friendlyError(err));
      } finally {
        btn.disabled = false;
      }
    };
  }

  window.renderNotes027 = async (fetchIfNeeded = true) => {
    const pane = $('pane-notes');
    if (!pane) return;
    if (fetchIfNeeded && state.live && notesLoadedEpoch !== Api.getSessionEpoch()) {
      pane.innerHTML = '<div class="empty-state">Загружаем ваши заметки…</div>';
      await loadNotes(true);
      if (state.tab !== 'notes') return;
    }
    const q = notesQuery.trim().toLowerCase();
    const list = notesCache.filter(n => !q || `${n.title} ${n.body}`.toLowerCase().includes(q));
    pane.innerHTML = `
      <div class="n27-wrap">
        <div class="n27-head">
          <div class="search">
            <svg class="ic s" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
            <input id="n27Search" type="search" placeholder="Поиск по личным заметкам" value="${esc(notesQuery)}">
          </div>
          <button type="button" class="btn pri sm" id="n27NewBtn">+ Новая заметка</button>
        </div>
        <p class="n27-hint">Приватный блокнот: записи хранятся на сервере, доступны с телефона и компьютера и видны только вам.</p>
        ${list.length ? `<div class="n27-grid">${list.map(n => `
          <article class="n27-card${n.pinned ? ' pinned' : ''}" data-note-id="${esc(n.id)}">
            <div class="n27-top">
              <h3 class="n27-title">${esc(n.title || 'Без заголовка')}</h3>
              ${n.pinned ? '<span style="font-size:11.5px;color:var(--acc);font-weight:550">Закреплено</span>' : ''}
            </div>
            <p class="n27-body">${esc(n.body)}</p>
            <div class="n27-foot">
              <span class="mono">${esc(fmtDate(n.updated_at))}</span>
              <div class="n27-acts">
                <button type="button" data-n-pin="${esc(n.id)}">${n.pinned ? 'Открепить' : 'Закрепить'}</button>
                <button type="button" data-n-edit="${esc(n.id)}">Изменить</button>
                <button type="button" class="del" data-n-del="${esc(n.id)}">Удалить</button>
              </div>
            </div>
          </article>`).join('')}</div>`
        : `<div class="empty-state"><b>Личных заметок пока нет</b><p>Нажмите «+ Новая заметка» — их видите только вы.</p></div>`}
      </div>`;

    const search = $('n27Search');
    if (search) {
      search.oninput = e => {
        notesQuery = e.target.value;
        window.renderNotes027(false);
        const again = $('n27Search');
        if (again) { again.focus(); again.setSelectionRange(again.value.length, again.value.length); }
      };
    }
    const newBtn = $('n27NewBtn');
    if (newBtn) newBtn.onclick = () => openNoteModal(null);

    pane.onclick = async e => {
      const btn = e.target.closest('button');
      if (!btn) return;
      if (btn.dataset.nEdit) {
        const note = notesCache.find(n => n.id === btn.dataset.nEdit);
        if (note) openNoteModal(note);
      } else if (btn.dataset.nPin) {
        const note = notesCache.find(n => n.id === btn.dataset.nPin);
        if (!note) return;
        btn.disabled = true;
        try {
          const updated = await Api.updateNote(note.id, { pinned: !note.pinned });
          notesCache = notesCache.map(n => n.id === note.id ? updated : n);
          notesCache.sort((a, b) => Number(b.pinned) - Number(a.pinned) || String(b.updated_at).localeCompare(String(a.updated_at)));
          window.renderNotes027(false);
        } catch (err) { showToast(Api.friendlyError(err)); }
      } else if (btn.dataset.nDel) {
        if (!confirm('Удалить эту личную заметку?')) return;
        btn.disabled = true;
        try {
          await Api.deleteNote(btn.dataset.nDel);
          notesCache = notesCache.filter(n => n.id !== btn.dataset.nDel);
          window.renderNotes027(false);
          showToast('Заметка удалена');
        } catch (err) { showToast(Api.friendlyError(err)); btn.disabled = false; }
      }
    };
  };

  // --- 1-Step Warehouse Task Creation with PDF (for coordinators & full-access roles) ---
  function todayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }

  window.openWarehouseDispatch027 = async (opts = {}) => {
    if (!state.live) return showToast('Доступно только в рабочем режиме');
    const warehouses = state.warehouses || [];
    if (!warehouses.length) return showToast('Список складов не загружен');
    const balashikha = warehouses.find(w => w.code === 'balashikha') || warehouses[0];
    const orderId = opts.orderId || '';
    const boardRow = opts.boardRow || null;
    const docs = orderId ? (state.rawDocs || []).filter(d => d.order_id === orderId && d.kind === 'packing') : [];
    const orders = (state.orders || []).filter(o => o.state !== 'cancelled');
    const boardRows = (state.me?.board?.rows || []).filter(r => r.active && !r.fbs && r.channel !== 'Заявки');

    const title = boardRow
      ? `На склад · ${boardRow.channel} № ${boardRow.number}`
      : orderId
      ? `На склад · Заказ #${orders.find(o => o.id === orderId)?.number || ''}`
      : 'Новая задача складу с накладной PDF';

    const body = $('modalBody');
    body.classList.add('wide-m');
    body.innerHTML = `
      <div class="sh-head" style="margin:0">
        <h2>${esc(title)}</h2>
        <button type="button" class="xbtn" aria-label="Закрыть" onclick="closeModal()">×</button>
      </div>
      <form id="whDispatchForm027" style="display:grid;gap:12px">
        ${!orderId && !boardRow ? `
        <label class="field">Заказ *
          <select id="wdTarget" required>
            ${orders.length ? `<optgroup label="Заказы CRM">${orders.map(o => `<option value="order:${esc(o.id)}">#${esc(o.number)} · ${esc(o.channel)} · ${esc(o.client_name || 'Без клиента')}</option>`).join('')}</optgroup>` : ''}
            ${boardRows.length ? `<optgroup label="Маркетплейсы и Доставка">${boardRows.slice(0, 80).map(r => `<option value="board:${esc(r.id)}">${esc(r.channel)} · № ${esc(r.number)}${r.cb ? ` (${esc(r.cb)})` : ''}</option>`).join('')}</optgroup>` : ''}
          </select>
        </label>` : ''}
        <div class="f3">
          <label class="field">Склад отгрузки *
            <select id="wdWh">${warehouses.map(w => `<option value="${esc(w.id)}" ${w.id === balashikha.id ? 'selected' : ''}>${esc(w.name || w.code)}</option>`).join('')}</select>
          </label>
          <label class="field">Ответственный
            <select id="wdAssignee"><option value="">Любой сотрудник склада</option></select>
          </label>
          <label class="field">Дата отгрузки *
            <input id="wdDate" type="date" value="${esc(boardRow?.day && /^\d{4}-\d{2}-\d{2}$/.test(boardRow.day) ? boardRow.day : todayIso())}" required>
          </label>
        </div>
        <div class="n27-file">
          <label style="font-weight:600">Файл накладной 1С (PDF) ${docs.length ? '(новый файл или выберите сохранённую версию ниже)' : '*'}</label>
          <input id="wdPdfFile" type="file" accept="application/pdf,.pdf" ${docs.length ? '' : 'required'}>
          <div style="display:grid;grid-template-columns:1fr;gap:8px;margin-top:4px">
            <input id="wdNumber1c" maxlength="64" placeholder="Номер ЦБ / УУЦБ (подставится сам из PDF, если оставить пустым)" value="${esc(boardRow?.cb || '')}">
            ${docs.length ? `<select id="wdExistingDoc"><option value="">— Использовать загруженный файл выше —</option>${docs.map(d => `<option value="${esc(d.id)}">v${d.version} · ${esc(d.number_1c || d.document_key)}</option>`).join('')}</select>` : ''}
          </div>
        </div>
        <label class="field">Инструкция для склада
          <input id="wdInstr" maxlength="2048" placeholder="Например: проверить партию, тон, стянуть паллету">
        </label>
        <div style="display:flex;justify-content:flex-end;gap:8px">
          <button type="button" class="btn ghost" onclick="closeModal()">Отмена</button>
          <button type="submit" class="btn pri" id="wdSubmitBtn">Отправить на склад</button>
        </div>
      </form>`;
    $('modal').classList.add('show');

    async function loadWorkers(whId) {
      const sel = $('wdAssignee');
      if (!sel) return;
      const wh = warehouses.find(w => w.id === whId);
      if (!wh?.code) return;
      try {
        const list = await Api.staff('warehouse', { warehouse_code: wh.code });
        sel.innerHTML = '<option value="">Любой сотрудник склада</option>' +
          (list || []).map(u => `<option value="${esc(u.id)}">${esc(u.display_name)}</option>`).join('');
      } catch { /* fallback to any */ }
    }
    const whSelect = $('wdWh');
    whSelect.onchange = () => loadWorkers(whSelect.value);
    loadWorkers(whSelect.value);

    const existingDocSel = $('wdExistingDoc');
    if (existingDocSel) {
      existingDocSel.onchange = () => {
        const fileInp = $('wdPdfFile');
        if (fileInp) fileInp.required = !existingDocSel.value;
      };
    }

    $('whDispatchForm027').onsubmit = async e => {
      e.preventDefault();
      const btn = $('wdSubmitBtn');
      const file = $('wdPdfFile')?.files?.[0] || null;
      const docVerId = $('wdExistingDoc')?.value || null;
      if (!file && !docVerId) {
        showToast('Прикрепите PDF-файл накладной');
        return;
      }
      const meta = {
        warehouse_id: whSelect.value,
        ship_on: $('wdDate').value,
      };
      if (orderId) meta.order_id = orderId;
      else if (boardRow) meta.board_key = boardRow.id;
      else {
        const val = $('wdTarget')?.value || '';
        if (val.startsWith('order:')) meta.order_id = val.slice(6);
        else if (val.startsWith('board:')) meta.board_key = val.slice(6);
        else { showToast('Выберите заказ'); return; }
      }
      const num1c = ($('wdNumber1c')?.value || '').trim();
      if (num1c) meta.number_1c = num1c;
      const assignee = $('wdAssignee')?.value || '';
      if (assignee) meta.assignee_id = assignee;
      const instr = ($('wdInstr')?.value || '').trim();
      if (instr) meta.instructions = instr;
      if (!file && docVerId) meta.document_version_id = docVerId;

      btn.disabled = true;
      btn.textContent = 'Отправляем…';
      try {
        await Api.dispatchWarehousePdf(meta, file);
        closeModal();
        await syncFromLiveApi({ silent: true });
        if (window.AlmalyViews) window.AlmalyViews.renderWarehouse();
        showToast('Задача с накладной отправлена на склад');
      } catch (err) {
        showToast(Api.friendlyError(err));
      } finally {
        btn.disabled = false;
        btn.textContent = 'Отправить на склад';
      }
    };
  };

  // Enhance legacy "+ На склад" modal so it never blocks when no PDF is pre-uploaded
  if (window.AlmalyViews?.openCreateWarehouseJobModal) {
    const origOpen = window.AlmalyViews.openCreateWarehouseJobModal.bind(window.AlmalyViews);
    window.AlmalyViews.openCreateWarehouseJobModal = async orderId => {
      if (state.live) return window.openWarehouseDispatch027({ orderId });
      return origOpen(orderId);
    };
  }
})();
