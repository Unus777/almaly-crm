/* 020. The board remains a scoped snapshot. Explicit changes use exchange021. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const filters = new Map();
  const panes = new Map();
  const board = () => state.me?.board || {};
  const join = (...values) => values.filter(Boolean).join(' · ');
  const iso = d => d && d.split('-').reverse().join('.');
  const plurals = new Intl.PluralRules('ru');
  const records = n => n+' '+({one:'запись',few:'записи'}[plurals.select(n)]||'записей');
  const status = s => ({done:'Завершён',work:'В работе',new:'Новый',cancel:'Отменён',
    cancelled:'Отменён',delivered:'Доставлен',delivering:'В пути',awaiting_packaging:'Ожидает сборки',
    awaiting_deliver:'Ожидает отгрузки',arbitration:'Спор',driver_pickup:'У курьера',
    returned:'Возвращён',partially_returned:'Частичный возврат'})[s] || s;
  const feeds = {ozonFeed:'Ozon', yandex:'Яндекс Маркет', dealerFeed:'Дилеры', portal:'Заявки', routes:'*',ordersFeed:'*',freeOrders:'*'};
  const matches = (key,r) => feeds[key] === '*' || r.channel === feeds[key];
  const isCourier=()=>['courier','courier2'].includes(board().profile);
  // Shared previews belong exclusively to the courier picker. Legacy feeds represent assigned trips.
  const feedRows=()=>{
    const rows=board().rows||[];
    return isCourier()?rows.filter(r=>!r.pool||r.pool.scope==='mine'):rows;
  };
  const rowsFor = key => {
    if(key!=='ordersFeed'&&key!=='freeOrders')return feedRows();
    const rows=window.allOrderRows023?.()||[];
    return key==='freeOrders'?rows.filter(r=>['Обычный','Шоурум','Опт','Свободный','Прочие'].includes(r.channel)):rows;
  };
  const items = r => Array.isArray(r.items) ? r.items : [];
  const market = r => ['Ozon','Яндекс Маркет'].includes(r.channel);
  const poolOffice=()=>board().courierPoolEnabled&&['director','operations','yunus'].includes(board().profile);
  const freeTrip=r=>r.active&&!r.fbs&&r.pool?.scope==='free';
  const lateTrip=r=>freeTrip(r)&&r.pool.overdue;
  const warehouseLabels={new:'Ждёт сборки',accepted:'Принят складом',picking:'В сборке',
    packed:'Собран · можно забирать',shipped:'Отгружен',issue:'Проблема на складе',returned:'Возврат на склад',cancelled:'Сборка отменена'};
  function poolStage(r){
    if(!poolOffice()||!market(r)||!r.active||r.fbs||r.internalId)return '';
    const stage=r.warehouseState||r.courier026?.warehouseState;
    if(stage)return warehouseLabels[stage]||'';
    if(r.pool)return 'Уточняем готовность склада';
    if(!r.different&&!driver(r))return r.doc?'Накладная получена':'Ждём накладную 1С';
    return '';
  }
  const driver = r => {
    const name=String(r.pool?r.pool.ownerName||'':r.driver||'').trim();
    return !name || /^(?:не\s+назначен|без\s+курьера|[-–—])$/i.test(name) ? '' : name;
  };
  const noAddress = r => market(r) && !r.internalId && !r.delivery && !r.active ?
    'В архиве площадки нет адреса' : 'Адрес не указан';
  const defaults = (q='') => ({q,driver:'',channel:'',mode:'all',page:0,branch:''});
  const channel = r => r.channel==='Дилер'?'Дилеры':r.channel||'Прочие';
  // Split only the labelled 1C totals. Keep the original text for other formats.
  function invoice(value) {
    const [positions,...totals]=String(value||'').split(/\s*\|\s*/);
    if (!positions || !totals.length) return null;
    const units=[], other=[], lines=positions.split(/;\s*/);
    // The exported totals contain packages only. Loose pieces and pallets
    // remain distinct quantities in each line's prefix.
    const counts={'уп.':0,'палл.':0,'шт.':0};
    for (const line of lines) {
      if (!line.includes(' · ')) continue;
      for (const part of line.split(' · ',1)[0].split(' + ')) {
        const n=/^(\d+) (шт|палл|уп)\.?$/i.exec(part);
        if (n) counts[n[2].toLowerCase()+'.']+=+n[1];
      }
    }
    let weight='';
    for (const text of totals) {
      const count=/^Всего\s+(упаковок|паллет|штук)\s*:\s*(\d+)$/i.exec(text);
      const mass=/^Вес 1[СC]\s*:\s*([\d.,\s]+)\s*кг$/i.exec(text);
      if (count) {
        const unit=({упаковок:'уп.',паллет:'палл.',штук:'шт.'})[count[1].toLowerCase()];
        counts[unit]=+count[2];
      } else if (mass) weight=mass[1].trim().replace('.',',')+' кг';
      else if (text) other.push(text);
    }
    for (const [unit,n] of Object.entries(counts)) if (n) units.push(n+' '+unit);
    if (!weight || !units.length) return null;
    return {weight,units:units.join(' · '),lines:[...lines,...other]};
  }
  function foldList(html,label,long,warning=false) {
    if (state.tab==='map' || !long) return html;
    return '<details class="s20-lines"><summary>'+label+
      (warning?' <span class="x22-check">Уточнить количество</span>':'')+'</summary>'+html+'</details>';
  }
  function invoiceList({lines}) {
    const check=line=>line.endsWith('(количество уточнить)');
    const list=lines.map(line=>'<li'+(check(line)?' class="x22-check"':'')+'>'+esc(line)+'</li>').join('');
    return foldList('<ul>'+list+'</ul>','Состав накладной',lines.length>3 || lines.join('').length>220,lines.some(check));
  }
  function orderItems(rows) {
    const list=rows.map(i=>'<div class="s20-item"><b>'+esc(i.name||i.art||i.offer||'Позиция')+'</b><small>'+
      esc(join(i.art||i.offer,i.format,i.qty&&'Кол-во '+i.qty,i.packs&&i.packs+' уп.',i.sqm&&i.sqm+' м²',i.kg&&i.kg+' кг',i.wh))+'</small></div>').join('');
    const long=rows.length>3 || rows.some(i=>String(i.name||i.art||i.offer||'').length>180);
    return foldList(list,'Товары заказа · '+rows.length+' поз.',long);
  }
  function contents(info) {
    const box=document.createElement('div');
    box.className='x22-lines';
    const title=document.createElement('b');
    title.textContent='По накладной 1С · '+info.units+' · '+info.weight;
    box.append(title);
    box.insertAdjacentHTML('beforeend',invoiceList(info));
    return box;
  }
  const views=window.AlmalyViews;
  if (views?.renderCourier) {
    const original=views.renderCourier.bind(views);
    views.renderCourier=()=>{
      original();
      const selected=$('pane-courier')?.querySelector('.ocard.sel')?.dataset.entityId;
      if (!state.live || !selected) return;
      const shipment=state.rawShipments.find(row=>row.id===selected);
      const info=invoice(shipment?.packs_text);
      const panel=$('pane-courier').querySelector('.detail-card');
      if (!info || !panel || panel.querySelector('.x22-lines')) return;
      const facts=panel.querySelector('.facts');
      facts?.after(contents(info));
    };
  }
  function stamp(value) {
    if (!value) return 'нет данных';
    const dt = new Date(value.replace(' UTC','Z').replace(' ','T'));
    if (!Number.isFinite(dt.getTime())) return 'время неизвестно';
    return dt.toLocaleString('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',
      hour:'2-digit',minute:'2-digit'});
  }
  window.countFeed020 = key => feeds[key] && rowsFor(key).filter(r=>r.active && matches(key,r)).length;
  window.external020 = () => {
    const orders=[], shipments=[];
    const caps=state.tab==='dispatch'&&typeof getCaps==='function'?getCaps():null;
    for(const r of feedRows()) {
      if(r.channel==='Заявки'||r.fbs)continue;
      const id='ext-'+r.id;
      const stage=!r.active?(/отмен|cancel|return/i.test(r.status)?'cancelled':'delivered'):
        /в пути|у курьера|delivering|driver_pickup/i.test(r.status)?'in_transit':'planned';
      const name=r.delivery?driver(r):'';
      const run={id,marketOnly:!r.delivery,order_id:id,courier_id:name||null,courierName:name,method:'courier',
        scheduled_on:r.day,delivery_window:r.window,recipient:r.name,phone:r.phone,address:r.address,
        number_1c:r.cb,state:stage,lat:r.pt?.[1],lng:r.pt?.[0],packs_text:r.packs};
      // Include active postings in the map's "Без координат" list. These
      // projections never become writable shipments in state.rawShipments.
      const runs=r.delivery || r.pt || (market(r) && r.active) ? [run] : [];
      shipments.push(...runs);
      const local=caps&&r.crmOrderId&&state.orders?.find(o=>o.id===r.crmOrderId);
      orders.push({id,delivery:Boolean(r.delivery),channel:r.channel,number:r.number,cb:r.cb,client:r.name||'',address:r.address||'',
        ...(caps?{paymentHint:payment(r,local,caps).label,cue:orderCue.feed(r,r.different?'Статусы расходятся':stageOf(r))}:{}),
        phone:r.phone||'',itemsSummary:r.packs || items(r).map(i=>i.name||i.art||i.offer).join(', '),
        picks:[],docs:[],shipments:runs,state:!r.active?(stage==='cancelled'?'cancelled':'closed'):'new',
        scheduledOn:r.day,created:r.created,delivery_window:r.window,rawStatus:r.status,sourceStatus:status(r.status),external:true});
    }
    return {orders,shipments};
  };
  function journal(key,b,f) {
    if(key==='journal'){
      if(!Object.hasOwn(b.books,f.branch))f.branch=Object.keys(b.books)[0];
      return [['Дата','№ заказа','Тип','Категория','Источник','м²','Способ оплаты','Приход','Расход','Сейф'],
        [...(b.books[f.branch]||[])].reverse()];
    }
    if(key==='shiplog')return [['Дата','Заказ','Собран','Отгружен'],[...b.warehouse].reverse()];
    if(key==='stock')return [['Артикул','Наименование','Формат','Покрытие',
      ...(['tver','warehouse2'].includes(b.profile)?['Тверь','Резерв Тверь']:
        ['Москва','Тверь','Резерв Москва','Резерв Тверь'])],b.stock];
    if(key==='assignlog')return [['Дата','Поручение','Срок','Ответственный','Статус'],[...b.tasks].reverse()];
    if(key==='unassigned')return [['Организация','Контакт','Телефон','Адрес','В источнике'],b.unassigned];
  }
  const option = (v,title,chosen) => '<option value="'+esc(v)+'" '+(chosen===v?'selected':'')+'>'+esc(title)+'</option>';
  const clean = value => String(value??'').normalize('NFKC').toLowerCase().replace(/ё/g,'е')
    .replace(/[^\p{L}\p{N}]+/gu,' ').trim();
  const compact = value => clean(value).replaceAll(' ','');
  function search(query) {
    if(!query)return ()=>true;
    const words=clean(query).split(' ').filter(Boolean);
    const target=words.join('');
    const phone=target.replace(/^[78](?=\d{10}$)/,'');
    return r=>{
      if(!target)return false;
      if(/^\d+$/.test(phone) && compact(r.phone).includes(phone))return true;
      const fields=[r.number,r.cb,r.trip024?.ext,r.trip024?.foreman,r.address,r.phone,r.name,r.person,driver(r),r.packs,r.status,
        status(r.status),status(r.market),...items(r).flatMap(i=>[i.name,i.art,i.offer,i.offer_id,i.sku])].map(compact);
      if(fields.some(value=>value.includes(target)))return true;
      if(/^(?:уу)?цб\d+$/.test(target))return fields[1].replace(/цб0+(?=\d)/g,'цб').includes(target.replace(/цб0+(?=\d)/,'цб'));
      // A phone or posting number must match a single field, not isolated
      // digits scattered across the address, quantity and order number.
      return !/^\d+$/.test(target) && words.every(word=>fields.some(value=>value.includes(word)));
    };
  }
  const current=r=>r.active&&r.courier026?.stage!=='delivered';
  const routeModes={all:'Все',active:'В работе',today:'Сегодня',unscheduled:'Без даты',archive:'Завершены'};
  const deliveryOpen=r=>current(r)&&!r.fbs&&r.channel!=='Заявки';
  const dateBucket=r=>orderCue.bucket(r.day||r.delivery_date,r.window);
  const isToday=r=>dateBucket(r)==='today';
  const modes={
    pool:freeTrip,poolLate:lateTrip,
    today:r=>deliveryOpen(r)&&isToday(r),
    other:r=>deliveryOpen(r)&&dateBucket(r)==='other',
    overdue:r=>deliveryOpen(r)&&dateBucket(r)==='overdue',
    nocb:r=>deliveryOpen(r)&&!(r.has_cb??(r.cb&&r.cb!==r.number)),
    unscheduled:r=>deliveryOpen(r)&&dateBucket(r)==='none',
    all:r=>true,active:r=>r.active,archive:r=>!r.active,
    fbs:r=>!!r.fbs,free:r=>deliveryOpen(r)&&!r.has_courier&&!driver(r)&&(!r.internalId||r.delivery),
    pdf:r=>r.doc,check:r=>r.different
  };
  const quickModes={active:'Все активные',today:'На сегодня',nocb:'Без ЦБ',other:'На другую дату',free:'Без курьера'};
  const scopes={all:'Все',active:'В работе',archive:'Архив'};
  const decimal = value => {
    const n=Number(String(value??'').replace(/\s/g,'').replace(',','.'));
    return Number.isFinite(n)&&n>0?n:0;
  };
  const quantity = new Intl.NumberFormat('ru-RU',{maximumFractionDigits:3});
  const rub = n => quantity.format(n)+' ₽';
  // A partial sum is not a shipment total. Prefer the actual 1C totals when present.
  function total(rows,key){
    if(!rows.length||rows.some(item=>!decimal(item[key])))return 0;
    return rows.reduce((sum,item)=>sum+decimal(item[key]),0);
  }
  function cargo(r,o){
    const info=invoice(r.packs);
    const single=pattern=>{
      const found=[...String(r.packs||'').matchAll(pattern)];
      return found.length===1?decimal(found[0][1]):0;
    };
    const kg=decimal(info?.weight.replace(' кг',''))||single(/([\d.,]+)\s*кг/gi)||total(items(r),'kg')||decimal(o?.weightKg);
    // Product names contain sizes like "60*60 м2 1 сорт". Only use a labelled
    // or separated area as a fallback when structured line totals are absent.
    const sqm=total(items(r),'sqm')||decimal(o?.m2)||
      single(/(?:^|[;·|]|площадь\s*:?|всего\s*:?)\s*(\d+(?:[.,]\d+)?)\s*[мm][²2](?!\d)/gi);
    // Warehouse handoffs repeat the quantity in the item lines and the final total.
    const packs=total(items(r),'packs')||decimal(o?.packs)||
      single(/(?:^|\|)\s*Всего\s*:\s*(\d+)\s*уп(?:\.|\s|$)/gi)||single(/(\d+)\s*уп(?:\.|\s|$)/gi);
    const units=info?.units||(packs?quantity.format(packs)+' уп.':'');
    const text=join(units,kg&&quantity.format(kg)+' кг',sqm&&quantity.format(sqm)+' м²');
    return {kg,sqm,text,info,units};
  }
  function payment(r,o,caps) {
    if(caps.isPureWarehouse)return {label:''};
    if(caps.isPureCourier||['courier','courier2'].includes(board().profile)){
      const cash=decimal(r.trip024?.cash);
      return {label:cash&&!r.trip024.cashDone?'К получению · '+rub(cash):''};
    }
    if(o&&(caps.isLead||caps.isCoordinator)){
      if(o.hasUnpriced)return {label:'Уточнить цену',tone:'warn'};
      if(o.remaining>0)return {label:(o.paid>0?'Остаток · ':'К оплате · ')+rub(o.remaining),tone:'warn'};
      if(o.paymentState==='paid')return {label:join('Оплачено',o.amount&&rub(o.amount)),tone:'ok'};
    }
    const due=decimal(r.trip024?.cash);
    if(due&&!r.trip024?.cashDone)return {label:'К получению · '+rub(due),tone:'warn'};
    return {label:r.payment||(caps.isLead||caps.isCoordinator?'Оплата не указана':'')};
  }
  const glyph=path=>'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">'+path+'</svg>';
  const pin=glyph('<path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.7"/>');
  const time=glyph('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>');
  const box=glyph('<path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5"/>');
  const rowKey=r=>String(r.id||'crm-'+r.internalId);
  const titleOf=r=>r.channel==='Заявки'?'Портал':r.fbs?'Ozon · FBS':
    !r.internalId&&r.channel==='Яндекс Маркет'?'Яндекс Маркет · DBS':channel(r);
  const stageOf=r=>window.stage026?.(r.courier026)||(r.internalId?r.status:status(r.status))||'Без статуса';
  const cueOf=(r,o)=>{
    const cue=r.internalId&&o?.stageLabel?orderCue.order(o):orderCue.feed(r,stageOf(r));
    if(cue.tone==='problem'||!poolOffice())return cue;
    if(r.pool&&r.warehouseState==='issue')return {tone:'problem',label:'Проблема на складе'};
    return lateTrip(r)?{tone:'problem',label:'Нужен курьер'}:cue;
  };
  function cardData(r,o,caps){
    const first=items(r)[0]||{};
    const sku=article(first);
    const product=first.name||first.product_name||firstLine(o?.itemsSummary);
    const label=deliveryTime(r);
    const warehouse=poolStage(r);
    const courier=r.fbs?'Забирает Ozon':driver(r)||(modes.free(r)?'Без курьера':'');
    const stocks=o?.warehouses?.map(code=>state.warehouses?.find(w=>w.code===code)?.name||code);
    const stock=stocks?.length?stocks.join(', '):[...new Set(items(r).map(i=>i.wh).filter(Boolean))].join(', ');
    const load=cargo(r,o);
    const pay=payment(r,o,caps);
    const cue=cueOf(r,o);
    return {r,o,id:rowKey(r),sku,product,label,courier,stock,load,pay,cue,warehouse};
  }

  // Match exact catalog SKUs only. A marketplace title or the same colour isn't a match.
  const surfaces=Object.freeze({"VHP612038":"Айссноу","VHP612438":"Анталия Бланко","VHF612803":"Асфальт Грей Дарк","VHF612801":"Асфальт Грей Лайт","VHF612802":"Асфальт Грей","VHF612503":"Бетон Грей","VHFZ612810":"Бетон Крем","VHF612501":"Бетон Лайт","VHF612135":"Вуд Калифорния","VHF612857":"Вуд Монтано","VHF612158":"Вуд Невада","VHF612133":"Вуд Чикаго Браун","VHF612114":"Галина Грей Мат","VHP612441":"Дженнифер Скай","VHF612816":"Каро Вайт","VHP612439":"Кристал Оникс","VHP612440":"Латина","VHP612390":"Лейла","VHP612392":"Лемур Бианко","VHF612822":"Лиам Крем Мат","VHP612826":"Минерал Грей","VHF612800":"Миррор Вайт Мат","VHP612800":"Миррор Вайт","VHP612039":"Оливия Грей","VHP612887":"Оникс Клоуд","VHP612808":"Оро Вайт","VHP612037":"Патриция","VHF612105":"Ребекка","VHR612004":"Скайли","VHP612042":"Стоун Крем","VHF612823":"Томас Грей","VHF612122":"Травертин","VHR612002":"Цемент Дарк","VHM612805":"Эмперадор","VHJ600015":"Акация Карвинг","VHP600157":"Аляска Беж","VHP600806":"Аляска","VHJ600014":"Аргания Карвинг","VHF600096":"Аризона","VHP600003":"Ариэль","VHJ600001":"Арктик Карвинг","VHF600801":"Асфальт Грей Лайт","VHF600503":"Бетон Грей","VHF600501":"Бетон Лайт","VHF600849":"Вермонт Грей","VHP600865":"Георгия Полиш","VHF600850":"Георгия","VHFZ600837":"Графит Блек","VHP600274":"Джозефина Полиш","VHF600228":"Ева Вайт","VHF600268":"Зевс Грей Лайт","VHF600224":"Зевс Грей","VHF600818":"Ивори Стоун","VHJ600010":"Каррара Голд Карвинг","VHF600188":"Каспий Вайт","VHP600810":"Лиам Крем Полиш","VHF600851":"Лиам Крем","VHP600502":"Лили Вайт","VHP600132":"Лилия Беж","VHP600289":"Луна Грей Дарк","VHP600288":"Луна Грей Лайт","VHJ600006":"Меган Карвинг","VHP600813":"Минерал Браун","VHP600826":"Минерал Грей","VHP600000":"Миррор Вайт","VHF600822":"Нептун","VHF600252":"Оникс Грей Мат","VHJ600005":"Патриция Стоун","VHP600822":"Роуз Оникс","VHF600007":"Соль-Перец","VHP600801":"Статуарио","VHF600080":"Террацио Грей","VHF600249":"Травертин","VHF600229":"Флэшстоун","VHF600227":"Хлоя","VHP600853":"Элли Крем"});
  window.tile037=text=>(String(text||'').toUpperCase().match(/\bV[A-Z]+\d{6}\b/g)||[]).find(k=>Object.hasOwn(surfaces,k))||'';
  window.thumb037=sku=>Object.hasOwn(surfaces,sku)?
    '<img class="oc-swatch" src="/company/tiles037/'+sku+'.webp" width="48" height="44" loading="lazy" alt="">':'';
  const article=item=>item.art||item.offer||item.offer_id||item.sku||item.article;
  const summaryLines=text=>String(text||'').split('|',1)[0].split(/;\s*|,\s+(?=[^,]* × [\d.,]+ )/);
  const firstLine=text=>summaryLines(text)[0];
  function sample(lines,fallbackText,count){
    if(!lines?.length)lines=summaryLines(fallbackText);
    const first=lines[0];
    const raw=first&&typeof first==='object'?
      join(article(first),first.name||first.product_name,first.format):String(first||'');
    const text=raw||firstLine(fallbackText);
    const sku=window.tile037(text);
    const size=text.match(/(?:^|\D)(\d{2,4})\s*[xх×*]\s*(\d{2,4})(?!\d)/i);
    const format=size?size.slice(1).map(n=>n>=400&&n%10===0?n/10:n).join('×'):
      /\bV[A-Z]+612\d{3}\b/i.test(text)?'60×120':/\bV[A-Z]+600\d{3}\b/i.test(text)?'60×60':'';
    const extra=Math.max(Number(count)||0,lines.length)-1;
    const hint=format?' data-format="'+format+'"':'';
    const more=extra>0?'<i class="oc-more">+'+extra+'</i>':'';
    const html='<span class="oc-sample'+(format==='60×120'?' oc-wide':'')+'"'+hint+'>'+
      window.thumb037(sku)+more+'</span>';
    return {sku,html};
  }
  window.orderThumb039=(lines,fallbackText='',count=0)=>sample(lines,fallbackText,count).html;
  const channelIcon=name=>{
    if(name==='Ozon')return '<i class="oc-brand oc-oz" aria-hidden="true"></i>';
    if(name==='Яндекс Маркет')return '<i class="oc-brand oc-ym" aria-hidden="true">'+glyph('<path d="M2 16 8 5l1 12 6-10 1 11 6-11" stroke-width="3.3"/>')+'</i>';
    if(name==='Авито')return '<i class="oc-brand oc-av" aria-hidden="true"></i>';
    return name==='Дилер'||name==='Дилеры'?glyph('<path d="M4 10v10h16V10M3 10l2-6h14l2 6zM10 20v-5h4v5"/>'):box;
  };
  const cleanWindow=w=>/^\s*00:00\s*[-–—]\s*00:00\s*$/.test(w)?'Время не указано':w;
  function deliveryTime(r){
    const range=cleanWindow(r.window);
    if(range&&/\d\d\.\d\d\.\d{4}/.test(range))return range;
    const day=orderCue.validDay(r.day)&&isToday(r)?'Сегодня':iso(r.day)||r.created&&'Заказ от '+iso(r.created);
    return join(day,range)||'Без даты';
  }
  function statusOwner(r,label){
    if(!market(r)||r.internalId||!r.active||!/^(В пути|Принят|Согласован|Собран|Отгружен|Передан курьеру)$/.test(label))return label;
    if(r.courier026||r.delivery&&!r.virtualTrip&&!r.ozon_status_mismatch&&r.status!=='delivering')return 'Рейс · '+label;
    return 'Площадка · '+label;
  }
  function dueLabel(r,label){
    const bucket=deliveryOpen(r)?dateBucket(r):'none';
    const tag={today:'Сегодня',other:'Другая дата',overdue:'Просрочен'}[bucket];
    const day=r.day||r.delivery_date;
    const short=orderCue.shortWindow(cleanWindow(r.window));
    const range=short!==r.window&&/\d{2}\.\d{2}/.test(short);
    const date=orderCue.validDay(day)&&bucket!=='today'?iso(day).slice(0,5):'';
    const slot=short==='Время не указано'||/^00:00\s*[-–—]\s*23:59$/.test(short)?'':short;
    const text=range?short:join(date,slot)||(!tag?label:'');
    return `<span class="oc-when" title="${esc(label)}">${tag?'<span class="oc-'+bucket+'">'+tag+'</span>':''}${text?'<span>'+esc(text)+'</span>':''}</span>`;
  }
  function tile({r,o,id,sku,product,label,courier,stock,load,pay,cue,warehouse:stage}){
    const noCb=modes.nocb(r),overdue=modes.overdue(r);
    const ref=noCb?'Без ЦБ':r.cb&&r.cb!==r.number?r.cb:r.doc?'Лист 1С':'';
    const alert=window.deliveryMismatch037?.(r)||(r.different?'<span class="oc-conflict">Статус на площадке отличается</span>':'');
    const assign=window.deliveryAction037?.(r)||'';
    const swatch=sample(items(r),r.packs||product,r.internalId&&o?.itemsCount);
    const goods=surfaces[swatch.sku]||product||sku||'';
    const text=load.text||(!goods&&r.packs)||(!goods&&'Состав не указан')||'';
    const person=r.name||r.person||'';
    const channelName=titleOf(r);
    const site=stock||(!r.internalId&&r.shop!==r.channel?r.shop:'');
    const primaryWarehouse=stage&&r.warehouseState&&cue.tone!=='problem'&&!r.courier026&&r.active;
    const main=primaryWarehouse?stage:statusOwner(r,overdue?cue.label.replace(/^Просрочен · /,''):cue.label);
    const detail=r.internalId?'Открыть заказ':r.channel==='Заявки'?'Заявка':r.invoiceReview?'Сверить':r.doc?'Лист 1С':freeTrip(r)&&r.pool.canAssign?'Назначить':'Открыть заказ';
    const doc=detail==='Лист 1С';
    const action=assign||(doc?'<button class="oc-action" type="button" data-paper="'+esc(id)+'">'+glyph('<path d="M5 2h9l5 5v15H5zM14 2v6h5M9 12h6M9 16h6"/>')+' Лист 1С</button>':'');
    const stateLabel=primaryWarehouse?statusOwner(r,cue.label):stage&&stage!==main&&stage!==cue.label?(r.warehouseState?'Склад · ':'')+stage:'';
    const tone=cue.tone==='problem'||overdue?'problem':main===stage?({packed:'done',picking:'picking',accepted:'picking',shipped:'route',issue:'problem'}[r.warehouseState]||'new'):cue.tone;
    return `<article class="oc-tile${action?' oc-quick':''}" data-cue="${tone}">
      <button type="button" class="s20-row" data-id="${esc(id)}"${r.internalId?' data-internal="'+esc(r.internalId)+'"':''}>
        <span class="oc-pair"><span class="oc-tag">${channelIcon(r.channel)}${esc(channelName)}</span><span class="oc-stage cue-text">${esc(main)}</span></span>
        <span class="oc-pair oc-number"><b>${esc(r.number||r.cb||'Без номера')}</b><span${noCb?' class="oc-missing"':''}>${esc(ref)}</span></span>
        ${alert}<span class="oc-pair oc-who"><span class="oc-client${person?'':' oc-unknown'}">${esc(person||'Получатель не указан')}</span>${dueLabel(r,label)}</span>
        <span class="oc-line oc-address">${pin}<strong>${esc(r.address||noAddress(r))}</strong></span>
        <span class="oc-cargo">${swatch.html}<span>${goods?'<span class="oc-product">'+esc(goods)+(sku&&sku!==goods?' <small>'+esc(sku)+'</small>':'')+'</span>':''}
          <span class="oc-load${load.info?' x22-total':''}">${esc(text)}</span></span></span>
        ${stateLabel?'<span class="oc-warehouse">'+esc(stateLabel)+'</span>':''}
        <span class="oc-pair oc-ship"><span class="oc-line">${site?box:''}${esc(site||'')}</span><span${modes.free(r)?' class="oc-missing"':''}>${esc(courier)}</span></span>
        <span class="oc-bottom"><span class="oc-pay ${pay.tone||''}">${esc(pay.label||'')}</span>
          ${action?'':'<span class="oc-action">'+esc(detail)+'</span>'}
        </span>
      </button>${action}
    </article>`;
  }


  function shiftSummary(rows,linked){
    const active=rows.filter(r=>current(r)&&(!r.pool||r.pool.scope==='mine')), today=active.filter(modes.today);
    const runs=today.length?today:active;
    if(!runs.length)return '';
    const loads=runs.map(r=>cargo(r,linked(r)));
    const metric=(title,val)=>`<div><small>${title}</small><strong>${esc(val||'—')}</strong></div>`;
    const measure=(key,unit)=>{
      const n=total(loads,key);
      return n?quantity.format(n)+' '+unit:'';
    };
    const byWarehouse=new Map();
    for(const r of runs){
      const sites=[...new Set(items(r).map(i=>i.wh).filter(Boolean))];
      const name=sites.length===1?sites[0]:sites.length?'Несколько складов':'Склад';
      const group=byWarehouse.get(name)||{count:0,ready:0};
      group.count++;
      if(['shipped','packed'].includes(r.warehouseState||r.courier026?.warehouseState||r.courier026?.assembly))group.ready++;
      byWarehouse.set(name,group);
    }
    const marks=[...byWarehouse].map(([name,{count,ready}])=>
      `<div><span>${esc(name)}</span><span class="${ready===count?'ok':''}">${ready?'Готово '+ready+' из '+count:'Сборка не подтверждена'}</span></div>`).join('');
    return `<section class="oc-shift" aria-label="Сводка смены">
      ${metric(today.length?'На сегодня':'В работе',runs.length)}
      ${metric('Вес груза',measure('kg','кг'))}${metric('Площадь',measure('sqm','м²'))}
      <div class="oc-ready">${marks}</div></section>`;
  }
  function cardList(key,rows,slice){
    const caps=typeof getCaps==='function'?getCaps():{};
    const orders=new Map((state.orders||[]).map(o=>[o.id,o]));
    const linked=r=>orders.get(r.internalId||r.crmOrderId);
    const shift=key==='routes'?shiftSummary(rows,linked):'';
    return shift+'<div class="s20-list">'+slice.map(r=>tile(cardData(r,linked(r),caps))).join('')+'</div>';
  }
  function draw(key,pane,f) {
    const b=board();
    const sheet=journal(key,b,f);
    const q=f.q.toLowerCase().trim();
    let rows;
    if(sheet){
      rows=sheet[1].filter(r=>!q||r.join(' ').toLowerCase().includes(q));
    }else{
      const match=search(q);
      const modeFor=key==='routes'?{...modes,active:current,archive:r=>!current(r)}:modes;
      const scope=rowsFor(key).filter(r=>matches(key,r)&&(!f.channel||f.channel===channel(r))
        &&(!f.driver||f.driver===driver(r))&&match(r));
      for(const button of pane.querySelectorAll('[data-scope]')){
        const mode=button.dataset.scope;
        button.setAttribute('aria-pressed',String(f.mode===mode));
        button.querySelector('span').textContent=scope.filter(modeFor[mode]).length;
      }
      if(f.mode==='attention'){
        const byId=new Map((state.orders||[]).map(o=>[o.id,o]));
        rows=scope.filter(r=>cueOf(r,byId.get(r.internalId)).tone==='problem');
      }else rows=scope.filter(f.mode.startsWith('stage:')?r=>stageOf(r)===f.mode.slice(6):modeFor[f.mode]);
      rows.sort((a,b)=>Number(!!lateTrip(b))-Number(!!lateTrip(a))||Number(!!b.active)-Number(!!a.active)||String(b.day||b.created||'').localeCompare(a.day||a.created||''));
    }
    if(key==='routes'){
      rows.sort((a,b)=>Number(current(b))-Number(current(a))||(current(a)?(a.day||'9999').localeCompare(b.day||'9999'):0));
    }
    const last=Math.max(0,Math.ceil(rows.length/50)-1);
    f.page=Math.min(f.page,last);
    const slice=rows.slice(f.page*50,f.page*50+50);
    const cell=(value,index)=>{
      const text=String(value??'');
      const label=' data-label="'+esc(sheet[0][index]||'')+'"';
      if(key==='assignlog' && index===1 && text.length>80)
        return '<td class="s20-task"'+label+'><details><summary><span>'+esc(text)+'</span></summary></details></td>';
      return '<td'+label+'>'+esc(text)+'</td>';
    };
    const table=()=>'<div class="s20-table" data-sheet="'+key+'"><table><thead><tr>'+sheet[0].map(t=>'<th scope="col">'+esc(t)+'</th>').join('')+
      '</tr></thead><tbody>'+slice.map(row=>'<tr>'+row.map(cell).join('')+'</tr>').join('')+'</tbody></table></div>';
    pane.querySelector('.s20-content').innerHTML=rows.length?(sheet?table():cardList(key,rows,slice)):
      '<div class="s20-empty">Нет записей по заданным условиям'+
      (q||f.driver||f.channel||f.mode!=='all'?'<button class="btn sm" data-show-all>Показать все</button>':'')+'</div>';

    const visibleMode=pane.querySelector('.s20-quick [aria-pressed=true]');
    const filterCount=[f.driver,f.channel,f.branch&&f.branch!==Object.keys(b.books||{})[0],
      f.mode!=='all'&&!(key==='routes'&&f.mode==='active')&&!visibleMode].filter(Boolean).length;
    const toggle=pane.querySelector('[data-filters]');
    if(toggle){
      toggle.querySelector('span').textContent=filterCount?'Фильтры · '+filterCount:'Фильтры';
      toggle.classList.toggle('has-filter',filterCount>0);
      const applied=[...pane.querySelectorAll('select[data-field]')].filter(el=>el.value&&el.value!=='all'&&!(visibleMode&&el.dataset.field==='mode'))
        .map(el=>el.selectedOptions[0]?.textContent).filter(Boolean);
      const summary=pane.querySelector('.s20-applied');
      summary.textContent=join(...applied);
      summary.hidden=!summary.textContent;
      pane.querySelector('[data-results]').textContent=rows.length?'Показать · '+records(rows.length):'Нет записей';
    }
    const printBtn=pane.querySelector('[data-print-feed]');
    if(printBtn){
      printBtn.hidden=!rows.length;
      printBtn._rows=rows;
    }
    pane.querySelector('.s20-page').innerHTML='<span>'+(last?(f.page*50+1)+'–'+(f.page*50+slice.length)+' из '+rows.length:records(rows.length))+'</span>'+(last?
      '<button data-step="-1" '+(!f.page?'disabled':'')+'>Назад</button>'+(f.page+1)+' / '+(last+1)+
      '<button data-step="1" '+(f.page===last?'disabled':'')+'>Дальше</button>':'');
  }
  window.openFeed020 = (key,query='') => {
    const tab=key==='ordersFeed'?'orders':key;
    if(!state.live||!Object.hasOwn(feeds,key)||!getCaps().tabs.includes(tab))return;
    if(query)filters.set(key,defaults(String(query)));
    else filters.delete(key);
    window.companyNavigate(tab);
  };
  window.openFeedMode039 = (key,mode='active') => {
    const tab=key==='ordersFeed'?'orders':key;
    if(!state.live||!Object.hasOwn(feeds,key)||!getCaps().tabs.includes(tab))return;
    const f=defaults();
    f.mode=mode;
    filters.set(key,f);
    window.companyNavigate(tab);
  };
  window.openPrintRegistry039 = (title,subtitle,list=[]) => {
    if(!list.length)return showToast('Нет записей для печати');
    let dlg=$('printReg039');
    if(!dlg){
      dlg=document.createElement('dialog');
      dlg.id='printReg039';
      dlg.className='print-reg039';
      dlg.addEventListener('click',ev=>{if(ev.target===dlg)dlg.close()});
      document.body.append(dlg);
    }
    const stampNow=new Date().toLocaleString('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'});
    dlg.innerHTML=`<div class="pr039-box">
      <header class="pr039-head">
        <div><h2>${esc(title)}</h2><small>${esc(join(subtitle,'Сформировано '+stampNow+' МСК'))}</small></div>
        <div class="pr039-actions">
          <button type="button" class="btn pri sm" data-pr-run>Печать / PDF</button>
          <button type="button" class="btn ghost sm" data-pr-close>Закрыть</button>
        </div>
      </header>
      <div class="pr039-wrap">
        <table class="pr039-table">
          <thead><tr><th>№ заказа</th><th>1С (ЦБ)</th><th>Канал / Склад</th><th>Клиент / Адрес / Дата</th><th>Состав</th><th>Груз</th><th>Курьер / Статус</th></tr></thead>
          <tbody>${list.map(row=>`<tr>
            <td><b>${esc(row.ref||'—')}</b></td>
            <td>${esc(row.cb||'Без ЦБ')}</td>
            <td>${esc(row.source||'—')}</td>
            <td>${esc(row.party||'—')}</td>
            <td>${esc(row.items||'—')}</td>
            <td>${esc(row.cargo||'—')}</td>
            <td>${esc(row.owner||'—')}</td>
          </tr>`).join('')}</tbody>
        </table>
      </div>
    </div>`;
    dlg.querySelector('[data-pr-close]').onclick=()=>dlg.close();
    dlg.querySelector('[data-pr-run]').onclick=()=>window.print();
    if(!dlg.open)dlg.showModal();
  };
  window.printWarehouseSheet039 = () => {
    const p=window.AlmalyViews?._lastWarehousePrint;
    if(!p?.rows?.length)return showToast('Нет заданий для печати');
    window.openPrintRegistry039('Реестр сборки · '+p.whName,'Заданий: '+p.rows.length,p.rows);
  };
  window.renderFeed020 = (key,optionalPane) => {
    if(!state.live)return;
    const b=board(), pane=optionalPane||$('pane-'+key);
    if(!pane)return;
    const f=filters.get(key)||defaults();
    if(!filters.has(key)&&(key==='ozonFeed'||['routes','ordersFeed'].includes(key)&&rowsFor(key).some(current)))f.mode='active';
    filters.set(key,f);panes.set(key,pane);
    const sheet=journal(key,b,f);
    const feed=rowsFor(key).filter(r=>matches(key,r));
    const channels=key==='ordersFeed'?[...new Set(feed.map(channel))].sort((a,b)=>a.localeCompare(b,'ru')):[];
    if(!channels.includes(f.channel))f.channel='';
    const drivers=[...new Set(feed.map(driver).filter(Boolean))].sort();
    if(!drivers.includes(f.driver))f.driver='';
    const stages=sheet||key==='routes'?[]:[...new Set(feed.map(stageOf))].sort((a,b)=>a.localeCompare(b,'ru'));
    if(f.mode.startsWith('stage:')&&!stages.includes(f.mode.slice(6)))f.mode='all';
    const ozon=(key==='ozonFeed'||key==='ordersFeed')&&b.ozonAt;
    const yandex=(key==='yandex'||key==='ordersFeed')&&b.marketAt;

    const source=join(b.sheetsAt&&'Обновлено '+stamp(b.sheetsAt),ozon&&'Ozon '+stamp(ozon),
      yandex&&'Маркет '+stamp(yandex),key==='journal'&&b.month);
    const stale=[['Доставка',b.sheetsAt],['Яндекс Маркет',yandex],['Ozon',ozon]]
      .filter(([,t])=>t&&Date.now()-new Date(t.replace(' UTC','Z').replace(' ','T')).getTime()>7200000)
      .map(([name])=>name).join(', ');
    const filterable=!sheet||key==='journal';
    const icon=glyph('<path d="M3 7h3m5 0h10M3 17h10m5 0h3"/><circle cx="8.5" cy="7" r="2.5"/><circle cx="15.5" cy="17" r="2.5"/>');
    const reset='<button type="button" data-reset aria-label="Сбросить фильтры">Сбросить</button>';
    const scopeModes=key==='routes'?routeModes:feed.some(r=>r.fbs)?{...scopes,fbs:'FBS'}:scopes;
    const poolFilters=poolOffice()&&['ordersFeed','ozonFeed','yandex'].includes(key);
    if(!poolFilters&&['pool','poolLate'].includes(f.mode))f.mode='all';
    const poolModes=poolFilters?{pool:'Ждут курьера',poolLate:'Долго без курьера'}:{};
    const toggle=`<button type="button" data-filters aria-controls="filters-${key}" aria-expanded="${!!f.expanded}">${icon}<span>Фильтры</span></button>`;
    const branch=key==='journal'?'<select aria-label="Точка" data-field="branch">'+
      Object.keys(b.books).map(k=>option(k,k,f.branch)).join('')+'</select>':'';
    const stateOptions={all:'Все заказы',active:'В работе',...poolModes,attention:'Требуют внимания',archive:'Архив',...(feed.some(r=>r.fbs)?{fbs:'Склад FBS'}:{}),
      ...(key==='portal'?{}:{today:'На сегодня',other:'На другую дату',overdue:'Просрочено',unscheduled:'Без даты',nocb:'Без ЦБ',pdf:'С накладной',free:'Без курьера',check:'Разные статусы'})};
    const select=(title,field,options)=>`<select aria-label="${title}" data-field="${field}">${options}</select>`;
    const channelFilter=channels.length?select('Канал','channel',option('','Все каналы',f.channel)+
      channels.map(n=>option(n,n,f.channel)).join('')):'';
    const stageFilter=sheet||key==='routes'?'':select('Состояние','mode',
      Object.entries(stateOptions).map(([v,n])=>option(v,n,f.mode)).join('')+
      '<optgroup label="Статус заказа">'+stages.map(n=>option('stage:'+n,n,f.mode)).join('')+'</optgroup>');
    const driverFilter=drivers.length&&key!=='routes'?select('Курьер','driver',option('','Все курьеры',f.driver)+
      drivers.map(n=>option(n,n,f.driver)).join('')):'';
    const showQuick=!sheet&&key!=='routes'&&key!=='portal';
    const chips=(options,primary=false)=>`<div class="s20-scopes${primary?' s20-quick':''}" role="group" aria-label="${primary?'Быстрые фильтры':'Отбор заказов'}">${Object.entries(options)
      .map(([k,label])=>`<button type="button" data-scope="${k}">${label} <span></span></button>`).join('')}</div>`;
    const secondary={...scopeModes,...poolModes};
    if(showQuick)delete secondary.active;
    const filterPanel=filterable?`<div class="s20-panel" id="filters-${key}">
      ${channelFilter}${stageFilter}${driverFilter}${branch}${key==='routes'?'<button type="button" data-account>Уведомления</button>':''}
      ${!sheet&&key!=='portal'&&key!=='routes'?'<button type="button" data-print-feed hidden>Печать реестра</button>':''}${reset}${sheet?'':chips(secondary)}<button type="button" data-results></button></div>`:'';
    pane.innerHTML=`<div class="s20-bar">
      <input type="search" aria-label="Поиск по разделу" placeholder="${sheet?'Поиск по таблице':'Номер, ЦБ, адрес, телефон'}" value="${esc(f.q)}">
      ${filterable?toggle:reset}${filterPanel}${showQuick?chips(quickModes,true):''}</div>
      <div class="s20-applied" hidden></div>
      <div class="s20-meta">${source&&!sheet?'<details class="s20-refresh"><summary>Обновление данных</summary><small>'+esc(source)+' · МСК</small></details>':'<small>'+(source?esc(source)+' · МСК':'')+'</small>'}
      ${stale?'<button type="button" class="oc-conflict s20-stale-link" data-sync-now>'+esc(stale)+' · старше 2 ч · Обновить</button>':''}<div class="s20-page"></div></div>
      <div class="s20-content"></div>`;
    const toggleFilters=()=>{
      f.expanded=!f.expanded;
      const button=pane.querySelector('[data-filters]');
      button.setAttribute('aria-expanded',String(f.expanded));
      if(!f.expanded)button.focus({preventScroll:true});
    };
    pane.onkeydown=ev=>{
      if(ev.key==='Escape'&&f.expanded&&ev.target.closest('.s20-bar'))toggleFilters();
    };
    const render=()=>draw(key,pane,f);
    pane.querySelector('input').oninput=e=>{f.q=e.target.value;f.page=0;render()};
    pane.onchange=e=>{const field=e.target.dataset.field;if(field){f[field]=e.target.value;f.page=0;render()}};
    pane.onclick=e=>{
      const btn=e.target.closest('button');
      if(!btn)return;
      if(btn.matches('[data-filters],[data-results]'))return toggleFilters();
      if(btn.hasAttribute('data-account'))return openAccountModal();
      if(btn.hasAttribute('data-sync-now')){
        const prevText=btn.textContent;
        btn.disabled=true;
        btn.textContent='Обновляем…';
        syncFromLiveApi({silent:true}).then(ok=>{if(ok)showToast('Данные обновлены')})
          .finally(()=>{if(btn.isConnected){btn.disabled=false;btn.textContent=prevText}});
        return;
      }
      if(btn.hasAttribute('data-print-feed')){
        const list=(btn._rows||[]).map(r=>{
          const linked=state.orders?.find(o=>o.id===(r.internalId||r.crmOrderId));
          const c=cardData(r,linked,typeof getCaps==='function'?getCaps():{});
          const lines=items(r).map(i=>join(i.name||i.product_name,article(i),i.qty&&i.qty+' шт.',i.packs&&i.packs+' уп.')).join('; ')||r.packs||c.product||'—';
          return {
            ref:r.number||r.cb||'—',
            cb:r.cb&&r.cb!==r.number?r.cb:(r.has_cb===false?'Без ЦБ':'—'),
            source:join(titleOf(r),c.stock),
            party:join(r.name||r.person,r.address,c.label),
            items:lines,
            cargo:c.load.text||'—',
            owner:join(c.courier,stageOf(r))
          };
        });
        const label=document.getElementById('pageTitle')?.textContent||'Заказы';
        return window.openPrintRegistry039('Реестр 1С · '+label,records(list.length),list);
      }
      if(btn.matches('[data-reset],[data-show-all]')){filters.delete(key);if(key!=='routes'||btn.hasAttribute('data-show-all'))filters.set(key,defaults());window.renderFeed020(key,pane)}
      if(btn.dataset.scope){
        f.mode=btn.dataset.scope;
        if(key!=='routes')pane.querySelector('[data-field=mode]').value=f.mode;
        f.page=0;
        render();
      }
      if(btn.dataset.step){f.page+=Number(btn.dataset.step);render();window.scrollTo(0,0)}
      const id=btn.dataset.id||btn.dataset.paper;
      if(!id)return;
      const r=rowsFor(key).find(row=>rowKey(row)===id&&matches(key,row));
      if(!r)return showToast('Обновите список заказов');
      if(r.internalId)window.companyOpenOrder(r.internalId);
      else {
        window.openFeedOrder020(id);
        if(btn.dataset.paper&&r.doc){
          const preview=$('modalBody').querySelector('[data-preview-pdf]');
          preview?.click();
          requestAnimationFrame(()=>preview?.scrollIntoView({block:'nearest'}));
        }
      }
    };
    render();
  };

  function paymentPanel(r,mine){
    if(mine)return '';
    const caps=typeof getCaps==='function'?getCaps():{};
    if(caps.isPureCourier||caps.isPureWarehouse)return '';
    const o=r.crmOrderId&&state.orders?.find(order=>order.id===r.crmOrderId);
    const pay=payment(r,o,caps);
    const canCash=o&&window.canAcceptOrderCash?.(o);
    const cashBtn=canCash?`<button type="button" class="btn ok sm" data-feed-cashpay="${esc(o.id)}">Принять оплату в кассу</button>`:'';
    const priced=o&&(caps.isLead||caps.isCoordinator)&&!o.hasUnpriced&&o.amount>0&&Number.isFinite(o.remaining);
    if(!priced&&!pay.label&&!cashBtn)return '';
    if(!priced)return `<div class="oc-money"><div class="oc-pair"><span>Оплата</span><strong class="${pay.tone||''}">${esc(pay.label)}</strong></div>${cashBtn}</div>`;
    return `<section class="oc-money"><div class="oc-pair"><b>Оплата</b><b>${rub(o.amount)}</b></div>
      <progress aria-label="Оплачено" value="${esc(o.paid||0)}" max="${esc(o.amount)}"></progress>
      <div class="oc-pair"><span>Внесено ${rub(o.paid||0)}</span>
      <span class="${o.remaining>0?'warn':'ok'}">${o.remaining>0?'Остаток '+rub(o.remaining):'Оплачено'}</span></div>${cashBtn}</section>`;
  }
  function paper(r){
    if(!r.doc)return '';
    return `<section class="oc-doc">
      <button type="button" class="oc-paper" data-preview-pdf aria-expanded="false">
        <span aria-hidden="true">1С</span><span>Лист сборки 1С<strong>${esc(r.cb||r.doc.name||'Накладная PDF')}</strong></span>
        <span data-label>Просмотр</span>
      </button><div class="oc-reader" hidden></div></section>`;
  }
  function bindPreview(r,card){
    const btn=card.querySelector('[data-preview-pdf]');
    if(!btn)return;
    const reader=card.querySelector('.oc-reader');
    const modal=$('modal');
    const label=btn.querySelector('[data-label]');
    let url;
    function close(){
      watch.disconnect();
      reader.hidden=true;
      reader.replaceChildren();
      btn.setAttribute('aria-expanded','false');
      label.textContent='Просмотр';
      if(url)URL.revokeObjectURL(url);
      url=null;
    }
    const watch=new MutationObserver(()=>{
      if(!btn.isConnected||!modal.classList.contains('show'))close();
    });
    btn.onclick=async()=>{
      if(url)return close();
      const epoch=Api.getSessionEpoch();
      label.textContent='Загрузка…';
      btn.disabled=true;
      try{
        const blob=await documentPdf(r);
        if(!btn.isConnected||epoch!==Api.getSessionEpoch()||!modal.classList.contains('show'))return;
        url=URL.createObjectURL(blob);
        const frame=document.createElement('iframe');
        frame.title='Лист сборки 1С';
        frame.src=url;
        const link=document.createElement('a');
        link.href=url;
        link.target='_blank';
        link.rel='noopener noreferrer';
        link.textContent='Открыть PDF на весь экран';
        reader.replaceChildren(link,frame);
        reader.hidden=false;
        btn.setAttribute('aria-expanded','true');
        label.textContent='Свернуть';
        watch.observe(modal,{attributes:true,attributeFilter:['class']});
        watch.observe(card,{childList:true});
      }catch{
        close();
        showToast('Не удалось открыть накладную. Обновите список и повторите.');
      }finally{
        btn.disabled=false;
        if(!url)label.textContent='Просмотр';
      }
    };
  }
  async function documentPdf(row){
    const response=await fetch('/api/company/documents/'+encodeURIComponent(row.id),
      {headers:{Authorization:'Bearer '+Api.token},cache:'no-store',mode:'same-origin',redirect:'error'});
    if(!response.ok||response.headers.get('content-type')?.split(';')[0]!=='application/pdf')throw Error();
    const blob=await response.blob();
    if(await blob.slice(0,5).text()!=='%PDF-')throw Error();
    return blob;
  }
  async function pdf(row,btn) {
    const epoch=Api.getSessionEpoch();
    btn.disabled=true;
    try{
      const blob=await documentPdf(row);
      if(epoch!==Api.getSessionEpoch())return;
      const link=document.createElement('a');
      link.href=URL.createObjectURL(blob);link.download=row.doc.name;link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    }catch{showToast('Накладная недоступна. Обновите список и повторите.')}
    finally{btn.disabled=false}
  }
  window.courierTools020={cargo,pdf};
  function poolPanel(card,r){
    let box=card.querySelector('.c26');
    if(!box){
      box=document.createElement('section');
      box.className='c26';
      const title=document.createElement('b');
      title.textContent=driver(r)?'Курьер · '+driver(r):lateTrip(r)?'Нужно назначить курьера':'Заказ ждёт курьера';
      const stage=document.createElement('div');
      stage.textContent=poolStage(r);
      box.append(title,stage);
      card.querySelector('.s20-note').after(box);
    }
    const editable=()=>state.live&&poolOffice()&&r.active&&!r.fbs&&r.pool.canAssign===true&&
      (freeTrip(r)||r.pool.scope==='other'&&r.courier026?.transfer)&&
      Number.isInteger(r.pool.version)&&location.pathname!=='/cabinet'&&!document.body.classList.contains('cabinet-readonly');
    if(!editable())return;
    box.classList.add('pool-office');
    const epoch=Api.getSessionEpoch();
    const active=()=>epoch===Api.getSessionEpoch()&&editable()&&box.closest('#modal.show');
    const controls=document.createElement('div');
    controls.className='pool-controls';
    const select=document.createElement('select');
    select.setAttribute('aria-label','Курьер');
    select.add(new Option('Загрузка…',''));
    const button=document.createElement('button');
    button.type='button';
    button.className='btn pri';
    button.textContent='Назначить';
    select.disabled=button.disabled=true;
    controls.append(select,button);
    const feedback=document.createElement('p');
    feedback.setAttribute('role','status');
    box.append(controls,feedback);
    let request;
    select.onchange=()=>{request=null;feedback.textContent='';button.disabled=!select.value};
    async function load(){
      button.disabled=true;
      try{
        const {couriers:peers}=await Api.req('GET','/api/company/courier-pool/peers');
        if(!active())return;
        const couriers=peers.filter(peer=>peer.id!==r.pool.ownerId&&peer.name!==driver(r));
        select.replaceChildren(new Option(couriers.length?'Выберите курьера':'Нет доступных курьеров',''));
        for(const peer of couriers)select.add(new Option(peer.name,peer.id));
        select.disabled=!couriers.length;
        button.textContent='Назначить';
        button.onclick=assign;
      }catch{
        if(!active())return;
        select.replaceChildren(new Option('Курьеры недоступны',''));
        button.textContent='Повторить';
        button.disabled=false;
        button.onclick=load;
      }
    }
    async function assign(){
      if(!active()||button.disabled||!select.value)return;
      const decline=box.querySelector('.c26-controls');
      if(decline?.querySelector('[data-save26],button:disabled')){
        feedback.textContent='Завершите или отмените текущее действие.';
        return;
      }
      request??={request_id:crypto.randomUUID(),to_id:select.value,version:r.pool.version};
      select.disabled=button.disabled=true;
      if(decline)decline.inert=true;
      feedback.textContent='Назначаем курьера…';
      let conflict=false;
      try{
        await Api.req('POST','/api/company/courier/'+encodeURIComponent(r.id)+'/claim',request);
      }catch(e){
        if(e.status!==409){
          if(!active())return;
          feedback.textContent=e.friendly||'Не удалось назначить курьера. Повторите попытку.';
          select.disabled=button.disabled=false;
          if(decline)decline.inert=false;
          return;
        }
        conflict=true;
      }
      if(epoch!==Api.getSessionEpoch()||!state.live)return;
      let next;
      try{next=await Api.req('GET','/api/company/board')}
      catch{
        if(active())feedback.textContent=conflict?'Заказ изменился. Обновите список.':'Курьер назначен. Обновите список.';
        return;
      }
      if(epoch!==Api.getSessionEpoch()||!state.live)return;
      const reopen=active();
      if(!reopen&&busy())return;
      state.me.board=next;
      renderAll();
      if(!reopen||!box.closest('#modal.show'))return;
      if(next.rows.some(row=>row.id===r.id))window.openFeedOrder020(r.id);
      else closeModal();
      showToast(conflict?'Заказ уже изменился. Данные обновлены.':'Курьер назначен');
    }
    load();
  }
  window.openFeedOrder020 = id => {
    if(!state.live)return;
    const r=board().rows?.find(row=>row.id===id.replace(/^ext-/,''));
    if(!r)return showToast('Обновите список заказов');
    const mine=isCourier();
    if(mine&&r.pool&&r.pool.scope!=='mine')return showToast(freeTrip(r)?'Выберите заказ в разделе «Свободные»':'Рейс назначен другому курьеру');
    const card=$('modalBody');
    card.classList.add('wide-m');

    const caps=typeof getCaps==='function'?getCaps():{};
    const origin=market(r)?'Только чтение на площадке':board().sheetsAt?'Обновлено '+stamp(board().sheetsAt)+' МСК':'';
    const pooled=poolOffice()&&r.pool;
    const awaiting=!pooled&&!r.courier026&&poolStage(r);
    const pending=!r.fbs&&!r.delivery&&r.active&&r.channel!=='Заявки'&&!pooled;
    const note=join(r.different&&'Статусы в доставке и на площадке отличаются',
      (awaiting&&r.warehouseState?'Склад · '+awaiting:awaiting)||pending&&'Курьер ещё не назначен',pooled&&r.courier026&&driver(r)&&'Курьер · '+driver(r),origin);
    const info=invoice(r.packs);
    const {label,courier,stock,cue,load}=cardData(r,state.orders?.find(o=>o.id===r.crmOrderId),caps);
    const stage='<span class="oc-stage" data-stage="'+cue.tone+'">'+esc(statusOwner(r,stageOf(r)))+'</span>';
    const onMap=!r.fbs&&r.pt&&r.channel!=='Заявки'&&caps.canSeeMap&&(!mine||!window.CourierShift||(current(r)&&CourierShift.point(r.pt)));
    const fields=[
      ['Канал',join(r.channel,r.shop!==r.channel&&r.shop)],['Дата заказа',iso(r.created)],
      ['В Доставке',r.courier026&&status(r.status)],['На площадке',status(r.market||market(r)&&!r.delivery&&r.status)],
      ['Курьер',!mine&&courier],['Склад',stock],['Состояние на складе',warehouseLabels[r.warehouseState]],['Накладная',!r.doc&&r.cb],
      ['Контакт',r.person!==r.name&&r.person],['Телефон',r.phone],['Способ',r.method],
      ['Упаковки',!info&&r.packs]];
    card.innerHTML=`<div class="sh-head oc-heading"><div><h2>№ ${esc(r.number)}</h2>${stage}</div>
        <button type="button" class="xbtn" aria-label="Закрыть" onclick="closeModal()">×</button></div>
      <div class="oc-recipient"><strong>${esc(r.name||r.person||'Получатель не указан')}</strong>
        ${mine?'':`<div class="oc-line">${pin}<span>${esc(r.address||noAddress(r))}</span></div><div class="oc-line">${time}<span>${esc(label)}</span></div>`}
      </div>
      <p class="s20-note${r.different?' warn':''}">${esc(note)}</p>
      <div class="s20-actions">${r.doc?'<button class="btn" data-pdf>Скачать PDF</button>':''}
        ${onMap&&state.tab!=='map'?'<button class="btn" data-location>На карте</button>':''}</div>
      ${paper(r)}
      ${!info&&load.text?'<strong class="oc-summary">'+esc(load.text)+'</strong>':''}
      ${paymentPanel(r,mine)}
      <details class="oc-facts"><summary>Данные заказа и история</summary>
        <dl class="s20-fields">${fields.filter(([,v])=>v).map(([k,v])=>'<dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd>').join('')}</dl>
      </details>${orderItems(items(r))}`;
    $('modal').classList.add('show');
    if(info)(card.querySelector('.oc-doc')||card.querySelector('.s20-actions')).after(contents(info));
    bindPreview(r,card);
    const download=card.querySelector('[data-pdf]');
    if(download)download.onclick=()=>pdf(r,download);
    const location=card.querySelector('[data-location]');
    if(location)location.onclick=()=>window.companyMap(['ext-'+r.id]);
    const cashPay=card.querySelector('[data-feed-cashpay]');
    if(cashPay)cashPay.onclick=()=>window.openOrderCashPayment?.(cashPay.dataset.feedCashpay);
    if(r.crmOrderId && state.orders?.some(o=>o.id===r.crmOrderId)){
      const local=document.createElement('button');
      local.type='button';
      local.className='btn';
      local.dataset.orderDetails='1';
      local.textContent='Заказ и оплата';
      local.onclick=()=>{closeModal();window.companyOpenOrder(r.crmOrderId)};
      card.querySelector('.s20-actions').append(local);
    }
    const hasJob=r.warehouseState||r.courier026?.warehouseState||
      (r.crmOrderId&&state.orders?.find(o=>o.id===r.crmOrderId)?.picks?.some(j=>j.state!=='cancelled'));
    if(!mine && !r.pool && !hasJob && deliveryOpen(r) && (caps.isLead||caps.isCoordinator) && window.openWarehouseDispatch027){
      const whBtn=document.createElement('button');
      whBtn.type='button';
      whBtn.className='btn';
      whBtn.dataset.warehouseUpload='1';
      whBtn.textContent='Передать на склад';
      whBtn.onclick=()=>window.openWarehouseDispatch027({boardRow:r});
      card.querySelector('.s20-actions').append(whBtn);
    }
    window.logistics024?.(card,r);
    if(!pooled||!freeTrip(r)&&r.courier026)window.courier026?.(card,r);
    if(pooled)poolPanel(card,r);
    if(mine)window.courierApp?.details(card,r);
    if(!mine){
      const actions=card.querySelector('.s20-actions');
      card.querySelector('.s20-note').after(actions);
      const notes=card.querySelector('.l024');
      if(notes)card.querySelector('.oc-facts').before(notes);
    }
    card.scrollTop=0;
    window.orderDrawer028?.(card,r);
    if(!mine&&!r.pool&&!r.fbs&&(r.delivery||r.channel==='Заявки'||(board().exchangeEnabled&&market(r)&&r.active)))window.mountExchange021(card,r.id,'№ '+r.number,r.channel==='Заявки');
  };
  window.clearFeed020=()=>{
    window.clearExchange021?.();
    filters.clear();
    for(const pane of panes.values()){pane.replaceChildren();pane.onclick=pane.onchange=null}
    panes.clear();
    if($('modalBody').querySelector('.s20-fields')){closeModal();$('modalBody').replaceChildren()}
  };
  // Do not steal focus or reset a manager's draft on a scheduled refresh.
  const busy=()=>state.loading||document.hidden||document.querySelector('#modal.show,#orderSheet.show,dialog[open]')||
    document.activeElement?.matches('input,select,textarea,[contenteditable]');
  const poolSnapshot=b=>JSON.stringify((b.rows||[]).filter(r=>r.pool).map(r=>[r.id,r.pool,r.warehouseState]));
  let poll=0;
  setInterval(async()=>{
    const warehouse=['warehouse','warehouse2'].includes(board().profile);
    if(++poll%6!==0&&!(board().courierPoolEnabled&&(isCourier()||warehouse)))return;
    if(!state.live||busy())return;
    const session=Api.getSessionEpoch();
    const before=board();
    try{
      const next=await Api.req('GET','/api/company/board');
      if(session!==Api.getSessionEpoch()||before!==board()||!state.live||busy())return;
      const changed=['sheetsAt','ozonAt','marketAt','profile','exchangeEnabled','courierVersion','courierPoolEnabled','courierPoolVersion'].some(k=>before[k]!==next[k])
        ||next.courierPoolEnabled&&poolSnapshot(before)!==poolSnapshot(next);
      if(next.marketplaceJobs && next.courierPoolVersion!==before.courierPoolVersion){
        // A new PDF/job can arrive between two marketplace snapshots. Refresh both lists together.
        const caps=getCaps();
        const [jobs,docs,orders]=await Promise.all([
          readPages(page=>Api.listWarehouseJobs(page)),
          readPages(page=>Api.listDocuments(page)),
          caps.canSeeOrders?readPages(page=>Api.listOrders(page)):null
        ]);
        if(session!==Api.getSessionEpoch()||before!==board()||!state.live||busy())return;
        state.rawJobs=jobs;
        state.rawDocs=docs;
        if(orders)state.rawOrders=orders;
        state.orderDetailsCache={};
        if(window.AlmalyViews?.jobDetailCache){
          for(const id of Object.keys(next.marketplaceJobs))delete window.AlmalyViews.jobDetailCache[id];
        }
        rebuildViewModels();
      }
      if(before.exchangeEnabled&&!next.exchangeEnabled)window.clearExchange021?.();
      state.me.board=next;
      if(changed)renderAll();
    }catch(e){if(e.status===401 && session===Api.getSessionEpoch())openLoginScreen('Войдите снова')}
  },10000);
})();
