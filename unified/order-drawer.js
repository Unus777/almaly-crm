// 028. Карточка заказа как боковая шторка (вариант A). Переставляет готовые блоки карточки, логику не меняет.
(() => {
  'use strict';
  const LINKED = 'Заказ связан с CRM';
  const READONLY = 'Только чтение на площадке';
  const svg = (d) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
  const ICONS = {
    more: svg('<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>'),
    close: svg('<path d="M6 6l12 12M18 6 6 18"/>'),
    copy: svg('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>'),
    map: svg('<path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2Z"/><path d="M9 4v14M15 6v14"/>'),
    download: svg('<path d="M12 4v11M7 10l5 5 5-5"/><path d="M5 20h14"/>'),
  };
  const make = (tag, cls, html) => { const n = document.createElement(tag); if (cls) n.className = cls; if (html != null) n.innerHTML = html; return n; };
  const STAGES = ['assigned', 'accepted', 'agreed', 'departed', 'arrived', 'delivered'];
  const STAGE_NAMES = ['Новый рейс', 'Принят', 'Согласован', 'В пути', 'На месте', 'Вручён'];

  async function copyText(text, ok) {
    try { await navigator.clipboard.writeText(text); showToast(ok); }
    catch { showToast('Браузер запретил копирование'); }
  }

  function fieldValue(card, label) {
    const dts = [...card.querySelectorAll('.s20-fields dt')];
    const dt = dts.find(d => d.textContent.trim() === label);
    return dt && dt.nextElementSibling ? dt.nextElementSibling.textContent.trim() : '';
  }

  function build(card, r) {
    const heading = card.querySelector('.oc-heading');
    if (!heading) return;
    card.classList.add('om-drawer');
    card.dataset.omKey = r.id || '';

    const head = make('div', 'om-head');
    const top = make('div', 'om-top');
    const badges = make('div', 'om-badges');
    const channel = make('span', 'om-badge om-channel');
    channel.textContent = fieldValue(card, 'Канал') || r.channel || '';
    if (r.fbs) channel.textContent = 'Ozon · FBS';
    const statusBadge = make('span', 'om-badge om-status');
    const stage = heading.querySelector('.oc-stage');
    if (stage) statusBadge.append(stage);
    badges.append(channel);
    if (stage) badges.append(statusBadge);

    const tools = make('div', 'om-tools');
    const more = make('button', 'om-icon om-more', ICONS.more);
    more.type = 'button'; more.setAttribute('aria-label', 'Ещё действия'); more.setAttribute('aria-haspopup', 'true'); more.setAttribute('aria-expanded', 'false');
    const menu = make('div', 'om-menu'); menu.hidden = true; menu.setAttribute('role', 'menu');
    const close = make('button', 'om-icon om-close', ICONS.close);
    close.remove();
    const xbtn = heading.querySelector('.xbtn');
    tools.append(more, menu);
    if (xbtn) { xbtn.classList.add('om-icon'); tools.append(xbtn); } else { close.onclick = () => closeModal(); tools.append(close); }
    top.append(badges, tools);

    const copyNum = make('button', 'om-copy-num', ICONS.copy + '<span>Копировать</span>');
    copyNum.type = 'button'; copyNum.title = 'Скопировать номер заказа';
    copyNum.querySelector('svg').style.width = '14px';
    copyNum.querySelector('svg').style.height = '14px';
    const number = (heading.querySelector('h2')?.textContent || '').replace(/^№\s*/, '').trim();
    copyNum.onclick = () => copyText(number, 'Номер скопирован');
    heading.append(copyNum);
    head.append(top, heading);

    const scroll = make('div', 'om-scroll');
    const foot = make('div', 'om-foot');
    card.append(head, scroll, foot);

    // Получатель и адрес
    const recipient = card.querySelector('.oc-recipient');
    const lines = recipient ? [...recipient.querySelectorAll('.oc-line')] : [];
    const addrLine = lines[0];
    let address = '';
    if (addrLine) {
      const span = addrLine.querySelector('span');
      address = span ? span.textContent.trim() : '';
      if (span) span.classList.add('om-addr');
      const cp = make('button', 'om-mini om-copy-addr', ICONS.copy);
      cp.type = 'button'; cp.title = 'Скопировать адрес'; cp.setAttribute('aria-label', 'Скопировать адрес');
      cp.onclick = () => copyText(address, 'Адрес скопирован');
      addrLine.append(cp);
    }

    // Меню
    const item = (icon, label, fn) => {
      const b = make('button', '', ICONS[icon] + '<span>' + label + '</span>');
      b.type = 'button'; b.setAttribute('role', 'menuitem');
      b.onclick = () => { menu.hidden = true; more.setAttribute('aria-expanded', 'false'); fn(); };
      menu.append(b);
      return b;
    };
    const mPdf = item('download', 'Скачать PDF накладной', () => card.querySelector('[data-pdf]')?.click());
    const mMap = item('map', 'Показать на карте', () => card.querySelector('[data-location]')?.click());
    const mAddr = item('copy', 'Скопировать адрес', () => copyText(address, 'Адрес скопирован'));
    item('copy', 'Скопировать номер заказа', () => copyText(number, 'Номер скопирован'));
    mAddr.hidden = !address;
    more.onclick = (e) => {
      e.stopPropagation();
      mPdf.hidden = !card.querySelector('[data-pdf]');
      mMap.hidden = !card.querySelector('[data-location]');
      menu.hidden = !menu.hidden;
      more.setAttribute('aria-expanded', String(!menu.hidden));
    };
    const hideMenu = (e) => { if (!menu.hidden && !e.target.closest('.om-tools')) { menu.hidden = true; more.setAttribute('aria-expanded', 'false'); } };
    for (const section of [head, scroll, foot]) section.addEventListener('click', hideMenu);

    card._om = { scroll, foot, cb: r.cb };
    arrange(card);
    if (!card._omWatch) {
      card._omWatch = new MutationObserver(changes => {
        // Перемещение шторки при каждом пересчёте сбрасывает фокус и клавиатуру на телефоне.
        if (changes.some(change => !change.target.closest?.('.unit024-result'))) arrange(card);
      });
    }
    card._omWatch.observe(card, { childList: true, subtree: true });
    scroll.scrollTop = 0;
  }

  function arrange(card) {
    const st = card._om; if (!st) return;
    const { scroll, foot } = st;
    card._omWatch?.disconnect();
    // The profile, settings and other dialogs reuse the same modal body.
    // A previous order must never move their controls into a detached scroll container.
    if (scroll.parentNode !== card || foot.parentNode !== card) {
      card.classList.remove('om-drawer');
      delete card.dataset.omKey;
      delete card._om;
      return;
    }
    try {
      const kids = () => [...card.children].filter(n => !n.classList.contains('om-head') && n !== scroll && n !== foot && !n.classList.contains('om-menu'));
      // Служебная строка про связь с CRM не нужна менеджеру.
      card.querySelectorAll('.l024 .s20-note, .om-scroll .s20-note').forEach(n => { if (n.textContent.includes(LINKED)) n.remove(); });
      // «Только чтение на площадке» — в «Данные заказа».
      const note = [...card.querySelectorAll('p.s20-note')].find(n => !n.closest('.l024') && !n.closest('.x21') && !n.closest('.c26'));
      if (note && note.textContent.includes(READONLY)) {
        const rest = note.textContent.split(' · ').filter(t => t.trim() && t.trim() !== READONLY);
        const dl = card.querySelector('.oc-facts .s20-fields');
        if (dl && ![...dl.querySelectorAll('dt')].some(d => d.textContent === 'Площадка')) {
          dl.append(make('dt', '', 'Площадка'), make('dd', '', READONLY));
        }
        if (rest.length) note.textContent = rest.join(' · '); else note.hidden = true;
      }

      const recipient = card.querySelector('.oc-recipient');
      const c26 = card.querySelector('.c26');
      const doc = card.querySelector('.oc-doc');
      const lines = card.querySelector('.x22-lines');
      const summary = card.querySelector('.oc-summary');
      const money = card.querySelector('.oc-money');
      const l024 = card.querySelector('.l024');
      const facts = card.querySelector('.oc-facts');
      const actions = card.querySelector('.s20-actions');
      const x21 = card.querySelector('.x21');

      const order = [];
      if (recipient) order.push(recipient);
      if (note) { let notes = scroll.querySelector('.om-notes'); if (!notes) { notes = make('div', 'om-notes'); } notes.append(note); order.push(notes); }
      if (c26) order.push(c26);
      // Состав и 1С
      let goods = scroll.querySelector('.om-goods');
      const loose = kids().filter(n => n.matches('.s20-item, details.s20-lines') || (n.tagName === 'DETAILS' && /Товары заказа/.test(n.textContent)));
      if (doc || lines || summary || loose.length) {
        if (!goods) {
          goods = make('section', 'om-card om-goods');
          const gh = make('div', 'om-goods-head');
          const title = make('div', 'om-goods-title', '<span class="om-1c" aria-hidden="true">1С</span><span><b></b><small></small></span>');
          gh.append(title);
          goods.append(gh);
        }
        const cb = doc?.querySelector('.oc-paper strong')?.textContent.trim() || st.cb || '';
        const t = goods.querySelector('.om-goods-title b');
        t.textContent = doc || cb ? 'Состав и 1С' + (cb ? ' · ' + cb : '') : 'Состав заказа';
        const sub = goods.querySelector('.om-goods-title small');
        const lb = lines?.querySelector('b')?.textContent.trim() || '';
        sub.textContent = lb || (summary ? summary.textContent.trim() : '');
        sub.hidden = !sub.textContent;
        goods.querySelector('.om-1c').hidden = !(doc || cb);
        const paperBtn = doc?.querySelector('.oc-paper');
        if (paperBtn && paperBtn.parentElement !== goods.querySelector('.om-goods-head')) goods.querySelector('.om-goods-head').append(paperBtn);
        if (doc) goods.append(doc);
        if (lines) goods.append(lines);
        if (summary) summary.hidden = true;
        if (lb) lines.querySelector("b").hidden = true;
        if (summary) goods.append(summary);
        loose.forEach(n => { n.hidden = !!lines; goods.append(n); });
        if (lines) goods.querySelectorAll('.s20-item, details.s20-lines').forEach(n => { n.hidden = true; });
        const reader = doc?.querySelector('.oc-reader');
        if (reader) goods.append(reader);
        order.push(goods);
      }
      // Оплата и расчёт
      let pay = scroll.querySelector('.om-pay');
      if (money || (l024 && l024.childElementCount)) {
        if (!pay) pay = make('section', 'om-card om-pay');
        if (money) pay.append(money);
        if (l024) pay.append(l024);
        if (!money) {
          let lab = pay.querySelector('.om-label');
          if (!lab && l024?.querySelector('.economy036, .unit024')) { lab = make('div', 'om-label', 'Расчёт на м²'); pay.prepend(lab); }
        }
        order.push(pay);
      } else if (l024) { l024.hidden = true; }
      if (l024 && goods) l024.querySelectorAll(':scope > .s20-note').forEach(n => { if (/PDF 1С|накладн/i.test(n.textContent)) { n.classList.add('om-pdfnote'); goods.append(n); } });
      if (x21) order.push(x21);
      if (facts) order.push(facts);
      // Остальные неизвестные блоки — в конец прокрутки, ничего не теряем.
      const known = new Set(order);
      const rest = kids().filter(n => !known.has(n) && n !== actions && !(actions && n.contains(actions)));
      order.push(...rest);
      for (const n of order) scroll.append(n);
      if (recipient && scroll.firstElementChild !== recipient) scroll.prepend(recipient);

      // Лента этапов с подписями
      const prog = c26?.querySelector('.c26-progress');
      if (prog && !prog.dataset.om) {
        prog.dataset.om = '1';
        const its = [...prog.children];
        const last = its.map(i => i.classList.contains('past')).lastIndexOf(true);
        its.forEach((i, k) => { if (STAGE_NAMES[k]) i.append(make('span', '', STAGE_NAMES[k])); if (k === last) i.classList.add('now'); });
      }

      // Действия — в закреплённую панель
      if (actions && actions.parentElement !== foot) foot.append(actions);
      if (actions) {
        const btns = [...actions.children];
        const text = b => (b.textContent || '').trim();
        const crm = btns.find(b => b.hasAttribute('data-order-details'));
        const primary = crm || btns.find(b => /Оформить в CRM/.test(text(b))) || btns.find(b => b.classList.contains('pri'));
        btns.forEach(b => b.classList.toggle('om-primary', b === primary));
        btns.forEach(b => {
          const quiet = b.hasAttribute('data-pdf') || b.hasAttribute('data-location');
          if (quiet && !b.dataset.om) {
            b.dataset.om = '1'; b.classList.add('om-quiet');
            const label = text(b);
            b.setAttribute('aria-label', label); b.title = label;
            b.innerHTML = (b.hasAttribute('data-pdf') ? ICONS.download : ICONS.map) + '<span class="om-txt">' + label + '</span>';
          }
        });
      }
    } finally {
      card._omWatch?.observe(card, { childList: true, subtree: true });
    }
  }

  window.orderDrawer028 = (card, r) => {
    try { build(card, r); } catch (e) { console.error(e); }
  };
})();
