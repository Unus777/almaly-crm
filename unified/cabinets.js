// The outer page owns the selected employee. No employee token or login is created.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  if (location.pathname === '/cabinet') {
    // The network and DB reject mutations independently of the visible controls.
    // Keep filters, tabs, document readers and order details interactive.
    window.mountExchange021 = () => {};
    const writes = [
      '#sideAccountBtn','#mobAccountBtn','[data-account]','[data-notif-bell]','#topPrimaryAct button',
      '.c26-controls button','[data-wh-act]','[data-field-step]','[data-cour-act]',
      '[data-wu-create]','[data-wu-edit]','[data-wu-go-hand]','[data-wu-rehand]','[data-wu-card-handoff]',
      '[data-tu-create]','[data-tu-add-file]','[data-tu-switch]','[data-company="notes"]',
      '[data-shipment-id] select','.sub-row input','[data-related="sale"]','[data-pay-at]',
      '[data-entry]','[data-transfers]','[data-cash-action]:not([data-cash-action="close"])',
      '[data-act^="move-"]','[type=file]','textarea','#clCommInp','[draggable=true]',
      '.l024 input','.l024 button','.l024 select','a[href^="tel:"]','a[href^="sms:"]'
    ].join(',');
    const command = /^(?:(?:AlmalyOps|AlmalyViews)\.)?(?:accept|advance|archive|confirm|decide|delete|depart|open(?:Cash|ClientContact|Create|Edit|Handoff|Merge|New|Partial|Payment|Transfer|Upload)|pickAndUpload|promptComment|reportTask|requestCashbook|resolveTransfer|save|setTask|submit|toggleBranch|transition)/;
    function protect(node) {
      if (!(node instanceof Element)) return;
      const candidates = writes + ',[onclick]';
      for (const el of [node,...node.querySelectorAll(candidates)]) {
        if (!el.matches(writes) && !command.test(el.getAttribute('onclick')||'')) continue;
        if (el.draggable) el.draggable = false;
        if ('disabled' in el) el.disabled = true;
        el.setAttribute('aria-disabled','true');
        el.title = 'Только просмотр';
      }
    }
    protect(document.body);
    new MutationObserver(list=>{
      for (const record of list) for (const el of record.addedNodes) protect(el);
    }).observe(document.body,{childList:true,subtree:true});
    document.addEventListener('click',e=>{
      if (e.target.closest('[aria-disabled=true],a:not([href^="blob:"])')) {
        e.preventDefault(); e.stopImmediatePropagation();
      }
    },true);
    document.addEventListener('keydown',event=>{
      if(event.key!=='Escape'||document.querySelector('dialog[open],#modal.show,#orderSheet.show,.co-detail,.field-open'))return;
      event.stopImmediatePropagation();
      window.frameElement?.closest('dialog')?.close();
    },true);
    return;
  }

  const pane = $('pane-staff');
  const nativeStaff = renderStaff;
  let admin = false, viewer, query = '', generation = 0;
  const eye = '<svg aria-hidden="true" class="ic" viewBox="0 0 24 24"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>';
  const labels = p => {
    const sites = p.warehouses.map(id=>state.warehouses.find(w=>w.id===id)?.name);
    const roles = p.roles.map(r=>ROLE_LABELS_RU[r]||r);
    const dedicated = state.me.dedicated?.[p.id];
    return [...new Set([dedicated,...roles,...sites].filter(Boolean))].join(' · ');
  };
  function openViewer(people, id) {
    if(viewer||!state.live||!getCaps().isLead)return;
    const owner = state.me.id, epoch = Api.getSessionEpoch();
    const modal = document.createElement('dialog');
    modal.id = 'cabinetView';
    modal.setAttribute('aria-label','Просмотр кабинета сотрудника');
    modal.innerHTML = '<header><span>'+eye+'Только просмотр</span>'+
      '<select aria-label="Сотрудник"></select>'+
      '<button type="button" class="btn" data-end-view autofocus>Вернуться</button></header>'+
      '<div class="cabinet-content"><div role="status"></div></div>';
    const pick = modal.querySelector('select');
    for (const p of people) pick.add(new Option(p.display_name+' · '+labels(p),p.id));
    pick.value = id;
    const content = modal.querySelector('.cabinet-content');
    const status = modal.querySelector('[role=status]');
    let frame, timeout, check;
    function clear() {
      clearTimeout(timeout);
      clearInterval(check);
      frame?.remove();
      frame = null;
    }
    // The regular board refresh pauses when a detail dialog is open.
    async function verifyAccess(force=false) {
      const current = frame;
      if (!current || (document.hidden && force!==true) || !modal.open) return;
      try {
        const reply = await current.readCabinet('/api/company/access',AbortSignal.timeout(10000));
        if (!reply.ok && current === frame) modal.close();
      } catch {
        if (current === frame) modal.close();
      }
    }
    function select() {
      clear();
      const p = people.find(u=>u.id===pick.value);
      if(!p)return modal.close();
      const child = frame = document.createElement('iframe');
      child.title = 'Кабинет · '+p.display_name;
      child.allow = "geolocation 'none'; microphone 'none'; camera 'none'";
      child.src = '/cabinet';
      child.style.visibility = 'hidden';
      status.hidden = false;
      status.textContent = 'Загружаем кабинет…';
      const valid = () => frame===child && modal.open && epoch===Api.getSessionEpoch() &&
        state.live && state.me?.id===owner && getCaps().isLead;
      function fail(text) {
        if(frame!==child)return;
        clear();
        status.hidden = false;
        status.textContent = text;
        const retry=document.createElement('button');
        retry.className='btn';retry.textContent='Повторить';retry.onclick=select;
        status.append(retry);
      }
      child.readCabinet = async (path,signal) => {
        if(!valid() || !path.startsWith('/api/'))throw new DOMException('Closed','AbortError');
        const res = await fetch(path,{mode:'same-origin',cache:'no-store',redirect:'error',signal,
          headers:{Authorization:'Bearer '+Api.token,'X-CRM-Preview':p.id}});
        if(!valid())throw new DOMException('Closed','AbortError');
        if(res.status===401){modal.close();handleUnauthorized()}
        if(res.status===403) {
          // A denied attachment does not imply the employee left the preview scope.
          const attachment = /^\/api\/company\/(warehouse|transfers)\/upload-/.exec(path);
          if (attachment) {
            await verifyAccess(true);
            if(valid())child.contentWindow.showToast?.(attachment[1]==='warehouse'
              ? 'Файлы склада недоступны' : 'Файлы перемещений недоступны');
          } else fail('Просмотр недоступен. Проверьте права и обновите список сотрудников.');
        }
        return res;
      };
      child.cabinetReady = ok => {
        if(!valid())return;
        if(!ok)return fail('Не удалось загрузить кабинет.');
        clearTimeout(timeout);
        check = setInterval(verifyAccess,60000);
        status.hidden = true;
        child.style.visibility = 'visible';
      };
      timeout = setTimeout(()=>fail('Сервер долго отвечает.'),30000);
      content.append(child);
    }
    pick.onchange = select;
    modal.querySelector('[data-end-view]').onclick=()=>{clear();modal.close()};
    modal.onclose=()=>{
      document.removeEventListener('visibilitychange',verifyAccess);
      clear();modal.remove();
      if(viewer===modal)viewer=null;
    };
    document.addEventListener('visibilitychange',verifyAccess);
    document.body.append(modal);
    viewer=modal;
    modal.showModal();
    select();
  }

  function showPeople(list,people) {
    const search = $('coStaff');
    const rows = people.map(p=>{
      const button = document.createElement('button');
      button.type='button';
      button.dataset.cabinet=p.id;
      const role=labels(p);
      const initials=p.display_name.trim().split(/\s+/).slice(0,2).map(s=>s[0]).join('').toUpperCase();
      button.innerHTML='<span class="cabinet-avatar" aria-hidden="true">'+esc(initials)+'</span>'+
        '<span class="cabinet-person"><b>'+esc(p.display_name)+'</b><small>'+esc(role)+'</small></span>'+
        '<span class="cabinet-see">'+eye+'Смотреть кабинет</span>';
      button.onclick=()=>openViewer(people,p.id);
      return {button,terms:(p.display_name+' '+role).toLowerCase()};
    });
    function filter() {
      query=search.value;
      const words=query.toLowerCase().trim().split(/\s+/);
      const shown=rows.filter(r=>words.every(w=>r.terms.includes(w)));
      list.replaceChildren(...shown.map(r=>r.button));
      if(!shown.length)list.textContent=people.length?'Сотрудник не найден':'Нет доступных кабинетов';
    }
    search.oninput=filter;
    filter();
  }
  window.resetCabinets=()=>{
    generation++;
    admin=false;
    query='';
    viewer?.close();
    pane.replaceChildren();
  };
  renderStaff=window.renderCabinets=async()=>{
    if(!state.live||state.tab!=='staff'||!getCaps().isLead)return;
    const stamp=++generation;
    const director=getCaps().canSeeStaff;
    admin=admin&&director;
    if(admin)nativeStaff();
    else {
      pane.innerHTML='<input id="coStaff" type="search" aria-label="Найти сотрудника" placeholder="Имя, роль или склад">'+
        '<div class="cabinet-list">Загружаем сотрудников…</div>';
      $('coStaff').value=query;
    }
    const bar=document.createElement('div');
    bar.className='cabinet-bar';
    if(director){
      bar.innerHTML='<button data-view-list aria-pressed="'+!admin+'">Кабинеты</button>'+
        '<button data-admin-list aria-pressed="'+admin+'">Управление доступом</button>';
      bar.querySelector('[data-view-list]').onclick=()=>{admin=false;renderStaff()};
      bar.querySelector('[data-admin-list]').onclick=()=>{admin=true;renderStaff()};
    }
    if(!admin)bar.insertAdjacentHTML('beforeend','<span>'+eye+'Только просмотр</span>');
    pane.prepend(bar);
    if(admin)return;
    const list=pane.querySelector('.cabinet-list');
    const valid=()=>state.live&&state.tab==='staff'&&stamp===generation&&list.isConnected&&getCaps().isLead;
    try{
      const people=await Api.req('GET','/api/company/cabinets');
      if(valid())showPeople(list,people);
    }catch(error){
      if(!valid())return;
      if(error.status===401)return handleUnauthorized();
      list.textContent='Не удалось загрузить сотрудников. Обновите список.';
      const retry=document.createElement('button');
      retry.className='btn';retry.textContent='Повторить';retry.onclick=()=>renderStaff();
      list.append(retry);
    }
  };
})();
