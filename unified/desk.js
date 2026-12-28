// Кабинеты компании. Представления используют общие данные и штатные действия CRM.
(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  const views=window.AlmalyViews;
  const caps=()=>getCaps();
  // A filter rebuilds the popover. The global outside click handler otherwise
  // sees the detached filter button as a click outside the popover.
  $('notifPopover').addEventListener('click',event=>event.stopPropagation());

  const build=buildOrderViewModel;
  buildOrderViewModel=(raw,detail,ctx)=>{
    const order=build(raw,detail,ctx);
    const extra=ctx.shipments.filter(s=>s.order_id===order.id).map(s=>ctx.whById[s.warehouse_id]?.code);
    order.warehouses=[...new Set([...order.warehouses,...extra.filter(Boolean)])];
    return order;
  };
  function groupOf(order){
    const jobs=order.picks,ships=order.shipments;
    if(['closed','cancelled'].includes(order.state)||ships.length&&ships.every(s=>['delivered','cancelled'].includes(s.state)))return 'completed';
    if(jobs.some(j=>j.state==='issue')||order.transferReq?.status==='pending'||ships.some(s=>s.state==='failed'))return 'issues';
    if(ships.some(s=>s.state==='in_transit'))return 'in_delivery';
    if(jobs.some(j=>['new','accepted','picking'].includes(j.state)))return 'picking';
    if(jobs.length&&jobs.every(j=>['packed','shipped'].includes(j.state)))return 'ready_ship';
    return order.docs.some(d=>d.kind==='packing')?'ready_wh':'wait_docs';
  }
  const route=()=>new Map(state.rawHandoffs.map(h=>[h.id,h.coordinator_id]));
  const queues={
    handoffs_new:'Входящие',handoffs_work:'Оформить заказ',issues:'Проблемы',wait_docs:'Нужен PDF',
    ready_wh:'Передать на склад',picking:'На сборке',ready_ship:'К отгрузке',in_delivery:'В пути',completed:'Закрытые'
  };
  views.buildCoordinatorQueuesHtml=({orders,handoffs})=>{
    const owners=route(),linked=new Set(orders.map(o=>o.dealId));
    const groups=Object.fromEntries(Object.keys(queues).map(k=>[k,[]]));
    for(const h of handoffs){
      if(!owners.has(h.id))continue;
      if(!h.accepted)groups.handoffs_new.push(h);
      else if(!linked.has(h.dealId))groups.handoffs_work.push(h);
    }
    for(const o of orders)groups[groupOf(o)].push(o);
    const keys=Object.keys(queues).filter(k=>groups[k].length);
    if(!keys.length)return '<p class="co-note">Когда менеджер передаст сделку, она появится здесь.</p>';
    if(!keys.includes(views.coordQueue))views.coordQueue=keys[0];
    const active=views.coordQueue;
    const tabs=keys.map(k=>`<button type="button" class="coord-q" aria-pressed="${active===k}"
      onclick="AlmalyViews.coordQueue='${k}';renderDash()">${queues[k]} <i>${groups[k].length}</i></button>`).join('');
    function handoff(h){
      const mine=caps().isCoordinator&&owners.get(h.id)===state.me.id;
      const link=`<button class="btn ghost xs" data-related="deals" data-key="${esc(h.dealId)}">Открыть сделку</button>`;
      const action=mine&&!h.accepted?`<button class="btn pri xs" onclick="acceptHandoff('${esc(h.id)}')">Принять в работу</button>`:
        mine&&h.accepted&&caps().canCreateOrder?`<button class="btn pri xs" onclick="openNewOrderModalFromDeal('${esc(h.dealId)}')">Создать заказ из сделки</button>`:link;
      return `<article class="ocard co-assigned" data-entity-id="${esc(h.dealId)}">
        <div class="ocard-top"><b>${esc(h.client)}</b><b class="num">${fmtRub(h.amount)}</b></div>
        <div class="ocard-main">${h.sku?.length>120
          ?`<details class="s20-lines"><summary>Состав заказа</summary><span>${esc(h.sku)}</span></details>`
          :`<span>${esc(h.sku)}</span>`}</div>
        <div class="ocard-foot"><span>${esc(h.manager)} → ${esc(h.coordinatorName)}</span>${action}</div></article>`;
    }
    function order(o){
      const warehouses=o.warehouses.map(code=>state.warehouses.find(w=>w.code===code)?.name||code);
      const cue=orderCue.order(o);
      return `<article class="ocard" data-cue="${cue.tone}" data-entity-id="${esc(o.shipmentId||o.id)}" onclick="openOrder('${esc(o.id)}')">
        <div class="ocard-top"><span class="pill blue">${esc(o.cb||'№ '+o.number)}</span>
        <b class="num">${o.hasUnpriced?'Уточнить цену':fmtRub(o.amount)}</b></div>
        <div class="ocard-main"><b>${esc(o.client)}</b><span>${esc(o.itemsSummary||o.address||'Адрес не указан')}</span></div>
        <div class="ocard-foot"><span>${esc(warehouses.join(' + ')||'Склад не назначен')}</span><span class="cue-text">${esc(cue.label)}</span></div>
        </article>`;
    }
    return `<div class="sec-h"><h3>Очередь работы</h3></div><div class="coord-queues">${tabs}</div>
      <div class="co-work">${groups[active].map(active.startsWith('handoffs')?handoff:order).join('')}</div>`;
  };
  function resetTasks(filter='all'){
    Object.assign(state,{taskQuery:'',taskFilter:filter,taskDeptFilter:'all',taskOwnerFilter:'all',taskPriorityFilter:'all'});
  }
  const dash=renderDash;
  renderDash=()=>{
    dash();
    const [incoming,warehouse,orders,late]=$('pane-dash').querySelectorAll('.opstats button');
    if(!late)return;
    augment($('pane-dash'));
    if(!caps().canSeeCashbooks){
      const count=state.rawHandoffs.filter(h=>!h.accepted_at).length;
      incoming.querySelector('b').textContent=count;
      incoming.onclick=()=>{
        if(!count)return showToast('Новых передач нет');
        views.coordQueue='handoffs_new';renderDash();
        $('pane-dash').querySelector('.coord-queues')?.scrollIntoView({block:'nearest'});
      };
      if(caps().tabs.includes('assembly'))warehouse.onclick=()=>window.companyNavigate('assembly');
    }
    late.onclick=()=>{resetTasks('late');window.companyNavigate('tasks')};
    orders.querySelector('b').textContent=window.allOrderRows023().length;
    orders.onclick=()=>{
      resetOrders();
      internalOnly=false;
      window.openFeed020('ordersFeed');
    };
    renderBottlenecks039($('pane-dash'));
  };
  function renderBottlenecks039(pane){
    pane.querySelector('#coBottlenecks')?.remove();
    if(!state.live||!caps().canSeeOrders)return;
    const stats=pane.querySelector('.opstats');
    if(!stats)return;
    const all=window.allOrderRows023();
    const openRows=all.filter(r=>r.active&&!r.fbs&&r.channel!=='Заявки');
    const cleanDriver=r=>{
      const v=String(r.pool?r.pool.ownerName||'':r.driver||'').trim();
      return !v||/^(?:не\s+назначен|без\s+курьера|[-–—])$/i.test(v)?'':v;
    };
    const noCb=openRows.filter(r=>!(r.has_cb??(r.cb&&r.cb!==r.number))).length;
    const noCourier=openRows.filter(r=>!r.has_courier&&!cleanDriver(r)&&(!r.internalId||r.delivery)).length;
    const mismatch=all.filter(r=>r.different||r.ozon_status_mismatch).length;
    const whIssues=(state.rawJobs||[]).filter(j=>j.state==='issue').length;
    const bar=document.createElement('section');
    bar.id='coBottlenecks';
    bar.className='co-bottlenecks';
    bar.setAttribute('aria-label','Узкие места сейчас');
    const items=[
      ['nocb','Без накладной ЦБ',noCb,'amber',()=>{resetOrders();internalOnly=false;window.openFeedMode039?.('ordersFeed','nocb')}],
      ['free','Без курьера',noCourier,'amber',()=>{resetOrders();internalOnly=false;window.openFeedMode039?.('ordersFeed','free')}],
      ['check','Расхождение статусов',mismatch,'red',()=>{resetOrders();internalOnly=false;window.openFeedMode039?.('ordersFeed','check')}],
      ['wh','Проблемы на складе',whIssues,'red',()=>{
        if(window.AlmalyViews)window.AlmalyViews.whTab='issue';
        const target=caps().tabs.includes('warehouse')?'warehouse':caps().tabs.includes('assembly')?'assembly':'orders';
        window.companyNavigate(target);
      }]
    ];
    for(const [key,title,count,tone,fn] of items){
      const btn=document.createElement('button');
      btn.type='button';
      btn.dataset.bottleneck=key;
      btn.dataset.tone=count>0?tone:'zero';
      btn.innerHTML=`<span>${esc(title)}</span><b>${count}</b>`;
      btn.onclick=fn;
      bar.append(btn);
    }
    stats.after(bar);
  }
  let filtersOpen=false;
  function resetOrders(){
    filtersOpen=false;
    Object.assign(state,{orderPayFilter:'all',orderQuery:'',orderFilter:'all',avitoDeliveryFilter:'all'});
  }
  // A read projection keeps marketplace IDs out of native payment, warehouse
  // and document mutations. The portal inbox has its own lifecycle.
  const sourceOrders=()=>state.me?.board?.rows?.filter(r=>r.channel!=='Заявки')||[];
  window.allOrderRows023=()=>{
    if(!state.live||!state.me||!caps().canSeeOrders)return [];
    const sources=sourceOrders();
    const linked=new Set(sources.map(r=>r.crmOrderId).filter(Boolean));
    const native=state.orders.filter(o=>!linked.has(o.id)).map(o=>{
      const channel=channelLabel(o.channel);
      const active=!['closed','cancelled'].includes(o.state);
      return {
        id:'crm-'+o.id,internalId:o.id,channel:channel==='Дилер'?'Дилеры':channel,
        number:String(o.number),shop:channel+' · CRM',cb:o.cb,
        address:o.address==='—'?'':o.address,phone:o.phone,name:o.client,
        driver:o.courier,day:o.scheduledOn,window:o.shipments[0]?.delivery_window,
        active,status:o.stageLabel,doc:o.docs.some(d=>d.kind==='packing'),
        delivery:o.shipments.some(s=>s.method==='courier'),items:o.items,packs:o.itemsSummary
      };
    });
    return [...native,...sources];
  };
  let internalOnly=false;
  const aliases=['ozon','avito','dealers','orders'];
  const nav=renderNav;
  let lastTab;
  renderNav=()=>{
    nav();
    if(state.tab!=='deals')closeSales();
    if(aliases.includes(state.tab)&&lastTab!==state.tab){resetOrders();internalOnly=false}
    lastTab=state.tab;
  };
  // The same detail node is the desktop column and the phone sheet. Rebinding
  // after a refresh preserves the open record, the list offset and a draft.
  const phone=matchMedia('(max-width:959px)');
  let sales=null;
  function closeSales(restore=false){
    if(!sales)return;
    const pane=$('pane-deals'),{offset,client}=sales;
    sales=null;
    pane.classList.remove('co-detail');
    const right=pane.querySelector('.crm-right');
    right?.removeAttribute('role');
    right?.removeAttribute('aria-modal');
    right?.removeAttribute('aria-label');
    right?.querySelector('.sales-bar')?.remove();
    if(!restore)return;
    if(client){Object.assign(state,client);renderDeals()}
    pane.querySelector('.crm-left .sel')?.focus({preventScroll:true});
    window.scrollTo(0,offset);
  }
  phone.addEventListener('change',()=>closeSales());
  function salesPanel(pane,previous){
    const right=pane.querySelector('.crm-right.always');
    const id=pane.querySelector('.crm-left .sel')?.dataset.entityId;
    if(!id||!right||!phone.matches||state.tab!=='deals'||!caps().canSeeDeals)return closeSales();
    if(sales?.id&&sales.id!==id)return closeSales(true);
    if(!sales)sales={offset:window.scrollY};
    sales.id=id;
    sales.tab=state.clientTab;
    pane.classList.add('co-detail');
    const label=state.dealsMode==='clients'?'Клиент':'Сделка';
    right.setAttribute('role','dialog');
    right.setAttribute('aria-modal','true');
    right.setAttribute('aria-label',label);
    const bar=document.createElement('div');
    bar.className='sales-bar';
    bar.innerHTML=`<button type="button" class="co-return">← ${sales.client?'К клиенту':'К списку'}</button>
      <strong>${label}</strong><button type="button" class="sales-close xbtn" aria-label="Закрыть">×</button>`;
    right.prepend(bar);
    bar.querySelector('.sales-close').onclick=()=>closeSales(true);
    bar.querySelector('.co-return').onclick=()=>{
      if(!sales.client)return closeSales(true);
      Object.assign(state,sales.client);
      sales.id=null;
      sales.client=null;
      renderDeals();
    };
    const split=right.parentElement;
    if(!previous)split.classList.add('sales-enter');
    split.onclick=e=>{if(e.target===split)closeSales(true)};
    if(previous&&previous.id===id&&previous.tab===state.clientTab){
      right.scrollTop=previous.top;
      if($('clCommInp')&&previous.draft!=null)$('clCommInp').value=previous.draft;
      if(previous.writing)$('clCommInp')?.focus({preventScroll:true});
    }else{
      bar.querySelector('.co-return').focus({preventScroll:true});
    }
  }
  document.addEventListener('keydown',e=>{
    if(!sales||document.querySelector('#modal.show,#orderSheet.show,dialog[open]'))return;
    if(e.key==='Escape'){e.preventDefault();closeSales(true);return}
    if(e.key!=='Tab')return;
    const controls=$('pane-deals').querySelectorAll('.crm-right :is(button,input,select,a[href]):not(:disabled)');
    const first=controls[0],last=controls[controls.length-1];
    if(document.activeElement===(e.shiftKey?first:last)){
      e.preventDefault();(e.shiftKey?last:first).focus();
    }
  },true);
  const deals=renderDeals;
  renderDeals=()=>{
    const pane=$('pane-deals');
    const previous=sales&&{id:sales.id,top:pane.querySelector('.crm-right')?.scrollTop,
      tab:sales.tab,draft:$('clCommInp')?.value,writing:document.activeElement?.id==='clCommInp'};
    deals();
    augment(pane,(state.dealsQuery||state.clientKindFilter!=='all')&&(()=>{
      state.dealsQuery='';state.clientKindFilter='all';renderDeals();
    }));
    if(!caps().canCreateDeal){
      pane.querySelectorAll('[onclick^="openHandoffModal"],[onclick^="advanceDeal"]').forEach(button=>button.remove());
    }
    for(const button of pane.querySelectorAll('[onclick^="openNewOrderModalFromDeal"]')){
      const order=state.orders.find(o=>o.dealId&&button.getAttribute('onclick').includes(o.dealId));
      if(!order)continue;
      button.textContent='Ещё заказ';
      const open=document.createElement('button');
      open.className='btn pri sm';open.textContent='Открыть '+(order.cb||'№ '+order.number);
      open.onclick=()=>openOrder(order.id);button.before(open);
    }
    if(sales)salesPanel(pane,previous);
  };
  function augment(pane,clear){
    if(!pane)return;
    for(const card of pane.querySelectorAll('article.ocard[onclick]')){
      card.tabIndex=0;card.setAttribute('role','button');
    }
    const bar=pane.querySelector('.bar');
    if(bar&&clear){
      const reset=document.createElement('button');
      reset.className='co-clear';reset.textContent='Сбросить';reset.onclick=clear;
      bar.append(reset);
    }
    const right=pane.querySelector('.crm-right.always');
    if(pane.id!=='pane-tasks')return;
    if(!right?.firstElementChild){pane.classList.remove('co-detail');return}
    const back=document.createElement('button');
    back.className='btn ghost sm co-return';back.textContent='← К списку';
    back.onclick=()=>{
      pane.classList.remove('co-detail');
      const selected=pane.querySelector('.crm-left .ocard.sel');
      selected?.focus({preventScroll:true});selected?.scrollIntoView({block:'center'});
    };
    right.prepend(back);
  }
  window.companyReveal=()=>{
    if(innerWidth>=960)return;
    const pane=document.querySelector('.pane.active:is(#pane-deals,#pane-tasks)');
    if(pane?.id==='pane-deals'){
      if(!sales)salesPanel(pane);
      return;
    }
    if(!pane?.querySelector('.co-return'))return;
    pane.classList.add('co-detail');
    window.scrollTo(0,0);
  };
  document.addEventListener('click',event=>{
    if(event.target.closest('[data-company],[data-section],#brandReplayBtn')){
      closeSales();
      document.querySelectorAll('.co-detail').forEach(p=>p.classList.remove('co-detail'));
    }
    if(sales&&event.target.closest('#pane-deals .crm-right [onclick*="state.selectedDealId="]')){
      // A phone or INN from the client search would hide the linked deal.
      sales.client={selectedClientId:state.selectedClientId,clientTab:state.clientTab,
        dealsMode:state.dealsMode,dealsQuery:state.dealsQuery,clientKindFilter:state.clientKindFilter};
      sales.id=null;
      state.dealsQuery='';
    }
    if(event.target.closest('[onclick*="state.selectedTaskId="]')){
      resetTasks();requestAnimationFrame(window.companyReveal);
    }
  },true);
  const notices=window.AlmalyNotifications.hooks;
  const jump=notices.navigate;
  notices.navigate=async notice=>{
    const task=notice.link_tab==='tasks'||notice.kind?.startsWith('task.');
    if(task)resetTasks();
    await jump(notice);
    if(task)window.companyReveal();
  };
  const taskList=renderTasks;
  renderTasks=()=>{
    taskList();
    const filtered=state.taskQuery||[state.taskFilter,state.taskOwnerFilter,state.taskDeptFilter,state.taskPriorityFilter].some(v=>v!=='all');
    augment($('pane-tasks'),filtered&&(()=>{resetTasks();renderTasks()}));
  };
  const orderList=renderOrders;
  const nativeOrdersInto=renderOrdersInto;
  function hasFeed(){
    return state.live && state.tab==='orders' && caps().canSeeOrders && sourceOrders().length>0;
  }
  const qty=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:3});
  const nativeIcon=path=>`<svg class="ic" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
  const pin=nativeIcon('M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z');
  const clock=nativeIcon('M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2');
  const box=nativeIcon('M3 7l9-5 9 5v10l-9 5-9-5ZM3 7l9 5 9-5M12 12v10');
  function nativeFilters(pane){
    const bar=pane.querySelector(':scope > .bar');
    const shipping=bar?.querySelector('.chips'),payment=bar?.nextElementSibling;
    if(!shipping||!payment?.matches('.chips'))return;
    const count=[shipping,payment].filter(group=>group.querySelector('.chip[aria-pressed=true]:not(:first-child)')).length;
    const total=pane.querySelectorAll('.native-orders .ocard').length;
    const panel=document.createElement('div');
    panel.id=pane.id+'-filters';
    panel.className='native-filterpanel';
    panel.append(shipping,payment);
    const clear=bar.querySelector('.co-clear');
    if(clear)panel.append(clear);
    const done=document.createElement('button');
    done.type='button';done.className='native-results';
    done.textContent=total?'Показать · '+total:'Нет заказов';
    panel.append(done);
    const toggle=document.createElement('button');
    toggle.type='button';toggle.className='native-filters';
    toggle.setAttribute('aria-controls',panel.id);
    toggle.setAttribute('aria-expanded',String(filtersOpen));
    toggle.classList.toggle('has-filter',count>0);
    toggle.innerHTML=nativeIcon('M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0')+'Фильтры'+(count?' · '+count:'');
    toggle.onclick=done.onclick=()=>{
      filtersOpen=!filtersOpen;
      toggle.setAttribute('aria-expanded',String(filtersOpen));
      if(!filtersOpen)toggle.focus({preventScroll:true});
    };
    bar.onkeydown=e=>{if(e.key==='Escape'&&filtersOpen)toggle.click()};
    bar.classList.add('native-filterbar');
    bar.append(toggle,panel);
  }
  function paymentText(o){
    const paid=Number.isFinite(o.paid)&&o.paid>0?'Оплачено '+fmtRub(o.paid):'';
    const priceKnown=!o.hasUnpriced&&Number.isFinite(o.amount);
    if(!priceKnown)return `<span data-tone="amber">Уточнить цену</span>${paid?`<small>${esc(paid)}</small>`:''}`;
    if(o.remaining<0)return `<span data-tone="amber">Переплата ${esc(fmtRub(-o.remaining))}</span>`;
    if(o.remaining>0)return `<span data-tone="amber">${paid?'Остаток':'К оплате'} ${esc(fmtRub(o.remaining))}</span>${paid?`<small>${esc(paid)}</small>`:''}`;
    return paid?`<span data-tone="green">${esc(paid)}</span>`:esc(PAY_STATE_RU[o.paymentState]?.label||'Оплата не указана');
  }
  // Keep the native filter and notification IDs intact. openOrder owns the
  // single editable detail view on both desktop and mobile.
  // Only decorate the visible CRM list, never the external orders feed.
  function nativeCards(pane){
    const split=pane?.querySelector(':scope > .crm-split');
    if(!split)return;
    split.classList.add('native-orders');
    split.querySelector('.crm-right')?.remove();
    const byId=new Map(state.orders.map(o=>[String(o.shipmentId||o.id),o]));
    const warehouses=new Map(state.warehouses.map(w=>[w.code,w.name]));
    const role=caps(),me=state.me?.id;
    const owned=new Set(role.isSales?state.clients.filter(c=>me&&c.manager_id===me).map(c=>c.id):[]);
    for(const card of split.querySelectorAll('.crm-left > article.ocard[data-entity-id]')){
      const o=byId.get(card.dataset.entityId);
      // Match the server's order scope. Never keep a stale card after a role change.
      if(!o||state.live&&!(role.isLead||role.isCoordinator&&me&&o.coordinatorId===me||role.isSales&&owned.has(o.clientId))){
        card.remove();
        continue;
      }
      const ref=o.number?'№ '+o.number:o.cb||'Заказ';
      const cue=orderCue.order(o);
      card.dataset.cue=cue.tone;
      const warehouse=o.warehouses.map(w=>warehouses.get(w)||w).join(' + ')||'Склад не назначен';
      const cargo=[[o.packs,'уп.'],[o.m2,'м²'],[o.weightKg,'кг']]
        .filter(([n])=>n>0&&Number.isFinite(n)).map(([n,u])=>`<span>${qty.format(n)} ${u}</span>`).join('');
      card.removeAttribute('onclick');
      card.innerHTML=`
        <div class="native-head"><span class="native-channel">${esc(channelLabel(o.channel))}</span>
          <span class="native-stage cue-text">${esc(cue.label)}</span></div>
        <div class="native-open"><strong>${esc(ref)}</strong>${o.cb&&o.cb!==ref?`<span>${esc(o.cb)}</span>`:''}</div>
        <b class="native-customer">${esc(o.client)}</b>
        <div class="native-line">${pin}<span class="native-address">${esc(o.address&&o.address!=='—'?o.address:'Адрес не указан')}</span></div>
        <div class="native-line">${clock}<span>${esc(o.shipOn)}</span></div>
        ${o.itemsSummary?`<div class="native-items">${esc(o.itemsSummary)}</div>`:''}
        <div class="native-cargo">${cargo}</div>
        <div class="native-line">${box}<span>${esc(warehouse)}</span><span>${esc(o.courier||o.deliveryType)}</span></div>
        <div class="native-status">Сборка · ${esc(o.whStateLabel)} &nbsp; Доставка · ${esc(o.delivStateLabel)}</div>
        <div class="native-foot">
          <div>${paymentText(o)}</div>
          <button type="button" class="native-action" aria-haspopup="dialog">Открыть заказ</button>
        </div>`;
      card.onclick=()=>openOrder(o.id);
    }
  }
  renderOrdersInto=(paneId,scope)=>{
    if(paneId==='pane-orders' && hasFeed() && !internalOnly)return;
    nativeOrdersInto(paneId,scope);
    if(paneId==='pane-'+state.tab&&['avito','orders'].includes(state.tab)&&state.mode!=='unauth')nativeCards($(paneId));
  };
  const sessionReset=resetAllSessionState;
  resetAllSessionState=(...args)=>{
    closeSales();
    filtersOpen=false;
    internalOnly=false;
    lastTab=null;
    return sessionReset(...args);
  };
  renderOrders=()=>{
    orderList();
    for(const tab of aliases){
      if(tab==='orders'&&hasFeed()&&!internalOnly)continue;
      const filtered=state.orderQuery||state.orderPayFilter!=='all'||(tab==='avito'?state.avitoDeliveryFilter:state.orderFilter)!=='all';
      const pane=$('pane-'+tab);
      augment(pane,filtered&&(()=>{resetOrders();renderOrders()}));
      if(tab===state.tab&&pane?.querySelector('.native-orders'))nativeFilters(pane);
    }
    if(!hasFeed())return;
    const pane=$('pane-orders');
    if(!internalOnly){
      let feed=pane.querySelector('[data-all-orders]');
      if(!feed){
        feed=document.createElement('div');
        feed.dataset.allOrders='';
        pane.replaceChildren(feed);
      }
      window.renderFeed020('ordersFeed',feed);
    }
    pane.querySelector('.co-order-mode')?.remove();
    if(!state.orders.length){internalOnly=false;return}
    const mode=document.createElement('div');
    mode.className='chips co-order-mode';
    mode.setAttribute('role','group');
    mode.setAttribute('aria-label','Раздел заказов');
    for(const [local,label] of [[false,'Все источники'],[true,'Созданы в CRM · '+state.orders.length]]){
      const button=document.createElement('button');
      button.type='button';
      button.className='chip';
      button.setAttribute('aria-pressed',String(internalOnly===local));
      button.textContent=label;
      button.onclick=()=>{
        internalOnly=local;
        resetOrders();
        if(local)renderOrders();
        else window.openFeed020('ordersFeed');
      };
      mode.append(button);
    }
    pane.prepend(mode);
  };
  const newTask=openNewTaskModal,saveTask=saveNewTask;
  openNewTaskModal=(...args)=>{
    newTask(...args);
    const owner=$('ntOwner'),orders=$('ntOrd');
    if(!owner)return;
    owner.prepend(new Option('Выберите сотрудника','',true,true));
    owner.value='';
    for(const o of state.orders.slice(30))orders.add(new Option((o.cb||'№ '+o.number)+' · '+o.client,o.id));
    const grid=$('modalBody').querySelector('.chk-grid');
    const more=document.createElement('details');
    more.className='co-assist';
    more.innerHTML='<summary>Соисполнители</summary>';
    grid.parentNode.replaceWith(more);more.append(grid);
    const update=()=>{
      const inputs=[...grid.querySelectorAll('input')];
      for(const field of inputs){
        field.disabled=field.value===owner.value;
        if(field.disabled)field.checked=false;
      }
      const n=inputs.filter(f=>f.checked).length;
      more.firstElementChild.textContent='Соисполнители'+(n?' · '+n:'');
    };
    owner.onchange=grid.onchange=update;
  };
  saveNewTask=(...args)=>{
    if(!$('ntOwner').value){$('ntOwner').focus();return showToast('Выберите ответственного')}
    return saveTask(...args);
  };
  const itemRows=_renderOrderItemRows;
  _renderOrderItemRows=()=>{
    if(!$('noItemsWrap'))return;
    itemRows();
    const labels={sku:'Артикул',name:'Товар',unit:'Ед. изм.',qty:'Количество',price:'Цена за ед., ₽'};
    for(const input of $('noItemsWrap').querySelectorAll('[data-f]')){
      const label=document.createElement('label');
      label.textContent=labels[input.dataset.f];input.before(label);label.append(input);
      if(input.type==='number')input.inputMode='decimal';
      if(input.dataset.f==='qty'&&input.value==='0')input.value='';
    }
    for(const del of $('noItemsWrap').querySelectorAll('.xbtn'))del.ariaLabel='Удалить позицию';
  };
  const newOrder=openNewOrderModal;
  openNewOrderModal=async(...args)=>{
    await newOrder(...args);
    const wrap=$('noItemsWrap');
    if(!wrap)return;
    wrap.closest('.field').querySelector('span').textContent='Товары';
    wrap.querySelector('[data-f=qty]').value='';
    const add=wrap.closest('.field').querySelector('button');
    add.onclick=()=>{
      _readOrderItemRows();
      _orderDraftItems.push({sku:'',name:'',unit:'уп.',quantity:'',unit_price:''});
      _renderOrderItemRows();
      wrap.querySelector('.item-row-edit:last-child [data-f=sku]').focus();
    };
    wrap.insertAdjacentHTML('afterend','<small class="co-note">Укажите количество для каждой позиции. Если цена пока неизвестна, оставьте её пустой.</small>');
    const method=$('noMethod'),courier=$('noCour');
    method.onchange=()=>{
      courier.disabled=method.value!=='courier';
      if(courier.disabled)courier.value='';
    };
    if($('noChan').value==='Авито'){
      const kind=$('noNcKind');
      const retail=[...kind.options].find(o=>/частн|розниц|физлицо/i.test(o.textContent));
      if(retail)kind.value=retail.value;
    }
  };
  // Do not silently drop one incomplete line when the other lines are valid.
  const createOrder=Api.createOrder.bind(Api);
  Api.createOrder=body=>{
    const drafts=[...document.querySelectorAll('#noItemsWrap .item-row-edit [data-f=price]')];
    const items=body.items.map((item,index)=>
      drafts[index]?.value===''?{...item,unit_price:null}:item);
    const form=$('noItemsWrap');
    const request_id=form.dataset.requestId ||= Api.uuid();
    return createOrder({...body,items,request_id});
  };
  const submit=saveNewOrder;
  saveNewOrder=(...args)=>{
    const rows=[...$('noItemsWrap').querySelectorAll('.item-row-edit')];
    for(const [index,row] of rows.entries()){
      const input=f=>row.querySelector('[data-f='+f+']');
      const qty=input('qty'),price=input('price');
      if(!input('sku').value.trim()&&!input('name').value.trim()&&!qty.value&&!price.value&&rows.length===1)break;
      const invalid=!input('sku').value.trim()&&!input('name').value.trim()?input('sku'):
        !qty.value||!qty.validity.valid?qty:!price.validity.valid?price:null;
      if(invalid){
        invalid.focus();showToast('Позиция '+(index+1)+' · проверьте поле «'+invalid.parentNode.textContent+'»');return;
      }
    }
    return submit(...args);
  };
  const staffTable=renderStaff,activate=toggleStaffActive;
  renderStaff=()=>{
    const query=$('coStaff')?.value||'';
    staffTable();
    const pane=$('pane-staff'),list=pane.querySelector('.rows');
    if(!list)return;
    const search=document.createElement('input');
    search.id='coStaff';search.type='search';search.placeholder='Имя, роль, склад или касса';search.ariaLabel=search.placeholder;
    search.value=query;
    pane.prepend(search);
    search.oninput=()=>{
      for(const row of list.children)row.hidden=!row.textContent.toLowerCase().includes(search.value.trim().toLowerCase());
    };
    search.oninput();
    const self=state.adminStaff.findIndex(s=>s.id===state.me.id);
    list.children[self]?.querySelector('[onclick^=toggleStaffActive]')?.remove();
  };
  toggleStaffActive=id=>{
    const member=state.adminStaff.find(s=>s.id===id);
    if(!member||member.id===state.me.id)return;
    const prompt=member.active?'Отключить доступ и завершить сеансы сотрудника ':'Вернуть доступ сотруднику ';
    if(confirm(prompt+'«'+member.display_name+'»?'))return activate(id);
  };
})();
