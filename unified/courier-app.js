// CRM adapter. The local design sample uses the same workspace without this adapter.
(() => {
  'use strict';
  const by=id=>document.getElementById(id);
  const readOnly=location.pathname==='/cabinet';
  let screen=null,owner=null;
  const pending=new Set();
  async function claim(r,button){
    const epoch=Api.getSessionEpoch(),user=state.me?.id;
    const current=()=>epoch===Api.getSessionEpoch()&&state.live&&user===state.me?.id;
    const token=epoch+':'+r.id;
    const pool=state.me?.board?.rows.find(x=>x.id===r.id)?.pool;
    if(readOnly||!current()||!state.me.board.courierPoolEnabled||pending.has(token))return;
    if(pool?.scope!=='free'||!pool.canClaim||pool.version!==r.pool.version)
      return showToast('Заказ изменился. Обновите список.');
    pending.add(token);
    button.disabled=true;
    button.textContent='Назначаем…';
    try{
      let error;
      try{
        await Api.req('POST','/api/company/courier/'+encodeURIComponent(r.id)+'/claim',
          {version:pool.version,request_id:crypto.randomUUID()});
      }catch(err){error=err}
      if(!current())return;
      // Re-read after both success and conflict. The other courier may have claimed it first.
      const board=await Api.req('GET','/api/company/board');
      if(!current())return;
      state.me.board=board;
      renderAll();
      const after=board.rows.find(x=>x.id===r.id)?.pool;
      if(after?.scope==='mine')showToast('Заказ добавлен в «Мои»');
      else if(after?.scope==='other')showToast('Заказ уже взял другой курьер');
      else showToast(error&&!error.status?'Нет подтверждения. Проверьте соединение.':'Заказ изменился. Список обновлён.');
    }catch{
      if(current())showToast('Не удалось проверить назначение. Обновите рейсы.');
    }finally{
      pending.delete(token);
      if(button.isConnected){button.disabled=false;button.textContent='Взять заказ'}
    }
  }
  function reset(){
    screen?.destroy();
    screen=owner=null;
    document.body.classList.remove('cs-mode');
  }
  function native(id){
    if(!state.rawShipments?.some(s=>s.id===id&&s.courier_id===state.me?.id))return showToast('Проверьте назначение рейса');
    AlmalyViews.courTab='all';
    AlmalyViews.courQuery='';
    AlmalyViews.selectedShipId=id;
    window.companyNavigate('courier');
    AlmalyViews.selectShipment(id);
  }
  function quick(slot,r){
    if(!r.native)return window.courierPrimary026(slot,r);
    const from=r.status,depart=['planned','assigned','ready'].includes(from);
    if(readOnly||!depart&&from!=='in_transit')return;
    const epoch=Api.getSessionEpoch(),id=r.nativeId;
    const btn=document.createElement('button');
    btn.type='button';
    btn.className='btn pri';
    btn.textContent=depart?'Выехал':'Вручён';
    btn.dataset.csAction=depart?'depart':'deliver';
    btn.onclick=async()=>{
      const trip=state.rawShipments?.find(s=>s.id===id);
      if(!btn.isConnected||btn.disabled||!state.live||epoch!==Api.getSessionEpoch()||
         !trip||trip.state!==from||trip.courier_id!==state.me?.id)return showToast('Обновите рейс');
      btn.disabled=true;
      try{
        if(depart)await AlmalyViews.departShipment(id);
        else await AlmalyViews.submitReceiptFull(id);
      }finally{btn.disabled=false}
    };
    slot.append(btn);
  }
  function prepare(courier,tab){
    if(!courier||owner!==state.me?.id)reset();
    if(!courier)return;
    owner=state.me.id;
    document.body.classList.add('cs-mode');
    if(tab!=='map')screen?.unmountMap();
    if(screen)return;
    screen=createCourierScreen({
      root:by('pane-routes'),map:by('pane-map'),readOnly,
      claim,
      data:()=>({rows:state.me?.board?.rows||[],courierPoolEnabled:!!state.me.board?.courierPoolEnabled,shipments:state.rawShipments,orders:state.orders,
        userId:state.me.id,cargo:window.courierTools020.cargo}),
      go:page=>window.companyNavigate(page==='map'?'map':'routes'),
      tasks:()=>window.companyNavigate('tasks'),
      theme:()=>by('topThemeBtn').click(),refresh:()=>document.querySelector('.co-refresh')?.click(),
      open:r=>r.native?native(r.nativeId):window.openFeedOrder020(r.id),
      openMissing:()=>showToast('Этого рейса уже нет в активном маршруте'),
      quick,
      pdf:async(r,button)=>{
        if(r.native){
          const shipment=state.rawShipments?.find(s=>s.id===r.nativeId&&s.courier_id===owner);
          if(!shipment)return showToast('Проверьте назначение рейса');
          const epoch=Api.getSessionEpoch();
          button.disabled=true;
          try{
            const docs=await window.courierPackingFiles(shipment,button);
            if(!button.isConnected||epoch!==Api.getSessionEpoch())return;
            if(!docs.length)return showToast('Лист 1С к рейсу не прикреплён');
            if(docs.length===1)return await AlmalyOps.openFile(docs[0].id,true);
            native(r.nativeId);
            document.querySelector('#pane-courier .field-load')?.click();
          }catch(error){
            if(epoch===Api.getSessionEpoch())showToast(Api.friendlyError(error));
          }finally{button.disabled=false}
          return;
        }
        window.openFeedOrder020(r.id);
        const preview=by('modalBody').querySelector('[data-preview-pdf]');
        preview?.click();
        preview?.scrollIntoView({block:'start'});
      },
    });
  }
  function termsBlock(card,r){
    if(!CourierShift.mine(r)||card.querySelector('[data-cs-terms-detail]'))return;
    const trip=r.trip024||{};
    const rub=v=>{const n=Number(String(v??'').replace(/[\s₽]/g,'').replace(',','.'));return Number.isFinite(n)&&n>0?n:0};
    const money=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:2})+' ₽';
    const raw=String(trip.unload||'').trim();
    const none=/^(нет|none|без разгрузки|нет разгрузки|-|—)$/i.test(raw);
    const unload=!raw?'Разгрузка не указана':none?'Без разгрузки':/^с разгрузкой/i.test(raw)?raw:'С разгрузкой · '+raw;
    const delivery=rub(trip.amount)||rub(trip.price),lift=rub(trip.lift);
    const esc=s=>String(s??'').replace(/[&<>"']/g,v=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[v]));
    const box=document.createElement('div');
    box.className='cs-terms-detail';
    box.dataset.csTermsDetail='1';
    box.innerHTML='<div><span>Разгрузка</span><b>'+esc(unload)+'</b></div>'
      +'<div><span>Доставка</span><b>'+(delivery?esc(money(delivery)):'—')+'</b></div>'
      +'<div><span>Подъём</span><b>'+(lift?esc(money(lift)):'—')+'</b></div>';
    const anchor=card.querySelector('.oc-recipient')||card.querySelector('.s20-actions');
    if(anchor)anchor.after(box);else card.prepend(box);
  }
  function details(card,r){
    if(getCaps().isPureCourier&&CourierShift.mine(r))termsBlock(card,r);
    if(!screen||!getCaps().isPureCourier||!CourierShift.mine(r))return;
    const tools=card.querySelector('.s20-actions');
    const tel=CourierShift.phone(r.trip024?.foreman);
    const pt=CourierShift.point(r.pt);
    const link=(title,href)=>{
      const a=document.createElement('a');
      a.className='btn';a.textContent=title;a.href=href;
      if(!href.startsWith('tel:')){a.rel='noopener noreferrer';a.target='_blank'}
      tools.append(a);
    };
    if(!readOnly){
      if(tel)link('Позвонить прорабу','tel:'+tel);
      if(pt||r.address){
        link('Яндекс Карты',pt?CourierShift.routeUrl([{pt}]):'https://yandex.ru/maps/?text='+encodeURIComponent(r.address));
        link('Навигатор',pt?'yandexnavi://build_route_on_map?lat_to='+pt[1]+'&lon_to='+pt[0]:
          'yandexnavi://map_search?text='+encodeURIComponent(r.address));
        if(/iPhone|iPad|Macintosh/.test(navigator.userAgent))link('Карты Apple',
          'https://maps.apple.com/?daddr='+encodeURIComponent(pt?pt[1]+','+pt[0]:r.address)+'&dirflg=d');
      }
    }
    if(r.crmShipmentId&&state.rawShipments.some(s=>s.id===r.crmShipmentId&&s.courier_id===owner)){
      const b=document.createElement('button');
      b.type='button';b.className='btn';b.textContent='Отгрузка CRM';
      b.onclick=()=>native(r.crmShipmentId);tools.append(b);
    }
  }
  function activeCount(){
    return CourierShift.build({rows:state.me?.board?.rows||[],shipments:state.rawShipments,userId:state.me?.id}).active.length;
  }
  window.courierApp={prepare,reset,details,activeCount,render:isMap=>screen?.render(isMap),locate:id=>screen?.locate(String(id).replace(/^ext-/,''))};
})();
