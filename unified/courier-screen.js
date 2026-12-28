// Courier lists and the map are two views of one set of stops.
(() => {
  'use strict';
  const {build,view,phone,routeUrl,totals,mine,warehouse}=CourierShift;
  const labels={today:'Сегодня',all:'Все',map:'Карта',history:'Архив'};
  const stages={assigned:'Новый',accepted:'Принят',agreed:'Согласован',departed:'В пути',arrived:'На месте',
    delivered:'Доставлен',cancelled:'Отменён',partial:'Частично'};
  const paths={
    today:'M4 5h16v16H4zM4 10h16M8 3v4m8-4v4M8 15h3',
    all:'M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1m-1 7h1',
    map:'m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15M15 6v15',
    history:'M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l3 2',
    search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5',
    filters:'M3 7h5m5 0h8M3 17h9m5 0h4M8 5h5v4H8zM12 15h5v4h-5z',
    close:'m6 6 12 12M6 18 18 6',back:'M20 12H4m7-7-7 7 7 7',right:'m9 6 6 6-6 6',
    call:'M7 3H4a1 1 0 0 0-1 1c0 9 8 17 17 17a1 1 0 0 0 1-1v-3l-5-3-2 2c-2-1-5-4-6-6l2-2z',
    doc:'M5 3h9l5 5v13H5zM14 3v5h5M9 12h6m-6 4h4',
    go:'m3 11 18-8-8 18-2-8z',box:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
    clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2',
    tasks:'M8 4H4v17h16V4h-4M8 3h8v4H8zM8 14l3 3 5-6',
    locate:'M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0ZM12 1v5m0 12v5M1 12h5m12 0h5M12 11v2',
    fit:'M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5',
    sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 1v2m11 9h-2M12 23v-2M1 12h2M4 4l1.5 1.5M20 20l-1.5-1.5M4 20l1.5-1.5M20 4l-1.5 1.5',
    moon:'M20 15a9 9 0 0 1-11-11 9 9 0 1 0 11 11Z',
    refresh:'M20 11a8 8 0 1 0-2 7M20 4v7h-7',
    more:'M5 12h.2M12 12h.2M19 12h.2',check:'m4 12 5 5L20 6',
  };
  const icon=k=>'<svg class="cs-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[k]+'"/></svg>';
  const escape=s=>String(s??'').replace(/[&<>"']/g,v=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[v]));
  const qty=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:3});
  const money=n=>qty(n)+' ₽';
  const join=(...fields)=>fields.filter(Boolean).join(' · ');
  // Courier terms: unloading and the delivery / lift price of this trip. Only trip fields, never store finance.
  const rub=v=>{const n=Number(String(v??'').replace(/[\s₽]/g,'').replace(',','.'));return Number.isFinite(n)&&n>0?n:0};
  function terms(r){
    const trip=r.trip024||{};
    const raw=String(trip.unload||'').trim();
    const none=/^(нет|none|без разгрузки|нет разгрузки|-|—)$/i.test(raw);
    const unload=!raw?'Разгрузка не указана':none?'Без разгрузки':/^с разгрузкой/i.test(raw)?raw:'С разгрузкой · '+raw;
    const delivery=rub(trip.amount)||rub(trip.price);
    const lift=rub(trip.lift);
    const prices=[delivery?'Доставка '+money(delivery):'',lift?'Подъём '+money(lift):''].filter(Boolean);
    return {unload,none:none||!raw,delivery,lift,prices,text:prices.join(' · ')};
  }
  const termsLine=r=>{const t=terms(r);return '<span class="cs-terms" data-cs-terms><span class="cs-unload'+(t.none?'':' yes')+'">'+escape(t.unload)+'</span>'+(t.text?'<span class="cs-price">'+escape(t.text)+'</span>':'<span class="cs-price muted">Цена не указана</span>')+'</span>'};
  const tone=r=>r.late?'late':r.stage;
  const free=r=>r.pool?.scope==='free';
  const symbol=r=>mine(r)?r.stop:free(r)?'+':Array.from(r.pool.ownerName||'•')[0];
  const stage=r=>free(r)?'Свободен':!mine(r)?r.pool.ownerName||'У другого курьера':r.courier026?.transfer?'Запрошена передача':
    r.status==='failed'?'Отказ':stages[r.stage]||'Уточнить';
  const date=d=>d?d.split('-').reverse().join('.'):'Без даты';
  function time(r){
    const show=r.closed?r.closedOn||r.day:r.day;
    const when=({today:'Сегодня',tomorrow:'Завтра',none:'Без даты'})[r.when]||date(show);
    if(r.closed){
      const hm=/\b(\d\d:\d\d)\b/.exec(r.closedAtText||'');
      const oz={delivered:'Ozon: доставлен',delivering:'Ozon: в пути',cancelled:'Ozon: отменён'}[String(r.ozonStatus||'').toLowerCase()];
      return [when,hm&&hm[1],r.channel==='Ozon'&&oz].filter(Boolean).join(' · ');
    }
    const range=orderCue.shortWindow(String(r.window||'').trim());
    if(/^00:00\s*[-–—]\s*23:59$/.test(range))return when;
    return join(when,range && range!==when?range:'');
  }
  const warehouseLabels={new:'Ждёт сборки',accepted:'Принят складом',picking:'Собирают',packed:'Собран · Можно забирать',shipped:'Отгружен',issue:'Проблема на складе',returned:'Возврат на склад',cancelled:'Сборка отменена'};
  function warehouseLine(r){
    const state=warehouse(r),text=warehouseLabels[state]||(r.pool&&'Уточняем готовность склада');
    return text&&!r.closed?`<span class="cs-warehouse" data-warehouse="${escape(state)}">${icon('box')}${escape(text)}</span>`:'';
  }
  function claimButton(r,readOnly){
    return !readOnly&&free(r)&&r.pool.canClaim&&Number.isSafeInteger(r.pool.version)?
      '<button class="cs-claim" type="button" data-cs-claim>Взять заказ</button>':'';
  }
  function ownerControl(){
    return `<div class="cs-owners" role="group" aria-label="Чьи заказы" hidden>
      ${Object.entries({mine:'Мои',free:'Свободные',all:'Все'}).map(([k,label])=>
        `<button type="button" data-cs-owner="${k}">${label} <span></span></button>`).join('')}
    </div>`;
  }
  function navigation(tab,pool,counts){
    return `<nav class="cs-nav" aria-label="Рейсы курьера">${Object.entries(labels).map(([k,title])=>{
      const cnt = counts && Number.isFinite(counts[k]) ? `<em class="cs-tab-cnt">${counts[k]}</em>` : '';
      return `<button type="button" data-cs-tab="${k}" ${k===tab?'aria-current="page"':''}>${icon(k)}<span>${pool&&k==='all'?'Все дни':title}</span>${cnt}</button>`;
    }).join('')}</nav>`;
  }
  function filters(f){
    return `<div class="cs-tools">
      <label class="cs-find">${icon('search')}<input type="search" autocomplete="off" maxlength="160" placeholder="Адрес, телефон, ЦБ" aria-label="Искать по номеру, накладной, адресу или телефону" value="${escape(f.q)}"></label>
      <button type="button" data-cs-filters aria-expanded="false">${icon('filters')}Фильтры<span data-count></span></button>
    </div><div class="cs-options" hidden></div>
    <div class="cs-applied" hidden><span role="status"></span><button type="button" data-cs-reset>Сбросить</button></div>`;
  }
  function facets(scope,selection,f){
    const history=scope==='history';
    const days={today:'Сегодня',past:history?'Раньше':'Просрочены',none:'Без даты'};
    if(scope==='all')Object.assign(days,{tomorrow:'Завтра',later:'Позже'});
    const status=history?{delivered:'Доставлены',cancelled:'Отменены',partial:'Частично'}:
      {assigned:'Не приняты',waiting:'Не согласованы',accepted:'Приняты',agreed:'Согласованы',departed:'В пути',arrived:'На месте'};
    const stores=[...new Set(selection.base.map(r=>r.source))].map(s=>[s,s]);
    const sections=[['day','Дата',Object.entries(days)],['stage','Этап',Object.entries(status)],
      ['source','Магазин',stores],['kind','Особенности',[['cash','Наличные'],['return','Возвраты']]]];
    const applied=[],blocks=[];
    for(const [key,name,options] of sections){
      if(f[key]&&!options.some(([k])=>k===f[key]))options.push([f[key],f[key]]);
      const buttons=options.map(([k,label])=>{
        const count=selection.count(key,k),on=f[key]===k;
        if(on)applied.push(label);
        return `<button type="button" data-facet="${key}" data-choice="${escape(k)}" aria-pressed="${on}" ${!on&&!count?'disabled':''}>${escape(label)} <span>${count}</span></button>`;
      });
      if(buttons.length)blocks.push(`<div role="group" aria-label="${name}"><strong>${name}</strong>${buttons.join('')}</div>`);
    }
    return {html:blocks.join(''),applied};
  }
  function summary(list,scope,done){
    const t=totals(list),late=list.filter(r=>r.late).length;
    const ready=list.filter(r=>['packed','shipped'].includes(warehouse(r))).length;
    const history=scope==='history';
    const load=(value,known,unit)=>value?qty(value)+' '+unit:known?'≥ '+qty(known)+' '+unit:'Не указано';
    const metric=(label,value)=>`<div><span>${label}</span><strong>${value}</strong></div>`;
    const warnings=[late?'Просрочено '+late:'',t.heavy?'Груз свыше 1 500 кг':'',
      t.missing.kg&&'Без веса · '+t.missing.kg,t.missing.sqm&&'Без площади · '+t.missing.sqm].filter(Boolean);
    const payments=totals(list.filter(r=>['delivered','partial'].includes(r.stage)));
    return `<section class="cs-summary" aria-label="Сводка смены">
      <div class="cs-metrics">
        ${metric(history?'В истории':'Остановки',list.length)}
        ${metric('Вес груза',load(t.kg,t.knownKg,'кг'))}${metric('Площадь',load(t.sqm,t.knownSqm,'м²'))}
        ${history?metric('Начислено',payments.pay?money(payments.pay):'—'):metric('Готово на складе',ready+' из '+list.length)}
      </div>
      ${warnings.length||(!history&&(t.cash||t.pay||done))?`<div class="cs-alerts">${warnings.map(t=>`<strong>${t}</strong>`).join('')}
        ${!history&&t.cash?' <span>Получить '+money(t.cash)+'</span>':''}
        ${!history&&t.pay?' <span>За рейсы '+money(t.pay)+'</span>':''}
        ${!history&&done?' <span>Сдано сегодня '+done+'</span>':''}</div>`:''}
    </section>`;
  }
  const shortLink=(href,ic,title)=>`<a class="cs-tool" href="${escape(href)}" aria-label="${title}" title="${title}" ${href.startsWith('http')?'target="_blank" rel="noopener noreferrer"':''}>${icon(ic)}</a>`;
  function tools(r,readOnly){
    const pin=r.pt?`<button type="button" class="cs-tool" data-cs-locate title="На карте" aria-label="Показать на карте">${icon('map')}</button>`:'';
    if(!mine(r))return '<div class="cs-actions">'+pin+claimButton(r,readOnly)+'</div>';
    const tel=phone(r.phone);
    const go=r.pt?routeUrl([r]):r.address?'https://yandex.ru/maps/?text='+encodeURIComponent(r.address):'';
    const more=pin+(!readOnly&&go?shortLink(go,'go',r.pt?'Маршрут к адресу':'Найти адрес в Яндекс Картах'):'')+handButton(r,readOnly);
    return `<div class="cs-actions">
      <div class="cs-next"></div>
      ${!readOnly&&tel?shortLink('tel:'+tel,'call','Позвонить'):''}
      ${r.doc||r.native&&r.cb?`<button type="button" class="cs-tool" data-cs-pdf aria-label="Лист 1С">${icon('doc')}Лист 1С</button>`:''}
    </div>${more?`<div class="cs-directions">${more}</div>`:''}`;
  }
  function card(r,readOnly){
    const trip=r.trip024||{},site=[...new Set((r.items||[]).map(i=>i.wh).filter(Boolean))].join(', ');
    const extra=join(r.isReturn&&'Забрать возврат',r.collect?'Получить '+money(r.collect):r.cash?'Наличные сданы':'',
      r.pay&&'Курьеру '+money(r.pay));
    const need=join(mine(r)&&!r.phone&&!r.closed&&'Нет телефона',!r.pt&&!r.closed&&'Без координат');
    const cargo=r.load.text||(r.packs&&String(r.packs).length<95?r.packs:'');
    const title=r.address||'Уточнить адрес у менеджера';
    const label=join(r.late&&'Просрочен',stage(r));
    return `<article class="cs-card" data-stop-id="${escape(r.id)}" data-tone="${tone(r)}" data-owner="${escape(r.pool?.scope||'mine')}">
      ${mine(r)?`<button type="button" class="cs-head" data-id="${escape(r.id)}">`:'<div class="cs-head">'}
        <span class="cs-cap">${r.stop?`<span class="cs-num">${r.stop}</span>`:''}<span class="cs-source">${escape(r.source)}</span><strong>${escape(label)}</strong></span>
        <span class="cs-address">${escape(title)}</span>
        <span class="cs-time">${icon('clock')}${escape(time(r).replace(/00:00\s*[-–—]\s*00:00/,'Время не указано'))}</span>
        <span class="cs-ref"><b>${escape(r.number)}</b>${r.cb&&r.number!==r.cb?' · '+escape(r.cb):''}</span>
        ${r.name||r.person?'<span class="cs-client">'+escape(r.name||r.person)+'</span>':''}
        ${cargo||site?`<span class="cs-load">${mine(r)&&window.orderThumb039?.(r.items,r.packs)||''}<span>${escape(join(cargo,site))}</span></span>`:''}
        ${warehouseLine(r)}
        ${mine(r)?termsLine(r):''}
        ${extra?'<span class="cs-money">'+escape(extra)+'</span>':''}
        ${need?'<span class="cs-warning">'+escape(need)+'</span>':''}
      ${mine(r)?'</button>':'</div>'}
      ${!r.closed?tools(r,readOnly):''}
    </article>`;
  }

  // Direct handoff of an active trip to another courier. No manager approval.
  const canHand=(r,readOnly)=>mine(r)&&!readOnly&&!r.native&&!r.closed&&!!r.courier026&&r.courier026.stage!=='delivered'&&location.pathname!=='/cabinet';
  const handButton=(r,readOnly,cls)=>canHand(r,readOnly)?`<button type="button" class="cs-hand ${cls||''}" data-cs-hand="${escape(r.id)}" aria-label="Передать заказ другому курьеру">Передать</button>`:'';
  let handSheet=null;
  function closeHand(){
    if(!handSheet)return;
    handSheet.remove();handSheet=null;
  }
  async function refreshAfterHand(epoch){
    try{
      const board=await Api.req('GET','/api/company/board');
      if(!state.live||!state.me||epoch!==Api.getSessionEpoch())return;
      state.me.board=board;
      if(typeof renderAll==='function')renderAll();
    }catch{}
  }
  async function openHand(id){
    closeHand();
    const epoch=Api.getSessionEpoch();
    const available=()=>{
      const r=state.me?.board?.rows.find(r=>r.id===id);
      return state.live&&epoch===Api.getSessionEpoch()&&r?.active&&canHand(r,false);
    };
    if(!available())return;
    const wrap=document.createElement('div');
    wrap.className='cs-hand-back';
    wrap.innerHTML=`<div class="cs-hand-sheet" role="dialog" aria-modal="true" aria-labelledby="csHandTitle">
      <div class="cs-hand-top"><strong id="csHandTitle">Передать заказ курьеру</strong><button type="button" class="cs-hand-x" data-hand-close aria-label="Закрыть">${icon('close')}</button></div>
      <p class="cs-hand-sub">Заказ сразу перейдёт другому курьеру, без согласования.</p>
      <div class="cs-hand-list" data-hand-list><span class="cs-hand-muted">Загружаем список курьеров…</span></div>
      <label class="cs-hand-reason">Причина <small>(необязательно)</small><input type="text" maxlength="300" data-hand-reason placeholder="Например, не по пути"></label>
      <div class="cs-hand-msg" data-hand-msg role="status"></div>
      <div class="cs-hand-actions"><button type="button" class="cs-hand-cancel" data-hand-close>Отмена</button><button type="button" class="cs-hand-go" data-hand-go disabled>Передать</button></div>
    </div>`;
    document.body.append(wrap);handSheet=wrap;
    let chosen=null,busy=false;
    const list=wrap.querySelector('[data-hand-list]'),go=wrap.querySelector('[data-hand-go]'),msg=wrap.querySelector('[data-hand-msg]');
    wrap.addEventListener('click',e=>{
      if(e.target===wrap||e.target.closest('[data-hand-close]')){if(!busy)closeHand();return}
      const pick=e.target.closest('[data-hand-peer]');
      if(pick){
        chosen={id:pick.dataset.handPeer,name:pick.dataset.name};
        list.querySelectorAll('[data-hand-peer]').forEach(b=>b.setAttribute('aria-pressed',String(b===pick)));
        go.disabled=false;go.textContent='Передать: '+chosen.name;
      }
    });
    wrap.addEventListener('keydown',e=>{if(e.key==='Escape'&&!busy)closeHand()});
    go.onclick=async()=>{
      if(!chosen||busy)return;
      if(!available()){closeHand();return showToast('Проверьте назначение рейса')}
      busy=true;go.disabled=true;go.textContent='Передаём…';msg.textContent='';
      const reason=wrap.querySelector('[data-hand-reason]').value.trim();
      try{
        const out=await Api.req('POST','/api/company/courier/'+encodeURIComponent(id)+'/handoff',{to_id:chosen.id,reason,request_id:crypto.randomUUID()});
        if(handSheet!==wrap||epoch!==Api.getSessionEpoch())return;
        busy=false;closeHand();
        if(document.getElementById('modal')?.classList.contains('show'))window.closeModal?.();
        await refreshAfterHand(epoch);
        if(epoch!==Api.getSessionEpoch())return;
        showToast(out?.message||('Заказ передан: '+chosen.name));
      }catch(err){
        busy=false;go.disabled=false;go.textContent='Передать: '+chosen.name;
        const code=String(err?.message||err?.detail||'');
        msg.textContent=/trip_closed/.test(code)?'Этот заказ уже завершён, передать его нельзя.':/not_your_trip|resource_not_found/.test(code)?'Этот заказ уже не назначен вам.':/target_not_active/.test(code)?'Этот курьер сейчас недоступен.':'Не удалось передать заказ. Проверьте соединение и попробуйте ещё раз.';
      }
    };
    try{
      const out=await Api.req('GET','/api/company/courier-peers');
      if(handSheet!==wrap)return;
      const peers=out?.couriers||[];
      list.innerHTML=peers.length?peers.map(c=>`<button type="button" class="cs-hand-peer" data-hand-peer="${escape(c.id)}" data-name="${escape(c.name)}" aria-pressed="false"><span class="cs-hand-ava">${escape((c.name||'?').slice(0,1))}</span><span>${escape(c.name)}</span>${icon('check')}</button>`).join(''):'<span class="cs-hand-muted">Других активных курьеров нет.</span>';
      if(peers.length===1)list.querySelector('[data-hand-peer]')?.click();
    }catch{
      if(handSheet===wrap)list.innerHTML='<span class="cs-hand-muted">Не удалось загрузить список курьеров.</span>';
    }
  }
  // Details card (modal) gets the same button.
  const modalBody=document.getElementById('modalBody');
  if(modalBody)new MutationObserver(()=>{
    if(location.pathname==='/cabinet')return;
    const box=modalBody.querySelector('.c26');
    if(!box||box.querySelector('[data-cs-hand]'))return;
    const rows=state.me?.board?.rows||[];
    const r=rows.find(x=>box.dataset.orderId===x.id);
    if(!r||!canHand({...r,closed:!r.active},false))return;
    if(!['courier','courier2'].includes(state.me?.board?.profile))return;
    const b=document.createElement('button');
    b.type='button';b.className='cs-hand cs-hand-detail';b.dataset.csHand=r.id;b.textContent='Передать курьеру';
    b.onclick=()=>openHand(r.id);
    box.append(b);
  }).observe(modalBody,{childList:true,subtree:true});
  document.addEventListener('click',e=>{
    const b=e.target.closest?.('[data-cs-hand]');
    if(!b||b.classList.contains('cs-hand-detail'))return;
    e.preventDefault();e.stopPropagation();
    openHand(b.dataset.csHand);
  },true);

  function create(host){
    let shift,selection,tab='today',scope='today',owner='mine',last='today',activeRoot=null;
    let activeFilters={},historyFilters={},panel=false,pageLimit=30,chosen=null;
    let filtersForTab=()=>scope==='history'?historyFilters:activeFilters;
    let origin=null,atlas=null,expanded=false,mapObserver=null,feedbackTimer=null,routeLegs=new Map();
    const canAutoRoad=()=>!host.readOnly&&!host.offline&&!host.sample;
    const legLabel=m=>m>0?(m>=10000?Math.round(m/1000)+' км':(m/1000).toFixed(1).replace('.',',')+' км'):'';
    const root=host.root, map=host.map;
    const query=sel=>activeRoot.querySelector(sel);
    function select(){
      if(!shift.courierPoolEnabled)owner='mine';
      selection=view(shift,scope,filtersForTab(),owner);
    }
    function bar(){
      const f=filtersForTab();
      const picker=query('.cs-owners');
      picker.hidden=!shift.courierPoolEnabled||scope==='history';
      for(const button of picker.querySelectorAll('[data-cs-owner]')){
        const key=button.dataset.csOwner;
        button.setAttribute('aria-pressed',String(key===owner));
        button.querySelector('span').textContent=selection.counts[key];
      }
      const {html,applied}=facets(scope,selection,f);
      const opts=query('.cs-options');
      opts.hidden=!panel;
      if(panel)opts.innerHTML=html;
      const btn=query('[data-cs-filters]');
      btn.setAttribute('aria-expanded',String(panel));
      const count=btn.querySelector('[data-count]');
      count.hidden=!applied.length;
      count.textContent=applied.length||'';
      const msg=query('.cs-applied');
      msg.hidden=!(applied.length||f.q);
      msg.querySelector('span').textContent=join(selection.list.length+' из '+selection.base.length,...applied);
      if(tab==='map')mapTools();
    }
    function empty(){
      if(selection.base.length)return 'По этим условиям рейсов нет';
      if(scope==='history')return 'Завершённых рейсов пока нет';
      if(owner==='free')return scope==='today'?'На сегодня свободных заказов нет':'Свободных заказов пока нет';
      if(scope==='today'&&shift.active.length)return 'На сегодня рейсов нет';
      return 'Активных рейсов пока нет';
    }
    function bindCards(target){
      for(const node of target.querySelectorAll('.cs-card')){
        const r=selection.list.find(r=>r.id===node.dataset.stopId);
        if(!r)continue;
        const pin=node.querySelector('[data-cs-locate]');
        if(pin)pin.onclick=()=>locate(r.id);
        const claim=node.querySelector('[data-cs-claim]');
        if(claim&&free(r)&&!host.readOnly)claim.onclick=()=>host.claim(r,claim);
        if(!mine(r))continue;
        for(const open of node.querySelectorAll('[data-id]'))open.onclick=()=>host.open(r);
        const pdf=node.querySelector('[data-cs-pdf]');
        if(pdf)pdf.onclick=()=>host.pdf(r,pdf);
        const slot=node.querySelector('.cs-next');
        if(!slot)continue;
        if(!host.readOnly)host.quick?.(slot,r);
        if(!slot.childElementCount){
          const btn=document.createElement('button');
          btn.type='button';btn.className='cs-more';btn.textContent='Открыть рейс';
          btn.onclick=()=>host.open(r);slot.append(btn);
        }
      }
    }
    function update(){
      select();
      bar();
      if(tab==='map')return refreshMap();
      const list=selection.list;
      query('.cs-info').innerHTML=list.length&&(owner==='mine'||scope==='history')?summary(list,scope,scope==='today'?shift.delivered.length:0):'';
      const body=query('.cs-list');
      const upcoming=!selection.base.length&&scope==='today'&&view(shift,'all',{},owner).base.length;
      // Keep references stable between search results, the whole route and its pins.
      if(list.some((r,i)=>r.stop&&r.stop!==i+1)){
        query('.cs-info').insertAdjacentHTML('beforeend','<small class="cs-position-note">Номера остановок указаны по всему маршруту</small>');
      }
      body.innerHTML=list.slice(0,pageLimit).map(r=>card(r,host.readOnly)).join('')||
        `<div class="cs-empty">${empty()}${upcoming?'<button type="button" data-next-day>Все дни</button>':''}</div>`;
      bindCards(body);
      const more=query('[data-cs-more]');
      more.hidden=pageLimit>=list.length;
      more.textContent='Показать ещё '+Math.min(30,Math.max(0,list.length-pageLimit));
    }
    function change(next){
      if(!Object.hasOwn(labels,next))return;
      if(next==='map'){
        if(tab!=='map')last=tab;
        scope='all';
      }else{
        scope=next;
        if(next==='today'&&['tomorrow','later'].includes(activeFilters.day))delete activeFilters.day;
      }
      pageLimit=30;panel=false;chosen=null;expanded=false;
      tab=next;
      host.go(next);
    }
    function locate(id){
      const row=shift?.active.find(r=>r.id===id)||shift?.previews.find(r=>r.id===id);
      if(!row)return host.openMissing?.();
      if(!selection.list.some(r=>r.id===id)||scope==='history'){
        scope='all';activeFilters={};owner=mine(row)?'mine':'all';
      }
      last=tab==='map'?last:tab;
      chosen=id;panel=false;expanded=false;tab='map';scope='all';
      host.go('map');
    }
    function onClick(e){
      const b=e.target.closest('button');
      if(!b)return;
      const d=b.dataset;
      if(d.csTab)return change(d.csTab);
      if(d.csOwner){
        owner=d.csOwner;chosen=null;expanded=false;pageLimit=30;
        update();return;
      }
      if('nextDay' in d)return change('all');
      if('csTasks' in d)return host.tasks?.();
      if('csFilters' in d){
        panel=!panel;
        if(panel&&tab==='map'){closeStop();expand(false)}
        bar();return;
      }
      if(b.id==='mapApply'){panel=false;bar();return}
      if('csMore' in d){pageLimit+=30;update();return}
      if('csReset' in d){
        if(scope==='history')historyFilters={};else activeFilters={};
        panel=false;pageLimit=30;query('input').value='';update();return;
      }
      if(d.facet){
        const f=filtersForTab();
        f[d.facet]=f[d.facet]===d.choice?'':d.choice;
        pageLimit=30;update();
        const active=[...activeRoot.querySelectorAll('[data-facet]')].find(t=>t.dataset.facet===d.facet&&t.dataset.choice===d.choice);
        active?.focus({preventScroll:true});return;
      }
      if(tab==='map')mapClick(b);
    }
    function bind(){
      activeRoot.onclick=onClick;
      query('input').onfocus=()=>{if(tab==='map'){closeStop();expand(false)}};
      query('input').oninput=e=>{
        filtersForTab().q=e.target.value;
        pageLimit=30;update();
      };
    }
    function render(isMap){
      shift=build({...host.data(),origin});
      const previous=modalBody?.querySelector('.c26[data-order-id]')?.dataset.orderId;
      if(previous&&shift.previews.some(row=>row.id===previous)){
        closeModal();modalBody.replaceChildren();
      }
      if(!isMap&&tab==='map'){tab=last;scope=last;chosen=null}
      if(isMap&&tab!=='map'){last=tab;tab='map';scope='all'}
      activeRoot=isMap?map:root;
      if(isMap){
        if(!atlas)root.replaceChildren();
        return showMap();
      }
      unmountMap();
      const wasFocus=root.querySelector('input')===document.activeElement;
      root.innerHTML=`<div class="cs-work">
        <div class="cs-toolbar">${navigation(tab,shift.courierPoolEnabled,{today:shift.today.length,history:shift.history.length})}${ownerControl()}${host.tasks?`<button type="button" class="cs-tasks" data-cs-tasks aria-label="Поручения">${icon('tasks')}Поручения</button>`:''}</div>
        <div class="cs-info"></div><div class="cs-filters">${filters(filtersForTab())}</div>
        <div class="cs-list"></div><button type="button" class="cs-more" data-cs-more hidden></button></div>`;
      bind();update();
      if(wasFocus)query('input').focus({preventScroll:true});
    }
    function unmountMap(){
      if(!atlas)return;
      mapObserver?.disconnect();mapObserver=null;clearTimeout(feedbackTimer);
      atlas.dispose();atlas=null;
      map.classList.remove('cs-map');
      map.onclick=map.onkeydown=null;map.classList.remove('cs-offline-map');map.replaceChildren();
    }
    function destroy(){
      closeHand();
      unmountMap();
      root.onclick=null;root.replaceChildren();activeRoot=null;
    }
    // Unit Calc courier.html. One viewport, floating controls and the sliding route tray.
    function padding(card){
      const w=map.clientWidth,h=map.clientHeight;
      const tools=query('.mtop'),tray=query('#mapTray'),focus=query('#mcard'),filters=query('#mapFilters');
      const top=Math.max(0,Math.min(tools.offsetTop+tools.offsetHeight+56,h*.46));
      const cover=h-tray.offsetTop-tray.offsetHeight+query('.ms-head').offsetHeight;
      if(card){
        if(w>=1100)return {left:focus.offsetLeft+focus.offsetWidth+28,right:28,top:94,bottom:44};
        const y=(filters.offsetTop+filters.offsetHeight+focus.offsetTop)/2+30;
        return {left:32,right:32,top:Math.max(0,2*y-h),bottom:Math.max(0,h-2*y)};
      }
      const edge=new Set(selection.pins.map(r=>r.pt.join(','))).size<selection.pins.length?65:38;
      return {top,bottom:Math.min(cover+26,h-top-24),left:edge,right:edge};
    }
    function mapButton(name,attr,label,cls='mbtn'){
      return `<button type="button" class="${cls}" ${attr} title="${label}" aria-label="${label}">${icon(name)}</button>`;
    }
    function mapTools(){
      const apply=query('#mapApply');
      apply.hidden=!panel;
      apply.textContent=selection.pins.length?'Показать на карте · '+selection.pins.length:'Вернуться к карте';
      const tools=query('#mapFilters');
      if(!panel){
        tools.scrollTop=0;
        map.style.setProperty('--map-tools',tools.offsetHeight+'px');
      }
      query('#tripFind').placeholder=map.clientWidth<540?'Поиск':'ЦБ, адрес, телефон';
      query('#msheet').inert=!!chosen||panel;
      const tray=query('#mapTray'),wasHidden=tray.hidden;
      tray.hidden=panel;
      if(!panel&&wasHidden){peekHeight();atlas.fit()}
    }
    function showMap(){
      if(atlas){
        const input=query('input');
        input.value=filtersForTab().q||'';
        update();
        return;
      }
      map.classList.add('cs-map');
      map.innerHTML=`<div class="hdr"><div class="bar">
          ${mapButton(document.documentElement.dataset.theme==='dark'?'sun':'moon','data-cs-theme','Сменить тему','ibtn')}
          ${mapButton('refresh','data-cs-refresh','Обновить','ibtn')}</div></div>
        <div id="mapFilters">
          <section id="tripFilters" aria-label="Поиск и фильтры заказов">
            <div class="tf-bar"><label>${icon('search')}<input id="tripFind" type="search" autocomplete="off" enterkeyhint="search"
              maxlength="160" placeholder="ЦБ, адрес, телефон" aria-label="Найти заказ" value="${escape(filtersForTab().q)}"></label>
              <button type="button" id="tripToggle" class="ghost" data-cs-filters aria-label="Фильтры" aria-expanded="false" aria-controls="tripOptions">
              ${icon('filters')}<span class="filter-label">Фильтры</span><span id="tripQty" data-count hidden></span></button></div>
            ${ownerControl()}
            <div class="cs-options" id="tripOptions" hidden></div>
            <div class="cs-applied tf-info" hidden><span id="tripFound" role="status"></span>
              <button type="button" class="text" data-cs-reset>Сбросить</button></div>
          </section>
          <button type="button" id="mapApply" hidden>Показать на карте</button>
        </div>
        <div class="mtop"><div class="mleg" aria-label="Цвета меток">
          <span id="mlegNew"><i class="st-n"></i>Новый</span><span id="mlegAgreed"><i class="st-g"></i>Согласован</span>
          <span id="mlegFree" hidden><i class="st-free"></i>Свободен</span><span id="mlegPeer" hidden><i class="st-other"></i>Другой курьер</span>
          <span id="mlegRet" hidden><i class="st-r"></i>Возврат</span><span id="mlegDl" hidden><i class="st-d"></i>Дилер</span></div>
          <div class="mctl">${mapButton('fit','id="atFit" data-mfit','Показать все точки')}
          ${host.readOnly?'':mapButton('locate','id="atLocate" data-mme','Моё местоположение')}</div></div>
        <div class="mcard cs-focus" id="mcard" aria-live="polite"></div>
        <div id="mapTray">
          <section class="msheet cs-sheet" id="msheet" data-state="peek" aria-label="Остановки маршрута">
            <div class="ms-head cs-peek">
              <button type="button" class="ms-row" data-cs-toggle data-mtoggle aria-expanded="false" aria-controls="mlist">
                <span id="msum" class="grow"><span class="ms-t"><b class="cs-stats"></b><span id="atRouteMeta" hidden></span></span>
                  <span class="ms-s"></span></span><span class="ms-chev">${icon('right')}</span></button>
              ${host.readOnly?'':`<a class="btn ms-nav" id="mnav" data-cs-route target="_blank" rel="noopener noreferrer" aria-label="Открыть маршрут в Яндекс Картах" hidden>${icon('go')}<span class="nav-short">Яндекс</span></a>`}
            </div>
            <div class="ms-body" id="mlist" inert><div class="cs-stops"></div>
              <div class="cs-offline" hidden>Резервная карта</div>
              ${host.readOnly||host.sample?'':'<button type="button" class="tint" id="atRoad024" aria-pressed="'+(canAutoRoad()?'true':'false')+'" hidden>'+(canAutoRoad()?'По дорогам: вкл':'Маршрут по дорогам')+'</button>'}
            </div>
          </section>
        </div>
        <div class="cs-map-message" role="status"></div>
        <div class="tabbar">${navigation('map',shift.courierPoolEnabled,{today:shift.today.length,history:shift.history.length}).replace('class="cs-nav"','class="cs-nav tabs"')}</div>`;
      bind();
      expanded=false;
      const handle=query('[data-cs-toggle]'),sheet=query('#msheet');
      let drag=null,swipe=false;
      handle.onpointerdown=e=>{
        if(e.button)return;
        drag=e.clientY;swipe=false;handle.setPointerCapture?.(e.pointerId);
      };
      handle.onpointermove=e=>{
        if(drag===null||Math.abs(e.clientY-drag)<6)return;
        const max=sheet.offsetHeight-query('.ms-head').offsetHeight;
        const dy=Math.max(0,Math.min(max+40,(expanded?0:max)+e.clientY-drag));
        swipe=true;
        sheet.style.transition='none';sheet.style.transform='translateY('+dy+'px)';
      };
      handle.onpointerup=handle.onpointercancel=e=>{
        if(drag===null)return;
        const dy=e.clientY-drag;drag=null;
        sheet.style.transition='';sheet.style.transform='';
        if(e.type==='pointerup'&&Math.abs(dy)>40){swipe=true;expand(dy<0)}
      };
      handle.onclick=e=>{
        e.stopPropagation();
        if(!swipe||!e.detail)expand(!expanded);
        swipe=false;
      };
      map.onkeydown=e=>{
        if(e.key!=='Escape'||document.querySelector('#modal.show,dialog[open]'))return;
        if(panel){panel=false;bar()}
        else if(chosen)closeStop();
        else if(expanded)expand(false);
        else change(last);
        e.preventDefault();e.stopPropagation();
      };
      atlas=window.createCourierAtlas({
        offline:host.readOnly||host.offline,autoRoad:canAutoRoad(),origin,
        close:()=>{panel=false;bar();closeStop();expand(false)},padding,
        onRoute:info=>{
          const next=new Map();
          const pins=selection?.route||[];
          const legs=info?.legs||[];
          pins.forEach((r,i)=>{
            const idx=info?.fromMe?i:i-1;
            const m=idx>=0?Number(legs[idx])||0:0;
            if(m>0)next.set(r.id,m);
          });
          routeLegs=next;
          for(const btn of map.querySelectorAll('.mstop[data-cs-stop]')){
            const id=btn.dataset.csStop,m=routeLegs.get(id)||0,txt=legLabel(m);
            let box=btn.querySelector('.ms-r');
            let tag=box?.querySelector('.ms-leg');
            if(txt){
              if(!box){box=document.createElement('span');box.className='ms-r';btn.append(box);}
              if(!tag){tag=document.createElement('span');tag.className='ms-leg';box.append(tag);}
              tag.textContent=(info?.road?'':'~')+txt;
            }else if(tag){tag.remove();}
          }
        },
        mode:isOffline=>{
          map.classList.toggle('cs-offline-map',isOffline);
          map.querySelector('.cs-offline').hidden=!isOffline;
          const road=map.querySelector('#atRoad024');
          if(road)road.hidden=isOffline||!selection||selection.route.length+(origin?1:0)<2;
        }
      });
      update();
      mapObserver=new ResizeObserver(()=>{
        if(!atlas||tab!=='map')return;
        mapTools();peekHeight();
        atlas.resize(chosen);
      });
      mapObserver.observe(map);
    }
    function peekHeight(){
      const height=query('.ms-head').offsetHeight;
      if(height)map.style.setProperty('--peek',height+'px');
    }
    const dealer=r=>/дилер|dealer/i.test(r.channel||'');
    const marker=r=>free(r)?'st-free':!mine(r)?'st-other':r.isReturn?'st-r':['agreed','departed','arrived'].includes(r.stage)?'st-g':'st-n';
    function stopRow(r){
      const type=r.pt?marker(r)+(dealer(r)?' dl':''):'st-x';
      const load=join(r.load.text,r.collect&&'Получить '+money(r.collect));
      const leg=r.pt?legLabel(routeLegs.get(r.id)||0):'';
      const right=(r.pay?'<b>'+money(r.pay)+'</b>':'')+(leg?'<span class="ms-leg">'+escape(leg)+'</span>':'');
      return `<li><button type="button" class="mstop ${type}" data-cs-stop="${escape(r.id)}">
        <span class="mn">${r.pt?escape(symbol(r)):icon('map')}</span>
        <span class="ms-main"><b>${escape(join(r.source,r.cb||r.number))}</b>
          ${load?'<span class="ms-cargo">'+escape(load)+'</span>':''}
          <span class="ms-ad">${escape(r.address||'Адрес уточняется')}</span>
          <span class="ms-mt">${escape(join(stage(r),time(r)))}</span>${warehouseLine(r)}</span>
        ${right?'<span class="ms-r">'+right+'</span>':''}
      </button></li>`;
    }
    function refreshMap(){
      const {list,pins,route:own}=selection;
      const route=query('[data-cs-route]');
      if(route){
        route.hidden=!own.length;
        if(own.length)route.href=routeUrl(own);
        else route.removeAttribute('href');
        route.setAttribute('aria-label','В Яндекс Карты · моих точек '+own.length);
      }
      const missed=list.filter(r=>!r.pt),n=pins.length;
      const suffix=(n%100>=11&&n%100<=14)?'точек':n%10===1?'точка':n%10>=2&&n%10<=4?'точки':'точек';
      query('.mleg').hidden=!n;
      query('#mlegNew').hidden=shift.courierPoolEnabled&&!pins.some(r=>marker(r)==='st-n');
      query('#mlegAgreed').hidden=shift.courierPoolEnabled&&!pins.some(r=>marker(r)==='st-g');
      query('#mlegFree').hidden=!pins.some(free);
      query('#mlegPeer').hidden=!pins.some(r=>r.pool?.scope==='other');
      query('#mlegDl').hidden=!pins.some(dealer);
      query('#mlegRet').hidden=!pins.some(r=>r.isReturn);
      query('.cs-stats').textContent=n?join(n+' '+suffix,owner==='all'&&'Мои · '+own.length):list.length?'Нет точек на карте':empty();
      query('.ms-s').textContent=missed.length?'Без координат · '+missed.length+' — в списке':
        own.length?join('Дальше',own[0].cb||own[0].number,own[0].address):n?'Выберите заказ на карте':selection.base.length?'Измените поиск или сбросьте фильтры':'';
      query('.cs-stops').innerHTML=(n?'<ol class="mstops">'+pins.map(stopRow).join('')+'</ol>':'')+
        (missed.length?'<div class="ms-g">Нет точки на карте · '+missed.length+'</div><ol class="mstops nc">'+missed.map(stopRow).join('')+'</ol>':'')+
        (!list.length?'<div class="ms-empty">'+empty()+'</div>':'');
      if(!list.some(r=>r.id===chosen&&(r.pt||!mine(r))))chosen=null;
      displaySheet();
      const groups=new Map();
      for(const r of pins){
        const key=r.pt.join(',');
        if(!groups.has(key))groups.set(key,[]);
        groups.get(key).push(r);
      }
      atlas.update(pins.map(r=>{
        const group=groups.get(r.pt.join(','));
        const i=group.indexOf(r),n=group.length;
        const angle=i*2*Math.PI/n,rad=n>1?Math.max(24,7.5*n):0;
        return {id:r.id,stop:symbol(r),preview:!mine(r),previewLabel:mine(r)?'':stage(r),
          addr:r.address||'Уточнить адрес',cb:r.cb||r.number||'',pt:r.pt,
          courier:'me',marker:marker(r)+(dealer(r)?' dl':''),color:document.documentElement.dataset.theme==='dark'?'#6F8BFF':'#3B5BDB',
          offset:[rad*Math.cos(angle),rad*Math.sin(angle)]};
      }));
      atlas.focus(chosen,!!chosen);
    }
    function stopCard(r){
      const trip=r.trip024||{},load=r.load,number=escape(r.id);
      if(!mine(r))return `<article class="mc cs-card ${marker(r)}" data-stop-id="${number}">
        <div class="mc-h"><span class="mc-n">${escape(symbol(r))}</span><div class="grow">
          <div class="mc-k"><span class="mc-st">${escape(stage(r))}</span><span class="num">${escape(time(r))}</span></div>
          <div class="mc-a">${escape(r.address||'Адрес уточняется')}</div>
          <div class="pn">${escape(join(r.source,r.number,r.cb))}</div></div>
          ${mapButton('close','data-cs-close data-mclose','Закрыть карточку','mc-x')}</div>
        ${load.text?'<strong>'+escape(load.text)+'</strong>':''}
        ${warehouseLine(r)}
        ${claimButton(r,host.readOnly)}
      </article>`;
      const note=trip.instruction||r.courier026?.note||trip.driverNote;
      const tel=phone(r.phone),sub=phone(trip.foreman),call=tel||sub;
      const amount=load.units||load.info?.units||'—';
      const progress=['assigned','accepted','agreed','departed','arrived','delivered'].indexOf(r.stage);
      const current=[0,1,1,2,3,4][progress]||0;
      const tt=terms(r);
      const facts=[[amount,'Упаковки'],[load.kg?qty(load.kg)+' кг':'—',load.info?.weight?'Вес 1С':'Вес'],[tt.unload,'Разгрузка'],
        [tt.delivery?money(tt.delivery):'—','Доставка'],[tt.lift?money(tt.lift):'—','Подъём']];
      const who=r.isReturn?'Забрать возврат':stage(r);
      const pt=r.pt[1]+','+r.pt[0];
      return `<article class="mc cs-card ${marker(r)}" data-stop-id="${number}">
        <div class="mc-h"><span class="mc-n">${r.stop}</span><div class="grow">
          <div class="mc-k"><span class="mc-st">${escape(who)}</span><span class="num">${escape(time(r))}</span></div>
          <div class="mc-a">${escape(r.address||'Адрес уточняется')}</div>
          <div class="pn">${escape(join(r.source,r.cb||r.number))}</div></div>
          <button type="button" class="ghost sq" data-mmore data-id="${number}" aria-label="Все действия с заказом">${icon('more')}</button>
          ${mapButton('close','data-cs-close data-mclose','Закрыть карточку','mc-x')}</div>
        ${warehouseLine(r)}
        <div class="facts">${facts.map(([v,k])=>'<div><span>'+k+'</span><b>'+escape(v)+'</b></div>').join('')}</div>
        ${note?'<div class="mc-note">'+escape(note)+'</div>':''}
        ${r.collect?'<div class="mc-pay">Получить наличными<b>'+money(r.collect)+'</b></div>':''}
        ${r.pay?'<div class="mc-pay">Оплата за точку<b>'+money(r.pay)+'</b></div>':''}
        <div class="steptrack" aria-hidden="true" style="--p:${current}"><i></i></div>
        <div class="steps" role="group" aria-label="Этап доставки">${['Получен','В пути','На месте','Вручён'].map((name,i)=>
          `<span class="${i<current?'on':''}" ${i===current-1?'aria-current="step"':''}>${name}</span>`).join('')}</div>
        ${host.readOnly?'':`<div class="mc-a1${call?' mc-a1-3':''}">
          <a class="btn mc-go" href="yandexnavi://build_route_on_map?lat_to=${r.pt[1]}&amp;lon_to=${r.pt[0]}">${icon('go')}Навигатор</a>
          <a class="btn ghost mc-ymaps" target="_blank" rel="noopener noreferrer" href="${escape(routeUrl([r]))}">Яндекс Карты</a>
          ${call?`<a class="btn ghost mc-call" href="tel:${call}">${icon('call')}${tel?'Позвонить':'Прорабу'}</a>`:''}
        </div>${/iPad|iPhone|Macintosh/.test(navigator.userAgent)?'<div class="map-apps mc-apple-row"><a class="btn ghost" target="_blank" rel="noopener noreferrer" href="https://maps.apple.com/?daddr='+pt+'&amp;dirflg=d">Карты Apple</a></div>':''}`}
        ${r.doc?`<button type="button" class="ghost mc-doc" data-cs-pdf>${icon('doc')}Накладная</button>`:''}
        <div class="cs-next"></div>
        ${handButton(r,host.readOnly,'cs-hand-map')}
      </article>`;
    }
    function displaySheet(){
      const selected=selection.list.find(r=>r.id===chosen);
      const focus=query('#mcard'),sheet=query('#msheet');
      sheet.dataset.state=selected?'hide':expanded?'open':'peek';
      sheet.inert=!!selected||panel;
      query('#mlist').inert=!!selected||!expanded;
      const road=query('#atRoad024');
      if(road)road.hidden=map.classList.contains('cs-offline-map')||selection.route.length+(origin?1:0)<2;
      query('[data-cs-toggle]').setAttribute('aria-expanded',String(expanded));
      focus.classList.toggle('show',!!selected);
      focus.inert=!selected;
      peekHeight();
      const html=selected?stopCard(selected):'';
      const version=JSON.stringify([html,selected?.pool?.version,selected?.courier026?.revision,selected?.courier026?.actions]);
      if(focus.__stopVersion===version)return;
      focus.__stopVersion=version;
      focus.innerHTML=html;
      if(selected){bindCards(focus);focus.scrollTop=0}
    }
    function expand(value){
      expanded=value;
      if(expanded){panel=false;bar()}
      displaySheet();
    }
    function closeStop(){
      if(!chosen)return;
      chosen=null;displaySheet();atlas.focus(null,false);
    }
    function chooseStop(id){
      const r=selection.list.find(s=>s.id===id);
      if(!r)return;
      if(!r.pt&&mine(r))return host.open(r);
      panel=false;chosen=r.id;bar();displaySheet();
      atlas.focus(chosen,true);
    }
    function feedback(text){
      const msg=query('.cs-map-message');
      msg.textContent=text;
      clearTimeout(feedbackTimer);
      feedbackTimer=setTimeout(()=>{msg.textContent=''},4400);
    }
    function position(btn){
      if(host.sample)return feedback('В макете местоположение не запрашивается');
      if(!navigator.geolocation)return feedback('Геопозиция недоступна на устройстве');
      const handle=atlas;
      btn.disabled=true;feedback('Определяем местоположение…');
      navigator.geolocation.getCurrentPosition(({coords})=>{
        if(!atlas||atlas!==handle)return;
        btn.disabled=false;
        origin=CourierShift.point([coords.longitude,coords.latitude]);
        if(!origin)return feedback('Не удалось определить местоположение');
        feedback('Маршрут рассчитан от вас');
        btn.classList.add('is-active');
        const road=query('#atRoad024');
        if(road&&canAutoRoad()){
          road.setAttribute('aria-pressed','true');
          road.textContent='По дорогам: вкл';
          atlas.roads(true);
        }
        shift=build({...host.data(),origin});chosen=null;expanded=false;
        atlas.position(origin,coords.accuracy);
        update();atlas.locate();
      },()=>{
        if(atlas===handle){btn.disabled=false;feedback('Нет доступа к геопозиции. Маршрут доступен от первой точки.')}
      },{enableHighAccuracy:true,timeout:10000,maximumAge:30000});
    }
    function mapClick(b){
      const d=b.dataset;
      if('csClose' in d)return closeStop();
      if('csTheme' in d){
        host.theme();
        b.innerHTML=icon(document.documentElement.dataset.theme==='dark'?'sun':'moon');
        atlas.theme();return;
      }
      if('csRefresh' in d)return host.refresh?.();
      if('route' in d){
        const apps=query('#csApps');
        apps.hidden=!apps.hidden;
        b.setAttribute('aria-expanded',String(!apps.hidden));
        if(!apps.hidden)apps.scrollIntoView({block:'nearest'});
        return;
      }
      if(d.pin||d.csStop)return chooseStop(d.pin||d.csStop);
      if(b.id==='atFit'){closeStop();expand(false);atlas.fit();return}
      if(b.id==='atLocate'&&!host.readOnly)return position(b);
      if(b.id==='atRoad024'&&!host.readOnly&&!host.offline&&!host.sample){
        const on=b.getAttribute('aria-pressed')!=='true';
        b.setAttribute('aria-pressed',String(on));
        b.textContent=on?'По дорогам: вкл':'Маршрут по дорогам';
        atlas.roads(on);
      }
    }
    return {render,locate,unmountMap,destroy};
  }
  window.createCourierScreen=create;
})();
