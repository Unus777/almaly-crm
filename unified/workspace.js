/* Алмалы Доставка. Одно состояние заказов, клиентов и отчётов из API компании. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const native = {caps:getCaps, nav:renderNav, deals:renderDeals, reset:resetAllSessionState,
    order:openNewOrderModal, account:renderAccountModal, theme:toggleTheme};
  const icon = d => `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  NAV.dispatch = {label:'Доставка',group:'delivery',ic:NAV.courier.ic};
  NAV.assembly = {...NAV.warehouse,label:'Склады'};
  NAV.clients = {label:'База клиентов',group:'crm',ic:icon('M15 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0M16 4a3.5 3.5 0 0 1 0 7M18 15q4 1 4 6')};
  NAV.dash.label='Обзор';
  NAV.reports.label='Касса CRM';
  NAV.analytics.label='Аналитика';
  NAV.orders.label='Все заказы';
  NAV.ozon.label='Ozon';
  NAV.deals.label='Сделки и воронка';
  const sourceTabs={
    ozonFeed:['Ozon','ozon'],yandex:['Яндекс Маркет','ozon'],dealerFeed:['Дилеры','dealers'],
    freeOrders:['Свободные заказы','orders'],portal:['Портал дилеров','orders'],routes:['Мои рейсы','courier'],stock:['Остатки','warehouse'],
    shiplog:['Журнал отгрузок','moves'],managers:['Менеджеры','clients'],
    assignlog:['Журнал поручений','tasks'],unassigned:['Без менеджера','clients'],journal:['Кассы точек','reports'],
    notes:['Мои заметки','tasks']
  };
  for(const [key,[label,base]] of Object.entries(sourceTabs)){
    NAV[key]={...NAV[base],label};
    const pane=document.createElement('section');
    pane.id='pane-'+key;pane.className='pane';
    $('mainWrap').append(pane);
  }
  const groups=[
    ['logistics','Логистика',NAV.courier.ic,['dispatch','orders','routes','courier','ozonFeed','yandex','dealerFeed','portal','avito','freeOrders','assembly','warehouse','shiplog','stock','moves','map']],
    ['crm','CRM',NAV.clients.ic,['dash','managers','clients','deals','tasks','notes','assignlog','unassigned','staff']],
    ['reporting','Отчётность',NAV.analytics.ic,['journal','reports','analytics']]
  ];
  const marketplaces=['ozonFeed','yandex'];
  const secondary=['freeOrders','shiplog','stock','moves','assignlog','unassigned','staff'];
  const moreIcon=icon('M4 12h.1M12 12h.1M20 12h.1');
  const menu=document.createElement('dialog');
  menu.id='coMenu';
  menu.setAttribute('aria-labelledby','coMenuTitle');
  document.body.append(menu);
  const extra=document.createElement('section');
  extra.id='pane-dispatch';extra.className='pane';
  $('mainWrap').prepend(extra);
  const assembly=document.createElement('section');
  assembly.className='pane';assembly.id='pane-assembly';
  extra.after(assembly);
  const mobile=document.createElement('nav');
  mobile.id='quickSections'; mobile.ariaLabel='Внутри раздела';
  $('mainTop').after(mobile);
  const brand=$('brandReplayBtn');
  brand.title='На главную';
  brand.insertAdjacentHTML('beforeend','<small>Доставка и управление</small>');
  const reload=document.createElement('button');
  reload.className='ibtn co-refresh';reload.title='Обновить данные';reload.ariaLabel=reload.title;
  reload.innerHTML=icon('M20 11a8 8 0 1 0-2 6M20 4v7h-7');
  reload.onclick=async()=>{if(state.loading)return;reload.disabled=true;try{
    if(await syncFromLiveApi({silent:true})){
      if(state.tab==='analytics')await AlmalyOps.loadReport();
      if($('orderSheet').classList.contains('show')){
        if($('sheetBody').querySelector('.ct-detail'))closeSheet();
        else if(state.selectedOrderId)openOrder(state.selectedOrderId);
      }
      showToast('Данные обновлены');
    }
  }finally{reload.disabled=false}};
  $('topThemeBtn').before(reload);

  const allowedChannels=()=>state.me?.channels||[];
  const direct=()=>Boolean(allowedChannels().length && state.me?.dedicated?.[state.me.id]);
  normalizeChannel=value=>{
    const s=String(value||'').toLowerCase();
    return /яндекс|yandex|^ym$/.test(s)?'ym':/ozon|озон/.test(s)?'ozon':/авито|avito/.test(s)?'avito':
      /dealer|дилер/.test(s)?'dealers':/шоурум|showroom/.test(s)?'showroom':'other';
  };
  channelLabel=ch=>({ym:'Яндекс Маркет',ozon:'Ozon',avito:'Авито',dealers:'Дилер',showroom:'Шоурум'})[normalizeChannel(ch)]||ch||'Обычный';
  const feedKey=ch=>({ozon:'ozonFeed',dealers:'dealerFeed',ym:'yandex'})[ch]||ch;
  getCaps=()=>{
    const c=native.caps();
    const b=state.me?.board||{};
    if(c.isLead)c.tabs.push('managers');
    if(c.isLead&&!c.tabs.includes('staff'))c.tabs.push('staff');
    if(c.isLead&&b.unassigned?.length)c.tabs.push('unassigned');
    if(c.isPureCourier)c.tabs.push('routes');
    if(b.stock?.length)c.tabs.push('stock');
    if(b.warehouse?.length)c.tabs.push('shiplog');
    if(b.tasks?.length)c.tabs.push('assignlog');
    if(Object.keys(b.books||{}).length)c.tabs.push('journal');
    if(!c.tabs.includes('notes'))c.tabs.push('notes');
    if(c.isPureCourier||c.isPureWarehouse)return c;
    c.canCreateOrder=c.isLead||(c.isCoordinator&&allowedChannels().length>0);
    if(c.canSeeOrders){
      c.canSeeMap=true;
      let tabs=c.tabs.filter(t=>!['ozon','avito','dealers','orders','map'].includes(t));
      if(direct())tabs=tabs.filter(t=>!['moves','dash'].includes(t));
      const channels=allowedChannels().length?allowedChannels().map(normalizeChannel):c.isLead?['ozon','ym','dealers','avito']:[];
      if(channels.includes('dealers'))tabs.push('portal');
      if(c.isLead||allowedChannels().some(ch=>['Обычный','Шоурум','Опт'].includes(ch)))tabs.push('freeOrders');
      const oversight=c.canManageDelivery&&!direct()&&!c.isWarehouse?['assembly']:[];
      c.tabs=[...new Set(['dispatch',...channels.map(feedKey).filter(t=>NAV[t]),'orders',...oversight,'map',...tabs])];
    }
    return c;
  };
  function visibleGroups(){
    const c=getCaps();
    return groups.map(([k,label,svg,tabs])=>[k,label,svg,tabs.filter(t=>c.tabs.includes(t==='clients'?'deals':t))]).filter(g=>g[3].length);
  }
  function current(){return state.tab==='deals'&&state.dealsMode==='clients'?'clients':state.tab}
  let previous='', returnTo='', lastUser='', frame, browserGroups=[], expanded=false;
  const targets={};
  function startTab(){
    const c=getCaps();
    if(c.isPureWarehouse)return 'warehouse';
    if(c.isPureCourier)return window.courierApp||state.me?.board?.rows?.length?'routes':'courier';
    const me=state.me;
    // The marketplace assignment survives a director promotion even when channels is empty.
    if(c.tabs.includes('ozonFeed')&&(me.dedicated?.[me.id]==='Ozon'||me.login==='yunus'))return 'ozonFeed';
    if(c.isSales&&!c.isCoordinator&&!c.isLead&&c.tabs.includes('journal'))return 'journal';
    if(direct())return feedKey(normalizeChannel(allowedChannels()[0]));
    if(c.isSales&&!c.isCoordinator&&!c.isLead)return 'clients';
    if(c.isCoordinator&&!c.isLead)return 'dash';
    return 'dispatch';
  }
  function setPage(t){
    if(t==='courier'&&window.courierApp&&getCaps().isPureCourier&&!state.rawShipments?.some(s=>s.courier_id===state.me.id))t='routes';
    if(['ozon','ym','dealers'].includes(t))t=feedKey(t);
    if(!visibleGroups().some(g=>g[3].includes(t)))return false;
    if(t==='clients'||t==='deals'){
      const mode=t==='clients'?'clients':'list';
      if(state.dealsMode!==mode){state.dealsQuery='';state.clientKindFilter='all'}
      state.dealsMode=mode;
    }
    state.tab=t==='clients'?'deals':t;
    return true;
  }
  function navigate(t){
    if(!setPage(t))return;
    menu.close();
    closeModal();closeSheet();
    renderAll();
    window.scrollTo(0,0);
  }
  window.companyOpenOrder=id=>{
    if(String(id).startsWith('ext-'))return window.openFeedOrder020(id);
    if(state.orders.some(o=>o.id===id))openOrder(id);
  };
  window.companyNavigate=navigate;
  window.companyMap=ids=>{
    if(window.courierApp&&getCaps().isPureCourier&&ids?.length===1)return window.courierApp.locate(ids[0]);
    if(Array.isArray(ids))window.companyRouteSelection(ids);
    navigate('map');
  };
  window.companyBack=()=>navigate(returnTo||startTab());
  function feedFrame(){
    if(!frame||state.tab!=='dispatch'||!state.live)return;
    const board=window.external020();
    const linked=new Set(state.me.board?.rows?.map(r=>r.crmOrderId).filter(Boolean));
    frame.contentWindow?.setCompanyDispatch?.({
      orders:[...state.orders.filter(o=>!linked.has(o.id)),...board.orders],
      shipments:[...state.rawShipments.filter(s=>!linked.has(s.order_id)),...board.shipments],
      canPay:getCaps().isLead||getCaps().isCoordinator,staff:state.staff,theme:document.documentElement.dataset.theme
    });
  }
  function ensureDispatch(){
    if(state.tab!=='dispatch')return;
    if(!frame){
      frame=document.createElement('iframe');frame.title='Доставки по дням';frame.allowFullscreen=true;
      frame.onload=feedFrame;frame.src='/dispatch/';extra.append(frame);
    }else feedFrame();
  }
  const count=t=>window.countFeed020?.(t==='orders'?'ordersFeed':t)||({
    tasks:state.tasks.filter(x=>x.overdue&&!x.done&&!x.cancelled).length,
    dash:state.handoffs.filter(x=>!x.accepted).length,
    warehouse:state.rawJobs.filter(x=>!['shipped','cancelled','returned'].includes(x.state)).length,
    assembly:state.rawJobs.filter(x=>x.state==='issue').length,
    courier:state.rawShipments.filter(x=>!['delivered','cancelled','failed','partial'].includes(x.state)).length,
    moves:AlmalyOps.moves.filter(m=>m.state!=='received').length
  })[t];
  function renderLink(t){
    const n=t==='routes'&&window.courierApp?window.courierApp.activeCount():count(t);
    return `<button type="button" data-company="${t}" ${t===current()?'aria-current="page"':''}>${NAV[t].ic}<span>${NAV[t].label}</span>${n?`<i class="cnt">${n}</i>`:''}</button>`;
  }
  function showMenu(menus){
    menu.innerHTML=`<header><h2 id="coMenuTitle">${menus.length===1?menus[0][1]:'Все разделы'}</h2>
      <button class="xbtn" data-close aria-label="Закрыть меню" autofocus>×</button></header>
      <div>${menus.map(([,label,,tabs])=>`<section>${menus.length>1?`<h3>${label}</h3>`:''}
        ${tabs.map(renderLink).join('')}</section>`).join('')}</div>`;
    menu.showModal();
    menu.scrollTop=0;
  }
  menu.onclick=e=>{
    const b=e.target.closest('button');
    if(b?.dataset.company)navigate(b.dataset.company);
    else if(e.target===menu||b?.hasAttribute('data-close'))menu.close();
  };
  menu.onclose=()=>{if(!menu.open)menu.replaceChildren()};
  function buildNav(){
    if(!state.live)return;
    const active=current();
    if(active==='map'&&previous&&previous!=='map')returnTo=previous;
    if(active!=='map')window.companyDisposeMap?.();
    const courier=window.courierApp&&getCaps().isPureCourier;
    window.courierApp?.prepare(courier,active);
    const menus=visibleGroups();
    if(courier)for(const g of menus)g[3]=g[3].filter(t=>t!=='courier');
    browserGroups=menus;
    const group=menus.find(g=>g[3].includes(active))||menus[0];
    if(!group)return;
    targets[group[0]]=active==='map'?(returnTo&&group[3].includes(returnTo)?returnTo:group[3][0]):active;
    if(previous!==active){expanded=false;menu.close()}
    const compact=getCaps().isLead||['office','coordinator'].includes(state.me.board?.profile);
    const rare=t=>compact&&t!==active&&secondary.includes(t)&&!count(t);
    const extras=menus.flatMap(g=>g[3].filter(rare));
    const category=([key,label,svg,tabs])=>`<button type="button" class="co-group" data-section="${key}" aria-pressed="${group[0]===key}">${svg}<span>${label}</span></button>`;
    $('sideNav').innerHTML=menus.map(g=>`<section>${category(g)}<div class="co-links">${g[3].filter(t=>!extras.includes(t)).map(renderLink).join('')}</div></section>`).join('')+
      (extras.length?`<div class="co-links"><button type="button" data-more aria-expanded="${expanded}" aria-controls="coExtra">${moreIcon}<span>Ещё</span>${icon('m6 9 6 6 6-6')}</button>
        <div id="coExtra" ${expanded?'':'hidden'}>${extras.map(renderLink).join('')}</div></div>`:'');
    const browse=menus.some(g=>g[3].includes('orders'));
    $('mobNav').innerHTML=menus.length>1?menus.map(category).join('')+
      (browse?`<button type="button" data-more aria-haspopup="dialog" aria-controls="coMenu">${moreIcon}<span>Ещё</span></button>`:''):group[3].map(renderLink).join('');
    const market=marketplaces.includes(active);
    const shortcuts=market?group[3].filter(t=>marketplaces.includes(t)):
      browse&&group[0]==='logistics'?[]:group[3].filter(t=>!extras.includes(t));
    mobile.classList.toggle('co-market',market);
    mobile.innerHTML=menus.length>1&&shortcuts.length>1?shortcuts.map(renderLink).join(''):'';
    $('pageTitle').textContent=NAV[active].label;
    $('pageSub').textContent=market?'Заказы маркетплейса':group[1];
    const roleLabel=getEffectiveProfile().roleLabel;
    $('sideSub').textContent=roleLabel.replace(ROLE_LABELS_RU.director_assistant,'Помощница ГД');
    $('sideSub').title=roleLabel;
    document.title=NAV[active].label+' · Алмалы Доставка';
    if(active==='deals'||active==='clients'){
      $('topPrimaryAct').innerHTML=active==='clients'?(getCaps().canCreateClient?'<button class="btn pri sm" onclick="openNewClientModal()">+ Клиент</button>':''):(getCaps().canCreateDeal?'<button class="btn pri sm" onclick="openNewDealModal()">+ Сделка</button>':'');
    }
    if(active==='dispatch'&&getCaps().canCreateOrder)$('topPrimaryAct').innerHTML='<button class="btn pri sm" onclick="openNewOrderModal()">+ Заказ</button>';
    if(active==='freeOrders'&&getCaps().canCreateOrder){
      const preferred=['Обычный','Шоурум','Опт'].find(ch=>!allowedChannels().length||allowedChannels().includes(ch));
      const action=$('topPrimaryAct');
      action.replaceChildren();
      if(preferred){
        const create=document.createElement('button');
        create.className='btn pri sm';create.textContent='+ Заказ';
        create.onclick=()=>openNewOrderModal(preferred);
        action.append(create);
      }
    }
    if(active==='analytics')$('topPrimaryAct').replaceChildren();
    if(active==='assembly')window.companyAssembly(assembly);
    const button=$('topPrimaryAct').querySelector('button');
    if(button){
      button.title=button.textContent.trim();
      button.ariaLabel=button.title;
      button.dataset.short=button.title.replace(/^(\+ Заказ).*/,'$1');
    }
    if(previous!==active){
      if(!location.search.startsWith('?notice'))history.replaceState(null,'','#'+active);
      const selected=mobile.querySelector('[aria-current]');
      if(selected)mobile.scrollLeft=Math.max(0,selected.offsetLeft-16);
    }
    previous=active;
    ensureDispatch();
    window.companyEntryReady?.();
    if(active==='managers')window.renderManagers020?.();
    else if(active==='notes')window.renderNotes027?.();
    else if(active==='staff'&&!getCaps().canSeeStaff)window.renderCabinets?.();
    else if(courier&&active==='routes')window.courierApp.render(false);
    else if(sourceTabs[active])window.renderFeed020?.(active);
  }
  for(const el of [$('sideNav'),$('mobNav'),mobile])el.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.hasAttribute('data-more')){
      if(el===$('mobNav'))return showMenu(browserGroups);
      expanded=!expanded;
      b.setAttribute('aria-expanded',String(expanded));
      $('coExtra').hidden=!expanded;
      if(expanded)el.scrollTop=el.scrollHeight;
    }else if(b.dataset.section){
      const g=browserGroups.find(x=>x[0]===b.dataset.section);
      if(g&&el===$('mobNav')&&g[3].includes(current())&&g[3].includes('orders'))return showMenu([g]);
      if(g)navigate(g[3].includes(targets[g[0]])?targets[g[0]]:g[3][0]);
    }else if(b.dataset.company)navigate(b.dataset.company);
  });
  brand.onclick=()=>navigate(startTab());
  renderNav=()=>{
    if(state.live&&state.me?.id!==lastUser){
      lastUser=state.me.id;
      if(!setPage(location.hash.slice(1)))setPage(startTab());
    }
    native.nav();
    document.body.onclick=null;
    buildNav();
  };
  renderDeals=()=>{
    native.deals();
    if(state.tab==='deals'&&current()!==previous)buildNav();
  };
  resetAllSessionState=(...args)=>{
    window.resetCabinets?.();
    menu.close();expanded=false;browserGroups=[];
    window.courierApp?.reset();
    window.clearFeed020?.();
    window.resetNotes027?.();
    frame?.remove();frame=null;previous=lastUser=returnTo='';
    window.companyDisposeMap?.();mobile.innerHTML='';assembly.replaceChildren();
    for(const k in targets)delete targets[k];
    return native.reset(...args);
  };
  openNewOrderModal=async(...args)=>{
    await native.order(...args);
    const channel=$('noChan'),coord=$('noCoord');
    if(!channel)return;
    const sendNote=state.me?.board?.exchangeEnabled?' Дилерский рейс можно передать в доставку отдельно из карточки заказа.':'';
    $('modalBody').querySelector('.sh-head')?.insertAdjacentHTML('afterend',
      '<p class="s20-note">Заказ сохранится в CRM.'+sendNote+' На маркетплейсы данные не отправляются.</p>');
    const allowed=allowedChannels();
    const all=['Дилер','Авито','Опт','Ozon','Яндекс Маркет','Шоурум','Обычный'];
    const choices=allowed.length?allowed:all.filter(ch=>!coord||[...coord.options].some(opt=>
      opt.value&&(!state.me.channelRules?.[opt.value]||state.me.channelRules[opt.value].includes(ch))));
    const old=args[0]||channel.value;
    channel.replaceChildren(...choices.map(x=>new Option(x,x,false,x===old)));
    if(choices.length===1)channel.disabled=true;
    if(!getCaps().isLead&&coord){coord.value=state.me.id;coord.disabled=true}
    else if(coord){
      const people=[...coord.options];
      const filter=()=>{
        const options=people.filter(x=>!state.me.channelRules?.[x.value]||state.me.channelRules[x.value].includes(channel.value));
        const selected=options.find(x=>state.me.dedicated?.[x.value]===channel.value)||options.find(x=>x.value===coord.value);
        coord.replaceChildren(...options);
        if(selected)coord.value=selected.value;
      };
      channel.onchange=filter;
      filter();
    }
    const client=$('noClientId'),deal=$('noDealId');
    const choicesByDeal=new Map(state.deals.map(d=>[d.id,d.clientId]));
    const deals=[...deal.options];
    const filterDeals=()=>{
      const oldId=deal.value;
      const matching=deals.filter(x=>!x.value||!client.value||choicesByDeal.get(x.value)===client.value);
      deal.replaceChildren(...matching);
      deal.value=matching.some(x=>x.value===oldId)?oldId:'';
    };
    client.onchange=()=>{
      for(const id of ['noAddr','noRecip','noPhone'])$(id).value='';
      onOrderClientChange(client.value);
      filterDeals();
    };
    deal.onchange=()=>{
      const key=choicesByDeal.get(deal.value);
      if(key&&client.value!==key){client.value=key;client.onchange()}
    };
    filterDeals();
  };
  const handoff=openHandoffModal;
  openHandoffModal=async id=>{
    await handoff(id);
    const coord=$('hoCoord');
    if(!coord)return;
    for(const opt of [...coord.options])if(state.me.dedicated?.[opt.value])opt.remove();
    if(!coord.options.length){closeModal();showToast('Нет доступных координаторов')}
  };
  window.openNewOrderModal=openNewOrderModal;
  toggleTheme=()=>{
    native.theme();
    if(state.tab==='map')renderMap();
    feedFrame();
  };
  window.addEventListener('hashchange',()=>{if(state.live)navigate(location.hash.slice(1))});

  const closeAccountDialog=closeModal;
  closeModal=()=>{
    $('voluntaryPwForm')?.reset();
    closeAccountDialog();
  };
  function openChangePasswordModal(){
    const card=$('modalBody');
    if(!card||!state.live||!state.me)return;
    // Keep an asynchronous push settings refresh from replacing the form.
    accountModalOpen=false;
    card.classList.remove('wide-m');
    card.innerHTML=`
      <div class="sh-head" style="margin:0"><h2>Смена пароля</h2><button class="xbtn" type="button" onclick="closeModal()">✕</button></div>
      <div class="detail-box" style="margin:10px 0 12px;font-size:13px;line-height:1.45">
        От ${MIN_PASSWORD_LENGTH} символов. После смены пароля на других устройствах понадобится войти заново.
      </div>
      <form id="voluntaryPwForm" autocomplete="off">
        <label class="field">Текущий пароль<input id="vpwCur" type="password" autocomplete="current-password" required></label>
        <label class="field">Новый пароль<input id="vpwNew" type="password" autocomplete="new-password" minlength="${MIN_PASSWORD_LENGTH}" placeholder="Минимум ${MIN_PASSWORD_LENGTH} символов" required></label>
        <label class="field">Повторите новый пароль<input id="vpwNew2" type="password" autocomplete="new-password" minlength="${MIN_PASSWORD_LENGTH}" required></label>
        <div id="vpwErr" class="login-err" role="alert" hidden></div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px;flex-wrap:wrap">
          <button class="btn ghost" type="button" id="vpwBackBtn">Назад</button>
          <button class="btn pri" type="submit" id="vpwSubmitBtn">Сохранить пароль</button>
        </div>
      </form>
    `;
    $('vpwBackBtn').onclick=()=>openAccountModal();
    $('voluntaryPwForm').onsubmit=async e=>{
      e.preventDefault();
      const errEl=$('vpwErr'), btn=$('vpwSubmitBtn');
      const showErr=msg=>{errEl.textContent=msg;errEl.hidden=false};
      errEl.hidden=true;
      const cur=$('vpwCur').value, n1=$('vpwNew').value, n2=$('vpwNew2').value;
      if(!cur){showErr('Введите текущий пароль');return}
      if(Array.from(n1).length<MIN_PASSWORD_LENGTH){showErr(`Новый пароль должен быть не короче ${MIN_PASSWORD_LENGTH} символов`);return}
      if(n1!==n2){showErr('Пароли не совпадают');return}
      if(cur===n1){showErr('Новый пароль должен отличаться от текущего');return}
      if(btn.disabled)return;
      btn.disabled=true;
      const session=Api.token;
      try{
        const userLogin=state.me?.login;
        await Api.changePassword(cur,n1);
        if(Api.token!==session)return;
        $('voluntaryPwForm')?.reset();
        if(userLogin){
          try{
            const relog=await Api.login(userLogin,n1);
            if(Api.token!==session)return;
            Api.configure({token:relog.access_token,mode:'live'});
            closeModal();
            showToast('Пароль успешно изменён');
          }catch{
            if(Api.token!==session)return;
            Api.configure({token:'',mode:'live'});
            closeModal();
            resetAllSessionState('live');
            openLoginScreen('Пароль изменён — войдите с новым паролем');
            showToast('Пароль изменён — войдите заново');
          }
        }else{
          closeModal();
          showToast('Пароль успешно изменён');
        }
      }catch(err){
        const code=String(err?.code||err?.message||'').trim();
        if(code==='wrong_password')showErr('Неверный текущий пароль');
        else if(code==='password_unchanged')showErr('Новый пароль должен отличаться от текущего');
        else showErr(Api.friendlyError(err));
      }finally{btn.disabled=false}
    };
    $('modal').classList.add('show');
    $('vpwCur')?.focus();
  }
  window.openChangePasswordModal=openChangePasswordModal;

  renderAccountModal=()=>{
    if(!accountModalOpen)return;
    native.account();
    const url=$('apiUrl');if(!url)return;
    let el=url.closest('label').previousElementSibling;
    while(el){const next=el.nextElementSibling;el.remove();el=next}
    const actions=state.live&&state.me
      ? '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px"><button class="btn ghost" id="changePwBtn" type="button">Сменить пароль</button><button class="btn ghost" id="logoutBtn" type="button" onclick="doLogout()">Выйти</button></div>'
      : '<button class="btn ghost" id="logoutBtn" type="button" onclick="doLogout()">Выйти</button>';
    $('modalBody').insertAdjacentHTML('beforeend',actions);
    const pwBtn=$('changePwBtn');
    if(pwBtn)pwBtn.onclick=()=>openChangePasswordModal();
  };
  // Notifications captured the base profile renderer before unified was loaded.
  if(window.AlmalyNotifications?.hooks)window.AlmalyNotifications.hooks.onUpdateAccountModal=renderAccountModal;
  async function init(){
    Api.restoreSession();
    if(Api.token){
      closeLoginScreen();
      const loaded=await syncFromLiveApi({silent:location.pathname==='/cabinet'});
      if(location.pathname==='/cabinet')window.frameElement?.cabinetReady?.(!!loaded);
    }
  }
  const start=()=>init().catch(e=>{openLoginScreen(e.message);showToast('Проверьте соединение с сервером')})
    .finally(()=>document.body.classList.remove('company-starting'));
  // Session restore must wait for the feed, dispatch and card handlers as well.
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});
  else start();
})();
