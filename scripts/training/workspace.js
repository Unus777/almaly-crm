/* Алмалы Доставка. Одно состояние заказов, клиентов и отчётов из API компании. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const training = document.body.dataset.training === '1';
  const native = {caps:getCaps, nav:renderNav, deals:renderDeals, reset:resetAllSessionState,
    order:openNewOrderModal, account:renderAccountModal, theme:toggleTheme};
  const icon = d => `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  NAV.dispatch = {label:'Доставка',group:'delivery',ic:NAV.courier.ic};
  NAV.assembly = {...NAV.warehouse,label:'Склады'};
  NAV.clients = {label:'База клиентов',group:'crm',ic:icon('M15 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0M16 4a3.5 3.5 0 0 1 0 7M18 15q4 1 4 6')};
  NAV.dash.label='Обзор';
  NAV.reports.label='Кассовая книга';
  NAV.analytics.label='Аналитика';
  NAV.orders.label='Все заказы';
  NAV.ozon.label='Ozon';
  NAV.deals.label='Сделки и воронка';
  const groups=[
    ['logistics','Логистика',NAV.courier.ic,['dispatch','courier','ozon','dealers','avito','orders','assembly','warehouse','moves','map']],
    ['crm','CRM',NAV.clients.ic,['dash','clients','deals','tasks','staff']],
    ['reporting','Отчётность',NAV.analytics.ic,['reports','analytics']]
  ];
  const extra=document.createElement('section');
  extra.id='pane-dispatch';extra.className='pane';
  $('mainWrap').prepend(extra);
  const assembly=document.createElement('section');
  assembly.className='pane';assembly.id='pane-assembly';
  extra.after(assembly);
  const mobile=document.createElement('nav');
  mobile.id='quickSections'; mobile.ariaLabel='Внутри раздела';
  $('mainTop').after(mobile);
  const profileSwitch=$('sideAccountBtn');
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
  const direct=()=>Boolean(state.me?.dedicated?.[state.me.id]);
  normalizeChannel=value=>{
    const s=String(value||'').toLowerCase();
    return /ozon|озон/.test(s)?'ozon':/авито|avito/.test(s)?'avito':
      /dealer|дилер/.test(s)?'dealers':/шоурум|showroom/.test(s)?'showroom':'other';
  };
  channelLabel=ch=>({ozon:'Ozon',avito:'Авито',dealers:'Дилер',showroom:'Шоурум'})[normalizeChannel(ch)]||ch||'Обычный';
  getCaps=()=>{
    const c=native.caps();
    if(c.isPureCourier||c.isPureWarehouse)return c;
    if(c.canSeeOrders){
      c.canSeeMap=true;
      let tabs=c.tabs.filter(t=>!['ozon','avito','dealers','orders','map'].includes(t));
      if(direct())tabs=tabs.filter(t=>!['moves','dash'].includes(t));
      const channels=allowedChannels().length?allowedChannels().map(normalizeChannel):c.isLead||c.isCoordinator?['ozon','dealers','avito']:[];
      const oversight=c.canManageDelivery&&!direct()&&!c.isWarehouse?['assembly']:[];
      c.tabs=[...new Set(['dispatch',...channels.filter(t=>NAV[t]),'orders',...oversight,'map',...tabs])];
    }
    return c;
  };
  function visibleGroups(){
    const c=getCaps();
    return groups.map(([k,label,svg,tabs])=>[k,label,svg,tabs.filter(t=>c.tabs.includes(t==='clients'?'deals':t))]).filter(g=>g[3].length);
  }
  function current(){return state.tab==='deals'&&state.dealsMode==='clients'?'clients':state.tab}
  let previous='', returnTo='', lastUser='', frame, browserGroups=[];
  const targets={};
  function startTab(){
    const c=getCaps();
    if(c.isPureWarehouse)return 'warehouse';
    if(c.isPureCourier)return 'courier';
    if(direct())return normalizeChannel(allowedChannels()[0]);
    if(c.isSales&&!c.isCoordinator&&!c.isLead)return 'clients';
    if(c.isCoordinator&&!c.isLead)return 'dash';
    return 'dispatch';
  }
  function setPage(t){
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
    closeModal();closeSheet();
    renderAll();
    window.scrollTo(0,0);
  }
  window.companyOpenOrder=id=>{
    if(state.orders.some(o=>o.id===id))openOrder(id);
  };
  window.companyNavigate=navigate;
  window.companyMap=ids=>{
    if(Array.isArray(ids))window.companyRouteSelection(ids);
    navigate('map');
  };
  window.companyBack=()=>navigate(returnTo||startTab());
  function feedFrame(){
    if(!frame||state.tab!=='dispatch'||!state.live)return;
    frame.contentWindow?.setCompanyDispatch?.({
      orders:state.orders,shipments:state.rawShipments,staff:state.staff,theme:document.documentElement.dataset.theme
    });
  }
  function ensureDispatch(){
    if(state.tab!=='dispatch')return;
    if(!frame){
      frame=document.createElement('iframe');frame.title='Доставки по дням';
      frame.onload=feedFrame;frame.src='/dispatch/';extra.append(frame);
    }else feedFrame();
  }
  const count=t=>({
    tasks:state.tasks.filter(x=>x.overdue&&!x.done&&!x.cancelled).length,
    dash:state.handoffs.filter(x=>!x.accepted).length,
    warehouse:state.rawJobs.filter(x=>x.state!=='shipped').length,
    assembly:state.rawJobs.filter(x=>x.state==='issue').length,
    courier:state.rawShipments.filter(x=>!['delivered','cancelled','failed','partial'].includes(x.state)).length,
    moves:AlmalyOps.moves.filter(m=>m.state!=='received').length
  })[t];
  function buildNav(){
    if(!state.live)return;
    const active=current();
    if(active==='map'&&previous&&previous!=='map')returnTo=previous;
    if(active!=='map')window.companyDisposeMap?.();
    const menus=visibleGroups();
    browserGroups=menus;
    const group=menus.find(g=>g[3].includes(active))||menus[0];
    if(!group)return;
    targets[group[0]]=active==='map'?(returnTo&&group[3].includes(returnTo)?returnTo:group[3][0]):active;
    const renderLink=t=>{
      const n=count(t);
      return `<button type="button" data-company="${t}" ${t===active?'aria-current="page"':''}>${NAV[t].ic}<span>${NAV[t].label}</span>${n?`<i class="cnt">${n}</i>`:''}</button>`;
    };
    const category=([key,label,svg,tabs])=>`<button type="button" class="co-group" data-section="${key}" aria-pressed="${group[0]===key}">${svg}<span>${label}</span></button>`;
    $('sideNav').innerHTML=menus.map(g=>`<section>${category(g)}<div class="co-links">${g[3].map(renderLink).join('')}</div></section>`).join('');
    $('mobNav').innerHTML=menus.length>1?menus.map(category).join(''):group[3].map(renderLink).join('');
    mobile.innerHTML=menus.length>1?group[3].map(renderLink).join(''):'';
    $('pageTitle').textContent=NAV[active].label;
    $('pageSub').textContent=group[1]+'  /  '+(training?'Учебная база':new Date().toLocaleDateString('ru',{day:'numeric',month:'long'}));
    const actor=training&&profiles.find(p=>p[0]===sessionStorage.getItem('training-actor'));
    if(actor){
      $('topPresence').querySelector('span').textContent=actor[1]+' · '+actor[2];
      $('pageSub').textContent=actor[1]+' · Учебная база';
    }
    $('sideSub').textContent=training?'Сменить кабинет':getEffectiveProfile().roleLabel;
    document.title=NAV[active].label+' · Алмалы Доставка';
    if(active==='deals'||active==='clients'){
      $('topPrimaryAct').innerHTML=active==='clients'?(getCaps().canCreateClient?'<button class="btn pri sm" onclick="openNewClientModal()">+ Клиент</button>':''):(getCaps().canCreateDeal?'<button class="btn pri sm" onclick="openNewDealModal()">+ Сделка</button>':'');
    }
    if(active==='dispatch'&&getCaps().canCreateOrder)$('topPrimaryAct').innerHTML='<button class="btn pri sm" onclick="openNewOrderModal()">+ Заказ</button>';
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
  }
  for(const el of [$('sideNav'),$('mobNav'),mobile])el.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.dataset.section){
      const g=browserGroups.find(x=>x[0]===b.dataset.section);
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
    frame?.remove();frame=null;previous=lastUser=returnTo='';
    window.companyDisposeMap?.();mobile.innerHTML='';assembly.replaceChildren();
    for(const k in targets)delete targets[k];
    return native.reset(...args);
  };
  openNewOrderModal=async(...args)=>{
    await native.order(...args);
    const channel=$('noChan'),coord=$('noCoord');
    if(!channel)return;
    const allowed=allowedChannels();
    const choices=allowed.length?allowed:['Дилер','Авито','Опт','Ozon','Шоурум','Обычный'];
    const old=channel.value;
    channel.replaceChildren(...choices.map(x=>new Option(x,x,false,x===old)));
    if(choices.length===1)channel.disabled=true;
    if(!getCaps().isLead&&coord){coord.value=state.me.id;coord.disabled=true}
    else if(coord){
      const people=[...coord.options];
      const filter=()=>{
        const options=people.filter(x=>!state.me.dedicated?.[x.value]||state.me.dedicated[x.value]===channel.value);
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

  // Multi-profile shortcuts are available on the explicitly isolated database only.
  let profiles=[];
  async function enter(slug){
    const res=await fetch('/training/enter/'+encodeURIComponent(slug),{method:'POST',headers:{'X-Training':'1'}});
    if(!res.ok)throw Error('Кабинет недоступен');
    const {token}=await res.json();
    if(Api.token)await Api.logout().catch(()=>{});
    Api.configure({mode:'live',token,baseUrl:location.origin});
    sessionStorage.setItem('training-actor',slug);
  }
  function picker(){
    $('modalBody').classList.add('wide-m');
    $('modalBody').innerHTML=`<div class="sh-head"><h2>Кабинеты сотрудников</h2><button class="xbtn" aria-label="Закрыть" onclick="closeModal()">✕</button></div>
    <p class="co-note">Учебная база общая для всех кабинетов. Используйте вымышленные данные.</p>
    <input id="coLookup" type="search" aria-label="Поиск кабинета" placeholder="Имя, отдел или точка">
    <div class="co-people">${profiles.map(([slug,name,label,desc])=>`<button data-person="${esc(slug)}" aria-pressed="${slug===sessionStorage.getItem('training-actor')}"><b>${esc(name)}</b><small>${esc(label)}</small><span>${esc(desc)}</span></button>`).join('')}</div>`;
    $('modal').classList.add('show');
    const people=$('modalBody').querySelectorAll('[data-person]');
    $('coLookup').oninput=e=>{
      const q=e.target.value.trim().toLowerCase();
      people.forEach(b=>b.hidden=!b.textContent.toLowerCase().includes(q));
    };
    people.forEach(b=>b.onclick=()=>{
      location.assign('/?profile='+encodeURIComponent(b.dataset.person));
    });
  }
  renderAccountModal=()=>{
    native.account();
    const url=$('apiUrl');if(!url)return;
    let el=url.closest('label').previousElementSibling;
    while(el){const next=el.nextElementSibling;el.remove();el=next}
    $('modalBody').insertAdjacentHTML('beforeend','<button class="btn ghost" id="logoutBtn" onclick="doLogout()">Выйти</button>');
  };
  async function init(){
    Api.token=sessionStorage.getItem('almaly_crm_api_token')||'';
    if(training){
      profiles=await (await fetch('/training/profiles')).json();
      const slug=new URLSearchParams(location.search).get('profile');
      if(slug||!Api.token)await enter(slug||'director');
      history.replaceState(null,'','/'+location.hash);
      profileSwitch.onclick=picker;$('mobAccountBtn').onclick=picker;
      $('topPresence').onclick=picker;$('topPresence').title='Сменить кабинет';
      $('loginForm').hidden=true;
      $('loginOverlay').querySelector('.login-card').insertAdjacentHTML('beforeend','<a class="btn pri" href="/?profile=director">Войти в учебную базу</a>');
    }
    if(Api.token){
      closeLoginScreen();await syncFromLiveApi();
    }
  }
  init().catch(e=>{openLoginScreen(e.message);showToast('Проверьте соединение с сервером')})
    .finally(()=>document.body.classList.remove('company-starting'));
})();
