/* T-21: интерактивный календарь в «Моих заметках» — мини-календарь месяца, точки на днях с заметками,
   фильтр по дню и выбор даты заметки через календарь-поповер. Работает поверх notes027.js, не меняя его. */
(() => {
  'use strict';
  if (window.__notesCalendar021) return;
  window.__notesCalendar021 = true;

  const MONTHS = ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'];
  const MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
  const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
  const pad = n => String(n).padStart(2, '0');
  const iso = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  const parseIso = s => { const [y, m, d] = String(s).split('-').map(Number); return new Date(y, m - 1, d); };
  const todayIso = () => iso(new Date());
  const addDays = (s, n) => { const d = parseIso(s); d.setDate(d.getDate() + n); return iso(d); };
  const isIso = s => typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const human = s => { if (!isIso(s)) return ''; const d = parseIso(s); return d.getDate() + ' ' + MONTHS_GEN[d.getMonth()] + (d.getFullYear() !== new Date().getFullYear() ? ' ' + d.getFullYear() : ''); };
  const humanFull = s => { if (!isIso(s)) return ''; const d = parseIso(s); return WEEKDAYS[(d.getDay() + 6) % 7] + ', ' + d.getDate() + ' ' + MONTHS_GEN[d.getMonth()] + ' ' + d.getFullYear(); };
  const plural = (n, a, b, c) => { const m10 = n % 10, m100 = n % 100; return n + ' ' + (m10 === 1 && m100 !== 11 ? a : m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? b : c); };

  const CAL_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4.5" width="18" height="16" rx="2.5"/><path d="M3 9.5h18M8 2.5v4M16 2.5v4"/></svg>';

  // ---- state ----
  let notes = [];            // latest list from /api/notes
  let selectedDay = null;    // filter day (YYYY-MM-DD) or null = all dates
  let viewYear, viewMonth;   // mini-calendar month
  let collapsed = null;      // mobile collapse state (null = auto)
  let editingId = null;      // note id being edited (captured on click)
  let formDate = null;       // date chosen in the open note form
  let pop = null;            // open popover element
  let popState = null;
  {
    const t = new Date();
    viewYear = t.getFullYear(); viewMonth = t.getMonth();
  }

  const noteDay = n => {
    if (n && isIso(n.note_date)) return n.note_date;
    const d = new Date(n?.created_at);
    return Number.isNaN(d.getTime()) ? '' : iso(d);
  };

  // ---- capture note list from API (read-only observation) ----
  function remember(list) {
    if (Array.isArray(list)) { notes = list; scheduleEnhance(); }
  }
  function rememberOne(n) {
    if (n && n.id) {
      const i = notes.findIndex(x => x.id === n.id);
      if (i >= 0) notes[i] = n; else notes.unshift(n);
      scheduleEnhance();
    }
  }
  if (typeof window.fetch === 'function') {
    const origFetch = window.fetch;
    window.fetch = function (input, init) {
      const p = origFetch.apply(this, arguments);
      try {
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
        const path = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0];
        if (/\/api\/notes(\/[^/]+)?$/.test(path) && method !== 'DELETE') {
          p.then(r => {
            if (!r.ok) return;
            r.clone().json().then(data => {
              if (Array.isArray(data)) remember(data); else rememberOne(data);
            }).catch(() => {});
          }).catch(() => {});
        }
      } catch (_) {}
      return p;
    };
  }

  function hookApi() {
    const Api = window.AlmalyApi;
    if (!Api || Api.__ncHooked) return;
    Api.__ncHooked = true;
    const wrap = (name, after) => {
      const orig = Api[name];
      if (typeof orig !== 'function') return;
      Api[name] = async function (...args) {
        if ((name === 'createNote' || name === 'updateNote') && formDate !== undefined && document.getElementById('ncDateField')) {
          const body = name === 'createNote' ? args[0] : args[1];
          if (body && typeof body === 'object') {
            if (name === 'createNote') { if (formDate) body.note_date = formDate; }
            else if (!('pinned' in body) || Object.keys(body).length > 1) body.note_date = formDate || null;
          }
        }
        const res = await orig.apply(this, args);
        try { after(res); } catch (_) {}
        return res;
      };
    };
    wrap('listNotes', remember);
    wrap('createNote', rememberOne);
    wrap('updateNote', rememberOne);
    const origDelete = Api.deleteNote;
    if (typeof origDelete === 'function') {
      Api.deleteNote = async function (id) {
        const res = await origDelete.apply(this, arguments);
        notes = notes.filter(n => n.id !== id);
        scheduleEnhance();
        return res;
      };
    }
  }

  // ---- calendar markup ----
  function counts() {
    const map = new Map();
    for (const n of notes) { const d = noteDay(n); if (d) map.set(d, (map.get(d) || 0) + 1); }
    return map;
  }

  function calendarHtml(year, month, opts = {}) {
    const cnt = counts();
    const today = todayIso();
    const first = new Date(year, month, 1);
    const lead = (first.getDay() + 6) % 7;
    const start = new Date(year, month, 1 - lead);
    const selected = opts.selected || null;
    let cells = '';
    for (let i = 0; i < 42; i++) {
      const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
      const key = iso(d);
      const out = d.getMonth() !== month;
      const c = cnt.get(key) || 0;
      const cls = ['nc-day'];
      if (out) cls.push('out');
      if (key === today) cls.push('today');
      if (key === selected) cls.push('sel');
      if (c) cls.push('has');
      if (i >= 35 && out && d.getMonth() !== month) {
        // hide fully-outside 6th row
        const rowStart = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 35);
        if (rowStart.getMonth() !== month) continue;
      }
      cells += '<button type="button" class="' + cls.join(' ') + '" data-nc-day="' + key + '" aria-label="' + esc(humanFull(key)) + (c ? ', ' + plural(c, 'заметка', 'заметки', 'заметок') : '') + '"' + (key === selected ? ' aria-pressed="true"' : '') + '>' +
        '<span class="nc-num">' + d.getDate() + '</span>' +
        (c ? '<span class="nc-badge" aria-hidden="true">' + (c > 9 ? '9+' : c) + '</span>' : '') +
        '</button>';
    }
    return '<div class="nc-cal' + (opts.compact ? ' compact' : '') + '">' +
      '<div class="nc-cal-head">' +
        '<button type="button" class="nc-nav" data-nc-nav="-1" aria-label="Предыдущий месяц">‹</button>' +
        '<div class="nc-month" aria-live="polite">' + MONTHS[month] + ' <span>' + year + '</span></div>' +
        '<button type="button" class="nc-nav" data-nc-nav="1" aria-label="Следующий месяц">›</button>' +
      '</div>' +
      '<div class="nc-week">' + WEEKDAYS.map(w => '<span>' + w + '</span>').join('') + '</div>' +
      '<div class="nc-days">' + cells + '</div>' +
    '</div>';
  }

  // ---- pane (list) ----
  function paneEl() { return document.getElementById('pane-notes'); }

  function renderSide(side) {
    const isMobile = window.matchMedia('(max-width: 760px)').matches;
    const isCollapsed = collapsed === null ? false : collapsed;
    const dayCount = selectedDay ? notes.filter(n => noteDay(n) === selectedDay).length : notes.length;
    side.innerHTML =
      '<div class="nc-side-head">' +
        '<div class="nc-side-title">' + CAL_ICON + '<span>Календарь</span></div>' +
        '<div class="nc-side-head-acts">' +
          '<button type="button" class="nc-today-btn" data-nc-today>Сегодня</button>' +
          (isMobile ? '<button type="button" class="nc-collapse" data-nc-collapse aria-expanded="' + (!isCollapsed) + '" aria-label="' + (isCollapsed ? 'Показать календарь' : 'Свернуть календарь') + '">' + (isCollapsed ? '▾' : '▴') + '</button>' : '') +
        '</div>' +
      '</div>' +
      (isMobile && isCollapsed
        ? '<button type="button" class="nc-collapsed-summary" data-nc-collapse>' + esc(selectedDay ? humanFull(selectedDay) : 'Все даты') + ' · ' + plural(dayCount, 'заметка', 'заметки', 'заметок') + '</button>'
        : calendarHtml(viewYear, viewMonth, { selected: selectedDay })) +
      '<div class="nc-side-foot">' +
        '<button type="button" class="nc-all' + (selectedDay ? '' : ' on') + '" data-nc-all>Все даты<span class="nc-all-count">' + notes.length + '</span></button>' +
        (selectedDay ? '<div class="nc-sel-info">' + esc(humanFull(selectedDay)) + '</div>' : '<div class="nc-legend"><i></i>дни с заметками</div>') +
      '</div>';
    side.classList.toggle('collapsed', isMobile && isCollapsed);
  }

  function applyFilter(pane) {
    const cards = [...pane.querySelectorAll('.n27-card')];
    let shown = 0;
    for (const card of cards) {
      const n = notes.find(x => x.id === card.dataset.noteId);
      const day = n ? noteDay(n) : '';
      const hide = Boolean(selectedDay) && day !== selectedDay;
      card.classList.toggle('nc-hide', hide);
      if (!hide) shown++;
      if (n && day) {
        const foot = card.querySelector('.n27-foot > span');
        if (foot && !foot.querySelector('.nc-card-date')) {
          const tag = document.createElement('span');
          tag.className = 'nc-card-date' + (n.note_date ? ' explicit' : '');
          tag.innerHTML = CAL_ICON + esc(human(day));
          tag.title = n.note_date ? 'Дата заметки: ' + humanFull(day) : 'Создана ' + humanFull(day);
          foot.prepend(tag);
          foot.parentElement.classList.add('nc-foot');
        }
      }
    }
    const grid = pane.querySelector('.n27-grid');
    let empty = pane.querySelector('.nc-empty');
    if (selectedDay && cards.length && shown === 0) {
      if (!empty) {
        empty = document.createElement('div');
        empty.className = 'empty-state nc-empty';
        (grid || pane.querySelector('.n27-wrap')).insertAdjacentElement(grid ? 'afterend' : 'beforeend', empty);
      }
      empty.innerHTML = '<b>На ' + esc(human(selectedDay)) + ' заметок нет</b><p>Нажмите «+ Заметка на ' + esc(human(selectedDay)) + '», чтобы создать запись на эту дату, или выберите «Все даты».</p>';
    } else if (empty) empty.remove();
    if (grid) grid.classList.toggle('nc-hide', Boolean(selectedDay) && cards.length > 0 && shown === 0);

    // filter bar above the grid
    const wrap = pane.querySelector('.n27-wrap');
    let bar = pane.querySelector('.nc-filterbar');
    if (wrap && selectedDay) {
      if (!bar) {
        bar = document.createElement('div');
        bar.className = 'nc-filterbar';
        const hint = wrap.querySelector('.n27-hint');
        (hint || wrap.firstElementChild).insertAdjacentElement('afterend', bar);
      }
      bar.innerHTML = '<span class="nc-chip">' + CAL_ICON + '<span>' + esc(humanFull(selectedDay)) + '</span><b>' + shown + '</b>' +
        '<button type="button" data-nc-all aria-label="Показать все даты">×</button></span>' +
        '<button type="button" class="nc-link" data-nc-all>Все даты</button>';
    } else if (bar) bar.remove();

    const newBtn = pane.querySelector('#n27NewBtn');
    if (newBtn) newBtn.textContent = selectedDay ? '+ Заметка на ' + human(selectedDay) : '+ Новая заметка';
  }

  function enhancePane() {
    const pane = paneEl();
    if (!pane) return;
    const wrap = pane.querySelector('.n27-wrap');
    if (!wrap) return;
    let layout = wrap.querySelector(':scope > .nc-layout');
    if (!layout) {
      layout = document.createElement('div');
      layout.className = 'nc-layout';
      const side = document.createElement('aside');
      side.className = 'nc-side';
      side.setAttribute('aria-label', 'Календарь заметок');
      const main = document.createElement('div');
      main.className = 'nc-main';
      const movable = [...wrap.children].filter(ch => !ch.classList.contains('n27-head'));
      wrap.appendChild(layout);
      layout.appendChild(side);
      layout.appendChild(main);
      movable.forEach(ch => main.appendChild(ch));
      renderSide(side);
    } else {
      const side = layout.querySelector('.nc-side');
      // keep side in sync with data, but avoid rebuilding while user interacts? rebuild is cheap.
      renderSide(side);
    }
    applyFilter(pane);
  }

  let scheduled = false;
  function scheduleEnhance() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => { scheduled = false; hookApi(); enhancePane(); });
  }

  function selectDay(day) {
    selectedDay = day;
    if (day) { const d = parseIso(day); viewYear = d.getFullYear(); viewMonth = d.getMonth(); }
    enhancePane();
  }

  // ---- note form date field ----
  function ensureFormField() {
    const form = document.getElementById('noteForm027');
    if (!form || form.querySelector('#ncDateField')) return;
    const isEdit = Boolean(editingId);
    const note = isEdit ? notes.find(n => n.id === editingId) : null;
    if (isEdit) formDate = note ? (isIso(note.note_date) ? note.note_date : noteDay(note)) : null;
    else formDate = selectedDay || todayIso();
    const box = document.createElement('div');
    box.className = 'field nc-date-field';
    box.id = 'ncDateField';
    const bodyLabel = form.querySelector('#n27Body')?.closest('label');
    if (bodyLabel) bodyLabel.insertAdjacentElement('afterend', box); else form.prepend(box);
    renderFormField();
  }

  function renderFormField() {
    const box = document.getElementById('ncDateField');
    if (!box) return;
    const t = todayIso();
    const tm = addDays(t, 1);
    box.innerHTML = '<span class="nc-date-label">Дата заметки</span>' +
      '<div class="nc-date-row">' +
        '<button type="button" class="nc-date-btn' + (formDate ? '' : ' empty') + '" data-nc-open aria-haspopup="dialog" aria-expanded="' + Boolean(pop) + '">' +
          CAL_ICON + '<span>' + (formDate ? esc(humanFull(formDate)) : 'Без даты') + '</span><span class="nc-caret">▾</span></button>' +
        '<div class="nc-quick" role="group" aria-label="Быстрый выбор даты">' +
          '<button type="button" class="nc-q' + (formDate === t ? ' on' : '') + '" data-nc-quick="' + t + '">Сегодня</button>' +
          '<button type="button" class="nc-q' + (formDate === tm ? ' on' : '') + '" data-nc-quick="' + tm + '">Завтра</button>' +
          (formDate ? '<button type="button" class="nc-q nc-clear" data-nc-quick="" title="Оставить без даты — будет учитываться дата создания">Без даты</button>' : '') +
        '</div>' +
      '</div>';
  }

  function openPopover(anchor) {
    closePopover();
    const base = formDate ? parseIso(formDate) : new Date();
    popState = { year: base.getFullYear(), month: base.getMonth(), anchor };
    pop = document.createElement('div');
    pop.className = 'nc-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', 'Выбор даты заметки');
    document.body.appendChild(pop);
    renderPopover();
    anchor.setAttribute('aria-expanded', 'true');
    setTimeout(() => document.addEventListener('pointerdown', onDocDown, true), 0);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', positionPopover);
  }

  function renderPopover() {
    if (!pop) return;
    const t = todayIso();
    pop.innerHTML = calendarHtml(popState.year, popState.month, { selected: formDate, compact: true }) +
      '<div class="nc-pop-foot">' +
        '<button type="button" class="nc-q' + (formDate === t ? ' on' : '') + '" data-nc-pop-quick="' + t + '">Сегодня</button>' +
        '<button type="button" class="nc-q' + (formDate === addDays(t, 1) ? ' on' : '') + '" data-nc-pop-quick="' + addDays(t, 1) + '">Завтра</button>' +
        '<button type="button" class="nc-q nc-clear" data-nc-pop-quick="">Без даты</button>' +
      '</div>';
    positionPopover();
  }

  function positionPopover() {
    if (!pop || !popState) return;
    const r = popState.anchor.getBoundingClientRect();
    const pw = pop.offsetWidth, ph = pop.offsetHeight;
    const vw = window.innerWidth, vh = window.innerHeight;
    let left = Math.min(Math.max(8, r.left), vw - pw - 8);
    let top = r.bottom + 6;
    if (top + ph > vh - 8) top = Math.max(8, r.top - ph - 6);
    if (top + ph > vh - 8) top = Math.max(8, vh - ph - 8);
    pop.style.left = left + 'px';
    pop.style.top = top + 'px';
  }

  function closePopover() {
    if (!pop) return;
    pop.remove(); pop = null;
    popState?.anchor?.setAttribute('aria-expanded', 'false');
    popState = null;
    document.removeEventListener('pointerdown', onDocDown, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', positionPopover);
  }
  function onDocDown(e) {
    if (pop && !pop.contains(e.target) && !popState.anchor.contains(e.target)) closePopover();
  }
  function onKey(e) {
    if (e.key === 'Escape' && pop) { e.stopPropagation(); closePopover(); }
  }

  function setFormDate(v) {
    formDate = v || null;
    closePopover();
    renderFormField();
  }

  // ---- events ----
  document.addEventListener('click', e => {
    const t = e.target;
    if (!(t instanceof Element)) return;
    const edit = t.closest('[data-n-edit]');
    if (edit) editingId = edit.dataset.nEdit;
    else if (t.closest('#n27NewBtn')) editingId = null;

    const side = t.closest('.nc-side');
    if (side) {
      const day = t.closest('[data-nc-day]');
      if (day) { const k = day.dataset.ncDay; selectDay(selectedDay === k ? null : k); return; }
      const nav = t.closest('[data-nc-nav]');
      if (nav) {
        const d = new Date(viewYear, viewMonth + Number(nav.dataset.ncNav), 1);
        viewYear = d.getFullYear(); viewMonth = d.getMonth();
        renderSide(side); return;
      }
      if (t.closest('[data-nc-today]')) { const d = new Date(); viewYear = d.getFullYear(); viewMonth = d.getMonth(); selectDay(todayIso()); return; }
      if (t.closest('[data-nc-collapse]')) {
        const isCollapsed = collapsed === null ? false : collapsed;
        collapsed = !isCollapsed; renderSide(side); return;
      }
    }
    if (t.closest('[data-nc-all]')) { selectDay(null); return; }

    const open = t.closest('[data-nc-open]');
    if (open) { if (pop) closePopover(); else openPopover(open); return; }
    const quick = t.closest('[data-nc-quick]');
    if (quick) { setFormDate(quick.dataset.ncQuick); return; }
    if (pop && pop.contains(t)) {
      const day = t.closest('[data-nc-day]');
      if (day) { setFormDate(day.dataset.ncDay); return; }
      const nav = t.closest('[data-nc-nav]');
      if (nav) {
        const d = new Date(popState.year, popState.month + Number(nav.dataset.ncNav), 1);
        popState.year = d.getFullYear(); popState.month = d.getMonth();
        renderPopover(); return;
      }
      const pq = t.closest('[data-nc-pop-quick]');
      if (pq) { setFormDate(pq.dataset.ncPopQuick); return; }
    }
  }, false);

  // form submit resets editing state after notes027 handles it
  document.addEventListener('submit', e => {
    if (e.target && e.target.id === 'noteForm027') setTimeout(() => { closePopover(); scheduleEnhance(); }, 400);
  }, true);

  const mo = new MutationObserver(() => {
    hookApi();
    const pane = paneEl();
    if (pane && pane.querySelector('.n27-wrap') && !pane.querySelector('.nc-layout')) scheduleEnhance();
    else if (pane && pane.querySelector('.nc-layout')) {
      // notes list re-rendered? layout missing handled above. Cards replaced -> reapply filter
      const cards = pane.querySelectorAll('.n27-card');
      if ([...cards].some(c => !c.dataset.ncSeen)) { cards.forEach(c => { c.dataset.ncSeen = '1'; }); scheduleEnhance(); }
    }
    if (document.getElementById('noteForm027')) ensureFormField();
    else if (pop) closePopover();
  });
  mo.observe(document.documentElement, { childList: true, subtree: true });

  let lastMobile = null;
  window.addEventListener('resize', () => {
    const m = window.matchMedia('(max-width: 760px)').matches;
    if (m !== lastMobile) { lastMobile = m; const side = document.querySelector('.nc-side'); if (side) renderSide(side); }
  });

  window.NotesCalendar = {
    selectDay, get selectedDay() { return selectedDay; }, get notes() { return notes; }, noteDay,
  };
  hookApi();
  scheduleEnhance();
})();
