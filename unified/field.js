// Field staff keep the native actions, API checks and order IDs. Only the dedicated
// warehouse and courier views get the queue and the single-card phone layout.
(() => {
  'use strict';
  const views=AlmalyViews;
  const mobile=matchMedia('(max-width:959px)');
  const fmt=n=>Number(n).toLocaleString('ru-RU',{maximumFractionDigits:3});
  const day=d=>!d?'Без даты':d===todayIso()?'Сегодня':d===tomorrowIso()?'Завтра':d.split('-').reverse().join('.');
  const done=new Set(['shipped','delivered','failed','partial','cancelled','returned']);
  const rank=s=>done.has(s)?2:['in_transit','issue','picking','accepted'].includes(s)?0:1;
  const byDate=(a,b)=>rank(a.state)-rank(b.state)||
    (a.ship_on||a.scheduled_on||'9999').localeCompare(b.ship_on||b.scheduled_on||'9999')||
    (a.delivery_window||'~').localeCompare(b.delivery_window||'~','ru',{numeric:true});
  const text=(node,value)=>{if(node)node.textContent=value};
  const action=(title,style,fn)=>{
    const el=document.createElement('button');
    el.type='button';el.className='btn ghost sm '+style;
    el.textContent=title;el.onclick=fn;
    return el;
  };

  const known=value=>value!=null&&String(value).trim()!==''&&Number.isFinite(Number(value));
  const size=(value,unit)=>known(value)?fmt(value)+' '+unit:'';
  const packingText=doc=>/^[-–—\s]*$/.test(doc?.packs_text||'')?'':doc.packs_text;
  const join=(...parts)=>parts.filter(Boolean).join(' · ');
  const site=row=>views.hooks.getWarehouses().find(w=>w.id===row.warehouse_id)?.name;
  const itemsOf=(row,wh)=>(wh?views.jobDetailCache[row.id]?.job:views.shipDetailCache[row.id]?.shipment)?.items||row.items||[];
  const warehouseSteps={
    new:['accepted','Принять'],accepted:['packed','Собран'],
    picking:['packed','Собран'],packed:['shipped','Отгружен'],issue:['review','Разобрать проблему']
  };
  const depart=['depart','Выехал на доставку'];
  const courierSteps={planned:depart,assigned:depart,ready:depart,in_transit:['delivered','Подтвердить вручение']};

  // Look up only the exact version attached to this job. Other versions of
  // the same invoice may contain different quantities or instructions.
  async function jobPdf(button,row){
    const epoch=Api.getSessionEpoch();
    const cache=views.jobDetailCache[row.id];
    button.disabled=true;
    try{
      const files=cache?.job?.document_version_id===row.document_version_id&&cache.docFiles?.length
        ?cache.docFiles:await Api.listFiles('documents',row.document_version_id);
      if(!button.isConnected||epoch!==Api.getSessionEpoch())return;
      const pdf=files.find(f=>f.mime==='application/pdf');
      if(!pdf)return showToast('PDF ещё не прикреплён к этому заданию');
      await AlmalyOps.openFile(pdf.id,true);
    }catch(error){
      if(epoch===Api.getSessionEpoch())showToast(Api.friendlyError(error));
    }finally{button.disabled=false}
  }

  function improveList(card,row,doc,wh,order){
    const marketplace=wh&&state.me?.board?.marketplaceJobs?.[row.id];
    const number=marketplace?.cb||(wh?doc:row)?.number_1c;
    const channel=row.channel||order?.channel;
    const orderNo=marketplace?.number||row.order_number||order?.number;
    const location=site(row);
    const label=marketplace?.channel||(channel?channelLabel(channel):wh?'Сборка':views.METHOD_LABELS[row.method]||'Доставка');
    const stamp=day(wh?row.ship_on:row.scheduled_on);
    const items=itemsOf(row,wh);
    const details=items.map(i=>join(i.name,i.sku!==i.name&&i.sku,size(i.planned,i.unit||''))).join('; ');
    const packing=packingText(wh?doc:row);
    const weight=size((wh?doc:row)?.weight_kg,'кг');
    const area=size(row.m2,'м²');
    const measures=join(area,weight);
    const parsed=wh&&Array.isArray(doc?.parsed_lines)?doc.parsed_lines:[];
    const content=details||packing||parsed.map(i=>join(i?.sku,i?.name,i?.format,size(i?.packs,'уп.'))).filter(Boolean).join('; ');
    const massLine=packing&&content===packing?join(!/м²/i.test(packing)&&area,!/кг/i.test(packing)&&weight):measures;
    const ref=orderNo?'№ '+orderNo:number||card.querySelector('.pill.cb').textContent;
    const extra=orderNo?number:wh?location:row.delivery_window;
    const assignee=row.assignee_id?views.staffName(row.assignee_id)||'Назначен сотрудник':'';
    const address=wh?row.instructions:row.address||'Адрес не указан';
    const person=wh?'':join(row.recipient||'Получатель не указан',row.phone);
    const payout=wh?'':card.querySelector('.ocard-top .num').textContent;
    const status=card.querySelector('.ocard-top .pill:not(.cb)');
    const pending=!wh&&views.hooks.getRawTransfers().some(t=>t.shipment_id===row.id&&t.state==='pending');
    const cue=orderCue.step(pending?'transfer':row.state,status.textContent,wh?row.ship_on:row.scheduled_on,row.delivery_window);
    card.dataset.cue=cue.tone;
    status.classList.add('cue-text');
    status.textContent=cue.label;
    const expanded=card.classList.contains('sel')&&(!mobile.matches||!!card.closest('.field-open'));
    card.innerHTML=`
      <div class="ocard-top"><span class="field-channel">${esc(label)}</span></div>
      <button type="button" class="field-open-card" aria-expanded="${expanded}">
        <strong>${esc(ref)}</strong><span>${esc(extra)}</span>
      </button>
      <div class="ocard-main">
        ${wh?'':`<b>${esc(person)}</b>`}
        ${address?`<span>${esc(address)}</span>`:''}
        ${!wh&&row.comment?`<span>${esc(row.comment)}</span>`:''}
      </div>
      ${content?`<div class="field-cargo">${window.orderThumb039?.(items.length?items:parsed,content)||''}<span>${esc(content)}</span></div>`:''}
      <div class="field-measures">${esc(massLine)}</div>
      <div class="ocard-foot"><div><b>${esc(join(stamp,orderNo&&!wh&&row.delivery_window))}</b>
        <span>${esc(wh?join(orderNo&&location,assignee!==location&&assignee):join(location,payout))}</span></div></div>`;
    card.querySelector('.ocard-top').append(status);
    const foot=card.querySelector('.ocard-foot');
    if(wh&&row.document_version_id){
      foot.append(action('Лист 1С','field-quick',event=>{
        event.stopPropagation();
        jobPdf(event.currentTarget,row);
      }));
    }else if(!wh&&row.phone&&/\d/.test(row.phone)){
      const call=document.createElement('a');
      call.className='btn ghost sm field-quick';
      call.href='tel:'+row.phone.replace(/[^\d+]/g,'');
      call.textContent='Позвонить';
      call.onclick=event=>event.stopPropagation();
      foot.append(call);
    }else if(!wh||row.state!=='issue'){
      foot.append(action('Открыть','field-quick',null));
    }
  }

  // Summarise the filtered open trips only. A partial set of weights or
  // areas is not a total and must never be treated as one.
  function shift(pane,rows){
    const active=rows.filter(s=>!done.has(s.state));
    if(!active.length)return;
    const total=(key,unit)=>{
      const filled=active.filter(s=>known(s[key]));
      if(filled.length<active.length)return filled.length?'Есть у '+filled.length+' из '+active.length:'Нет данных';
      return size(filled.reduce((n,s)=>n+Number(s[key]),0),unit);
    };
    const locations=new Set(active.map(site).filter(Boolean));
    const unknown=active.filter(row=>!site(row)).length;
    if(unknown)locations.add(unknown===active.length?'Нет данных':'Без названия · '+unknown);
    const strip=document.createElement('div');
    strip.className='field-shift';
    strip.innerHTML=[['Открытые рейсы',active.length],['Вес',total('weight_kg','кг')],
      ['Площадь',total('m2','м²')],['Склады',[...locations].join(', ')]]
      .map(([label,value])=>`<div><small>${label}</small><b>${esc(value)}</b></div>`).join('');
    pane.querySelector('.bar').after(strip);
  }

  // Fetch only the selected shipment's packing sheets through the staff-scoped API.
  // Never reuse a previous order's PDF or select an unrelated packing number.
  window.courierPackingFiles=async (shipment,button)=>{
    const epoch=Api.getSessionEpoch();
    const current=()=>button.isConnected&&epoch===Api.getSessionEpoch();
    if(!current()||!shipment.order_id)return [];
    const versions=await readPages(page=>Api.listDocuments({...page,order_id:shipment.order_id,kind:'packing'}));
    const latest=new Map();
    for(const v of versions){
      if(v.order_id!==shipment.order_id||v.kind!=='packing')continue;
      if(shipment.number_1c&&v.number_1c!==shipment.number_1c)continue;
      const key=v.document_key||v.id;
      if((latest.get(key)?.version||0)<v.version)latest.set(key,v);
    }
    const result=[];
    for(const v of latest.values()){
      if(!current())return [];
      const rows=await Api.listFiles('documents',v.id);
      for(const row of rows.filter(r=>r.mime==='application/pdf')){
        result.push({id:row.id,label:'PDF · '+(v.number_1c||'Накладная')+' · v'+v.version});
      }
    }
    return current()?result:[];
  };

  function courierFiles(panel,shipment){
    const files=document.createElement('div');
    files.className='field-files';
    panel.querySelector('.cour-link-row').after(files);
    const load=async()=>{
      const epoch=Api.getSessionEpoch();
      files.textContent='Ищем накладную…';
      try{
        const list=document.createDocumentFragment();
        for(const file of await window.courierPackingFiles(shipment,files)){
          list.append(action(file.label,'field-pdf',()=>AlmalyOps.openFile(file.id,true)));
          list.append(action('Скачать','field-save',()=>AlmalyOps.openFile(file.id,false)));
        }
        if(!files.isConnected||epoch!==Api.getSessionEpoch())return;
        if(!list.childNodes.length)list.append('PDF для этого рейса не найден');
        files.replaceChildren(list);
      }catch(e){
        if(epoch===Api.getSessionEpoch())files.replaceChildren(action('Загрузить накладную повторно','',load));
      }
    };
    // A detail response changes on refresh. Avoid loading for every keystroke.
    files.append(action('Накладная PDF','field-load',load));
  }

  function detail(panel,row,wh,doc){
    const main=panel.querySelector('.detail-head');
    const facts=panel.querySelector('.facts');
    const controls=panel.querySelector('.wh-act-grid');
    const metrics=facts.querySelectorAll('b');
    if(wh){
      const site=views.hooks.getWarehouses().find(w=>w.id===row.warehouse_id);
      text(main.querySelector('small'),[site?.name,day(row.ship_on)].filter(Boolean).join(' · '));
      const items=itemsOf(row,true);
      if(!items.length||items.some(x=>x.unit&&!/^уп[.]?$/i.test(x.unit)))text(metrics[0],'—');
      text(metrics[1],doc?.weight_kg==null?'—':fmt(doc.weight_kg)+' кг');
      if(packingText(doc)){
        const packing=document.createElement('p');
        packing.className='field-packing';
        packing.textContent=doc.packs_text;
        panel.querySelector('.detail-box').after(packing);
      }
      const pdf=panel.querySelector('.line-box button[onclick*="openFile"]')?.closest('.line-box');
      if(pdf&&pdf.parentElement?.parentElement===panel){
        text(pdf.querySelector('span'),'Версия '+doc.version);
        pdf.parentElement.classList.add('field-wh-pdf');
        controls.before(pdf.parentElement);
      }
      const history=panel.lastElementChild;
      if(history?.querySelector(':scope > span')?.textContent==='История статусов'){
        const more=document.createElement('details');
        more.innerHTML='<summary>История статусов</summary>';
        history.querySelector('span').remove();
        panel.append(more);more.append(history);
      }
      if(row.state==='issue')panel.querySelector('.optrack')?.remove();
    }else{
      text(main.querySelector('small'),[day(row.scheduled_on),row.delivery_window].filter(Boolean).join(' · '));
      text(metrics[1],row.weight_kg==null?'—':fmt(row.weight_kg)+' кг');
      const links=panel.querySelector('.cour-link-row');
      const info=panel.querySelector('.detail-box');
      const fields=info.querySelectorAll('.detail-kv');
      const addr=document.createElement('strong');
      addr.className='field-address';addr.textContent=row.address||'Адрес не указан';
      main.after(addr,links,info);
      fields[2]?.remove();fields[3]?.remove();
      for(const field of [...fields].slice(4)){
        const value=field.querySelector('b');
        const n=parseFloat(value.textContent);
        if(Number.isFinite(n))text(value,fmt(n)+' '+value.textContent.split(' ').at(-1));
      }
      if(row.lat!=null&&row.lng!=null){
        links.append(action('На карте','field-map',()=>{switchTab('map');flyToOrder(row.id)}));
      }
      courierFiles(panel,row);
    }
    const note=document.createElement('p');
    note.className='field-tip';
    note.textContent={
      new:'Сверьте накладную и дату перед приёмом.',
      accepted:'Начните сборку, когда возьмётесь за заказ.',
      picking:'Сверьте артикулы и количество по каждой позиции.',
      packed:'Подтвердите отгрузку после передачи товара.',
      issue:'Устраните проблему и верните задание в работу.',
      planned:'Выезд доступен после подтверждения отгрузки складом.',
      in_transit:'При вручении части груза выберите «Частично».'
    }[row.state]||'';
    if(note.textContent)controls?.before(note);
    if(wh&&controls.querySelector('[data-wh-act="shipped"]'))text(controls.querySelector('[data-wh-act="shipped"]'),'Подтвердить отгрузку');
  }

  function attach(wh){
    const name=wh?'warehouse':'courier';
    const pane=document.getElementById('pane-'+name);
    const enabled=()=>state.live&&(wh?getCaps().isPureWarehouse:getCaps().isPureCourier);
    const render=wh?'renderWarehouse':'renderCourier';
    const select=wh?'selectJob':'selectShipment';
    const selected=wh?'selectedJobId':'selectedShipId';
    const query=wh?'whQuery':'courQuery';
    const tab=wh?'whTab':'courTab';
    const hook=wh?'getRawJobs':'getRawShipments';
    const data=views.hooks[hook];
    const native=views[render].bind(views);
    let opened,returnTab,offset=0;
    const assigned=row=>{
      const me=views.hooks.getMe();
      if(!me?.id)return false;
      if(!wh)return row.courier_id===me.id;
      const sites=me.warehouses||[];
      return sites.includes(row.warehouse_id)||sites.includes(views.hooks.getWarehouses().find(w=>w.id===row.warehouse_id)?.code);
    };
    views.hooks[hook]=()=>enabled()?data().filter(assigned).sort(byDate):data();
    // The list and the detail share one write per record, including during a
    // redraw. Keep the next step from receiving the second tap of a double tap.
    const pending=new Set();
    function lock(id,busy){
      for(const card of pane.querySelectorAll('.ocard')){
        if(card.dataset.entityId!==id)continue;
        const next=card.querySelector('.field-next');
        if(next)next.disabled=busy||next.hasAttribute('data-awaiting-courier');
        const controls=[...card.querySelectorAll('[data-wh-act]')];
        if(card.classList.contains('sel'))controls.push(...pane.querySelectorAll('.wh-act-grid button'));
        for(const b of controls){
          if(busy&&!b.disabled){b.disabled=true;b.dataset.fieldLock=''}
          if(!busy&&b.hasAttribute('data-field-lock')){b.disabled=b.hasAttribute('data-awaiting-courier');delete b.dataset.fieldLock}
        }
      }
    }
    function addPrimary(card,row){
      const step=(wh?warehouseSteps:courierSteps)[row.state];
      if(!step)return;
      const [key,title]=step;
      const {id,state:from,document_version_id:version}=row;
      const epoch=Api.getSessionEpoch();
      const button=action(title,'field-next',async event=>{
        event?.stopPropagation();
        if(pending.has(id)||!button.isConnected||!pane.classList.contains('active'))return;
        const current=data().find(r=>r.id===id);
        if(!enabled()||epoch!==Api.getSessionEpoch()||current?.state!==from||!assigned(current)||
            current.document_version_id!==version)return showToast('Данные обновились. Проверьте карточку.');
        if(key==='review')return views[select](id);
        pending.add(id);
        lock(id,true);
        const start=performance.now();
        try{
          if(wh)await views.transitionJob(id,key);
          else if(key==='depart')await views.departShipment(id);
          else await views.submitReceiptFull(id);
        }finally{
          setTimeout(()=>{
            pending.delete(id);
            lock(id,false);
          },Math.max(0,450-(performance.now()-start)));
        }
      });
      button.dataset.fieldStep=key;
      button.classList.replace('ghost',['packed','shipped','delivered'].includes(key)?'ok':'pri');
      const actions=document.createElement('div');
      actions.className='field-actions';
      const quick=card.querySelector('.field-quick');
      if(quick)actions.append(quick);
      actions.append(button);
      card.append(actions);
    }
    function back(){
      opened=null;pane.classList.remove('field-open');
      if(returnTab){
        views[tab]=returnTab;returnTab=null;
        views[render]();
      }
      const card=pane.querySelector('.ocard.sel .field-open-card');
      card?.setAttribute('aria-expanded','false');
      window.scrollTo(0,offset);
      card?.focus({preventScroll:true});
      card?.scrollIntoView({block:'nearest'});
    }
    function reset(){
      views[tab]='all';views[query]='';
      if(wh)views.whWarehouseFilter='all';
    }
    const choose=views[select].bind(views);
    views[select]=id=>{
      if(!enabled())return choose(id);
      // A link from the map/notifications must still work when a filter hid the stop.
      if(![...pane.querySelectorAll('.ocard')].some(c=>c.dataset.entityId===id))reset();
      if(mobile.matches)offset=window.scrollY;
      returnTab=null;
      opened=id;
      views[selected]=id;
      views[render]();
      if(mobile.matches){
        window.scrollTo(0,0);
        pane.querySelector('.field-back')?.focus({preventScroll:true});
      }else if(!pane.querySelector('.ocard.sel')?.matches(':hover'))pane.querySelector('.ocard.sel')?.scrollIntoView({block:'nearest'});
    };

    views[render]=()=>{
      if(!enabled())return native();
      const prev=pane.querySelector('input[type=search]');
      const focused=prev&&document.activeElement===prev;
      const cursor=focused&&[prev.selectionStart,prev.selectionEnd];
      const scroll=pane.querySelector('.chips')?.scrollLeft||0;
      const before=pane.classList.contains('field-open');
      const rows=new Map(data().map(r=>[r.id,r]));
      // Keep a selected job open through accepted → picking → packed, even if
      // it was opened from "Новые". Return to that queue on Back or shipment.
      if(wh&&opened&&mobile.matches&&views[tab]!=='all'){
        const status=rows.get(opened)?.state;
        if(views._busy.has('wh-'+opened+'-'+status)){
          if(status==='shipped'){
            views[tab]=returnTab||views[tab];returnTab=null;
          }else if(views.WH_STATES[status]){
            returnTab=returnTab||views[tab];
            views[tab]=views.WH_STATES[status].group;
          }
        }
      }
      if(!mobile.matches)returnTab=null;
      native();
      pane.classList.add('field-pane');
      const selectedRow=pane.querySelector('.ocard.sel');
      const picked=selectedRow?.dataset.entityId;
      if(opened!==picked)opened=null;
      pane.classList.toggle('field-open',Boolean(opened));
      const docs=new Map(state.rawDocs.map(d=>[d.id,d]));
      const chips=pane.querySelector('.chips');
      chips.scrollLeft=scroll;
      const current=chips.querySelector('[aria-pressed=true]');
      if(current){
        const delta=current.getBoundingClientRect().left-chips.getBoundingClientRect().left;
        if(delta<0||delta+current.offsetWidth>chips.clientWidth)chips.scrollLeft+=delta-8;
      }
      const box=pane.querySelector('input[type=search]');
      box.placeholder=wh?'Накладная, артикул или дата':'Адрес, телефон, ЦБ или имя';
      box.ariaLabel=box.placeholder;
      if(focused){box.focus({preventScroll:true});box.setSelectionRange(...cursor)}
      if(!wh){
        const map=pane.querySelector('.opstats button:last-child em');
        text(map,'адресов на карте');
      }
      const cards=pane.querySelectorAll('.ocard');
      const orders=new Map(views.hooks.getRawOrders().map(o=>[o.id,o]));
      const visible=[];
      for(const card of cards){
        const row=rows.get(card.dataset.entityId);
        improveList(card,row,docs.get(row.document_version_id),wh,orders.get(row.order_id));
        addPrimary(card,row);
        if(wh)views.addJobExceptions(card,row);
        visible.push(row);
      }
      if(!wh)shift(pane,visible);
      const filters=views[query]||views[tab]!=='all'||(wh&&views.whWarehouseFilter!=='all');
      if(filters&&!cards.length){
        const empty=pane.querySelector('.empty-state');
        empty.replaceChildren('Совпадений нет',action('Сбросить фильтры','field-clear',()=>{reset();views[render]()}));
      }
      const panel=pane.querySelector('.detail-card');
      if(panel&&picked){
        const row=rows.get(picked);
        const ret=action(wh?'← К заданиям':'← К рейсам','field-back',back);
        panel.before(ret);
        detail(panel,row,wh,docs.get(row.document_version_id));
      }
      for(const id of pending)lock(id,true);
      if(before&&!opened&&state.tab===name&&mobile.matches)back();
    };
  }
  attach(true);attach(false);


  // Only deliberate taps submit a final status. Calling the API still runs all
  // server-side checks (warehouse scope, shipment assignment and dispatch gate).
  const finalActions={
    shipped:['Отгрузить со склада?','Товар передан курьеру, перевозчику или получателю?','Подтвердить отгрузку'],
    delivered:['Заказ вручён полностью?','Если передана только часть, отмените и выберите «Частично».','Да, вручён'],
    failed:['Получатель отказался?','Рейс закроется без вручения товара.','Зафиксировать отказ']
  };
  document.addEventListener('click',event=>{
    const button=event.target.closest('.field-pane.active :is([data-wh-act],[data-cour-act],[data-field-step])');
    if(!button)return;
    const key=button.dataset.whAct||button.dataset.courAct||button.dataset.fieldStep;
    const prompt=finalActions[key];
    if(!prompt)return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if(document.querySelector('.field-confirm'))return;
    const panel=button.closest('.detail-card,.ocard');
    const jobId=key==='shipped'&&(panel.dataset.entityId||views.selectedJobId);
    const job=()=>jobId&&state.me?.board?.marketplaceJobs?.[jobId];
    const owner=job()?.ownerName;
    if(job()?.managed&&!owner)return showToast('Дождитесь назначения курьера.');
    const dlg=document.createElement('dialog');
    dlg.className='field-confirm';dlg.setAttribute('aria-labelledby','fieldQuestion');
    const reference=panel.querySelector('h2,.field-open-card strong').textContent;
    const address=panel.querySelector('.field-address,#pane-courier .ocard-main span')?.textContent;
    dlg.innerHTML=`<form method="dialog"><h2 id="fieldQuestion">${prompt[0]}</h2>
      <b>${esc([reference,address,owner&&'Курьер · '+owner].filter(Boolean).join(' · '))}</b><p>${prompt[1]}</p>
      <button value="ok" class="btn ${key==='failed'?'danger':'pri'}">${prompt[2]}</button>
      <button value="cancel" class="btn ghost" autofocus>Отмена</button></form>`;
    dlg.onclose=()=>{
      dlg.remove();
      if(dlg.returnValue!=='ok')return;
      if(button.disabled||!button.isConnected||!button.closest('.pane.active'))return showToast('Данные обновились. Проверьте карточку.');
      if(owner!==job()?.ownerName||job()?.managed&&!owner)return showToast('Курьер изменился. Проверьте назначение.');
      button.onclick();
    };
    document.body.append(dlg);dlg.showModal();
  },true);

  const save=views.savePartialReceipt.bind(views);
  views.savePartialReceipt=async id=>{
    if(!getCaps().isPureCourier)return save(id);
    const rows=document.getElementById('partRcptRows');
    if(!rows||rows.ariaBusy==='true')return;
    const inputs=[...rows.querySelectorAll('input[data-item-id]')];
    const invalid=inputs.find(i=>!i.value||!i.checkValidity()||Math.abs(i.valueAsNumber*1000-Math.round(i.valueAsNumber*1000))>1e-6);
    if(invalid){invalid.focus();return showToast('Введите количество от 0 до плана, не более трёх знаков после запятой')}
    if(inputs.every(i=>i.valueAsNumber===0))return showToast('При полном отказе используйте «Отказ» в карточке рейса');
    if(inputs.every(i=>i.valueAsNumber===Number(i.max)))return showToast('Если вручено всё, подтвердите вручение в карточке рейса');
    rows.ariaBusy='true';
    try{await save(id)}finally{rows.ariaBusy='false'}
  };
})();
