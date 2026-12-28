/* Filters live in sources.js and dispatch.js, before pagination. Never hide rendered cards. */
(() => {
  'use strict';
  const crm = () => (typeof state !== 'undefined' ? state : window.state) || null;
  const board = () => crm()?.me?.board;
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  // The frame gets the exact external id from external020, even for repeat order numbers.
  window.deliveryRows037 = () => new Map((board()?.rows || []).map(r => ['ext-'+r.id, r]));
  // The dispatch frame reuses the shell's local streets without a second 1.7 MB download.
  window.deliveryStreets = () => typeof geo === 'undefined' ? null : geo;
  window.deliveryMismatch037 = r => r?.ozon_status_mismatch
    ? '<span class="oc-conflict db28-mismatch">В пути на Ozon · в доставке вручён</span>' : '';
  const eligible = r => crm()?.live && location.pathname !== '/cabinet' &&
    ['director','operations','yunus','office','coordinator'].includes(board()?.profile) &&
    r?.id && r.channel === 'Ozon' && r.active && !r.pool && !r.fbs && !r.internalId &&
    r.courier026?.stage !== 'delivered' && !r.has_courier &&
    /^(?:не\s+назначен|без\s+курьера|[-–—])?$/i.test(String(r.driver || '').trim());
  window.deliveryAction037 = r => eligible(r)
    ? '<button type="button" class="db28-assign" data-db28-assign="'+esc(r.id)+'">Назначить курьера</button>' : '';

  // ---------- Assignment ----------
  let picker = null, saving = false;
  function closePicker() { picker?.remove(); picker = null; }
  window.deliveryPicker037 = button => {
    const id = button.dataset.db28Assign;
    if (saving || !eligible(board()?.rows?.find(r => String(r.id) === id))) return;
    closePicker();
    picker = button.ownerDocument.createElement('div');
    picker.className = 'db28-picker';
    picker.innerHTML = '<span>Кому передать?</span>' +
      ['Рашад', 'Михаил'].map(n => '<button type="button" data-db28-courier="' + n + '">' + n + '</button>').join('') +
      '<button type="button" class="db28-cancel" data-db28-cancel>Отмена</button>';
    button.after(picker);
    picker.onclick = async ev => {
      ev.preventDefault();
      ev.stopPropagation();
      if (saving) return;
      if (ev.target.closest('.db28-cancel')) {closePicker();button.focus();return}
      const b = ev.target.closest('[data-db28-courier]');
      if (!b) return;
      saving = true;
      for (const child of picker.querySelectorAll('button')) child.disabled = true;
      let assigned = false;
      try {
        await window.AlmalyApi.req('POST', '/api/company/ozon-assign/' + encodeURIComponent(id), {courier: b.dataset.db28Courier});
        assigned = true;
        closePicker();
        const next = await window.AlmalyApi.req('GET', '/api/company/board');
        if (crm()?.me) crm().me.board = next;
        if (typeof renderAll === 'function') renderAll();
        window.showToast?.('Курьер назначен: ' + b.dataset.db28Courier);
      } catch {
        closePicker();
        window.showToast?.(assigned?'Курьер назначен. Обновите список заказов':'Не удалось назначить курьера');
      } finally { saving = false; }
    };
    picker.querySelector('button').focus({preventScroll:true});
  };
  document.addEventListener('click', ev => {
    const button = ev.target.closest?.('[data-db28-assign]');
    if (!button) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    window.deliveryPicker037(button);
  }, true);
})();
