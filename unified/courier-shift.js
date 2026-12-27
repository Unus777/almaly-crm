// Pure projection of the signed-in courier's two scoped feeds. No writes or saved locations.
(() => {
  'use strict';
  const dateInMoscow=(now=new Date())=>now.toLocaleDateString('sv-SE',{timeZone:'Europe/Moscow'});
  const amount=v=>{
    const n=Number(String(v??'').replace(/[\s₽]/g,'').replace(',','.'));
    return Number.isFinite(n)&&n>0?n:0;
  };
  function point(pt){
    if(!Array.isArray(pt)||pt.length!==2||pt.some(v=>!['number','string'].includes(typeof v)||!String(v).trim()))return null;
    const [x,y]=pt.map(Number);
    return Math.abs(x)<=180&&Math.abs(y)<=90&&(x||y)?[x,y]:null;
  }
  function phone(raw){
    const digits=String(raw||'').replace(/\D/g,'');
    if(!/^\d{10,15}$/.test(digits))return '';
    return '+'+(digits.length===10?'7'+digits:digits.replace(/^8(?=\d{10}$)/,'7'));
  }
  const mine=r=>!r.pool||r.pool.scope==='mine';
  const warehouse=r=>r.warehouseState||r.courier026?.warehouseState||(r.pool?null:r.courier026?.assembly);
  const canDepart=r=>mine(r)&&(!(r.pool||r.warehouseState||r.courier026?.warehouseState)||warehouse(r)==='shipped');
  function routeUrl(rows){
    const points=rows.filter(r=>r.pt&&mine(r)).map(({pt:[x,y]})=>y+','+x);
    return points.length?'https://yandex.ru/maps/?rtext=~'+points.join('~')+'&rtt=auto':'';
  }
  function distance([x,y],[a,b]){
    const rad=Math.PI/180;
    return Math.sin((b-y)*rad/2)**2 + Math.cos(y*rad)*Math.cos(b*rad)*Math.sin((a-x)*rad/2)**2;
  }
  function order(rows,origin){
    const left=rows.filter(r=>r.pt), result=[];
    let from=point(origin)||left[0]?.pt;
    // Keep ties in the original order, including two independent visits to one address.
    while(left.length){
      let next=0;
      for(let i=1;i<left.length;i++)if(distance(from,left[i].pt)<distance(from,left[next].pt))next=i;
      const [r]=left.splice(next,1);
      result.push(r);
      from=r.pt;
    }
    return result.concat(rows.filter(r=>!r.pt)).map((r,i)=>({...r,stop:i+1}));
  }
  function closingDate(v){
    const text=String(v||'');
    const m=/\b(\d\d)\.(\d\d)\.(\d{4})\b/.exec(text);
    return m?[m[3],m[2],m[1]].join('-'):text.match(/^\d{4}-\d\d-\d\d/)?.[0]||'';
  }
  function stageOf(r,info){
    const srcStatus=String(r.rawStatus||r.sourceStatus||'').trim();
    if(/^(отмен[её]н|отмена|cancelled|cancel|failed|возвращ[её]н|возврат|returned)$/i.test(r.status)||/^(отмен[её]н|отмена|cancelled|cancel|failed|возвращ[её]н|возврат|returned)$/i.test(srcStatus))return 'cancelled';
    if(r.status==='partial')return 'partial';
    if(String(r.ozonStatus||'').toLowerCase()==='cancelled'&&!r.early&&r.delivery)return 'cancelled';
    if(!r.active||r.courierDelivered||r.courier026?.stage==='delivered'||String(r.ozonStatus||'').toLowerCase()==='delivered'&&!r.early||/^(доставлен|вруч[её]н.*|заверш[её]н|delivered|done|closed)$/i.test(r.status)||/^(доставлен|вруч[её]н.*|заверш[её]н|delivered|done|closed)$/i.test(srcStatus))return 'delivered';
    if(['assigned','accepted','agreed','departed','arrived'].includes(r.courier026?.stage))return r.courier026.stage;
    if(info.onSite||r.status==='На месте')return 'arrived';
    if(info.travel||/^(в пути|in_transit|delivering)$/i.test(r.status))return 'departed';
    if(info.agreed||r.status==='Согласован')return 'agreed';
    return info.ack?'accepted':'assigned';
  }
  function nativeRow(s,o){
    return {id:'native-'+s.id,native:true,nativeId:s.id,channel:o?.channel||'CRM',
      number:o?.number||s.number_1c||'Рейс CRM',cb:s.number_1c,phone:s.phone,name:s.recipient,
      day:s.scheduled_on,window:s.delivery_window,address:s.address,pt:[s.lng,s.lat],packs:s.packs_text,
      status:s.state,active:!['cancelled','partial','delivered','failed'].includes(s.state),
      trip024:{pay:s.payout_rub,closedAt:s.delivered_at,instruction:s.comment}};
  }
  function build({rows=[],shipments=[],orders=[],userId,origin,day=dateInMoscow(),cargo=()=>({}),courierPoolEnabled=false}){
    const owned=new Map(shipments.filter(s=>userId&&s.courier_id===userId&&s.id).map(s=>[s.id,s]));
    const linked=new Map(orders.map(o=>[o.id,o]));
    const seen=new Set(), active=[], history=[], previews=[];
    const next=new Date(day+'T12:00:00Z');
    next.setUTCDate(next.getUTCDate()+1);
    const tomorrow=next.toISOString().slice(0,10);
    function add(r,o,nativeId){
      const trip=r.trip024||{},stage=stageOf(r,trip);
      const closed=['delivered','cancelled','partial'].includes(stage);
      const closedOn=closingDate(trip.closedAt||r.courier026?.deliveredAt);
      const closedAtText=String(trip.closedAt||r.courier026?.deliveredAt||'');
      const scheduled=orderCue.validDay(r.day)?r.day:'';
      const date=(closed&&closedOn)||scheduled;
      const late=closed?date<day:orderCue.late(scheduled,r.window,day);
      const when=!date?'none':late?'past':date<=day?'today':date===tomorrow?'tomorrow':'later';
      const source=r.shop||r.channel||'Доставка';
      const cash=amount(trip.cash);
      const load=mine(r)?cargo(r,o):{};
      if(!load.kg&&amount(r.weight)){
        load.kg=amount(r.weight);
        load.text=[load.text,load.kg.toLocaleString('ru-RU')+' кг'].filter(Boolean).join(' · ');
      }
      const item={...r,day:scheduled,pt:point(r.pt),nativeId,source,stage,when,closedOn,closedAtText,closed,
        late:!closed&&when==='past',load,cash,collect:trip.cashDone?0:cash,
        isReturn:/-R\d*$/i.test(r.number)||Boolean(trip.returnNote||amount(trip.returnPrice)),
        pay:amount(trip.pay)||null};
      if(!mine(r)){if(!closed)previews.push(item);return}
      (closed?history:active).push(item);
    }
    for(const r of rows){
      if(!r.id||seen.has(r.id)||!r.delivery||r.fbs||r.channel==='Заявки')continue;
      seen.add(r.id);
      if(!mine(r)){
        if(!courierPoolEnabled||!['free','other'].includes(r.pool.scope))continue;
        // A preview never inherits contacts, actions, documents or money from a previous owner.
        const {id,number,cb,channel,day,window,pt,address,weight,warehouseState,pool,active=true,status}=r;
        add({id,number,cb,channel,day,window,pt,address,weight,warehouseState,pool,active,status});
        continue;
      }
      // The server provides this UUID only for an exact, confirmed link. Never merge by address or number.
      const native=owned.get(r.crmShipmentId);
      if(native)owned.delete(native.id);
      add(r,linked.get(native?.order_id||r.crmOrderId),native?.id);
    }
    for(const s of owned.values()){
      const o=linked.get(s.order_id);
      add(nativeRow(s,o),o,s.id);
    }
    history.sort((a,b)=>(b.closedOn||b.day||'').localeCompare(a.closedOn||a.day||''));
    const sorted=order(active,origin);
    const today=r=>!r.day||r.day<=day;
    return {active:sorted,today:sorted.filter(today),history,courierPoolEnabled,previews,previewsToday:previews.filter(today),
      delivered:history.filter(r=>r.stage==='delivered'&&r.closedOn===day)};
  }
  const clean=v=>String(v||'').normalize('NFKC').toLowerCase().replace(/ё/g,'е').replace(/[^а-яa-z0-9]+/g,' ').trim();
  function matcher(q){
    const words=clean(q).split(' '),wanted=words.join('').replace(/^((?:уу?)?цб)0+(?=\d)/,'$1');
    return r=>{
      if(!wanted)return !String(q||'').trim();
      const f=r.trip024||{};
      const digits=wanted.replace(/^[78](?=\d{10}$)/,'');
      if(/^\d+$/.test(digits)&&[r.phone,f.foreman].some(p=>String(p||'').replace(/\D/g,'').includes(digits)))return true;
      const values=[r.number,r.cb,r.address,r.name,r.person,r.source,r.phone,r.pool?.ownerName,f.foreman,f.ext,r.packs,r.courier026?.note,f.driverNote,
        ...(r.items||[]).flatMap(i=>[i.name,i.art,i.sku,i.offer])].map(v=>clean(v).replaceAll(' ','').replace(/цб0+(?=\d)/g,'цб'));
      if(/^(?:уу?)?цб\d+$/.test(wanted))return values[1].includes(wanted);
      return values.some(v=>v.includes(wanted))||(!/^\d+$/.test(wanted)&&words.every(w=>values.some(v=>v.includes(w))));
    };
  }
  const keys=['day','stage','source','kind'];
  function matches(r,k,v){
    if(!v)return true;
    if(k==='kind')return v==='cash'?r.cash>0:r.isReturn;
    if(k==='stage'&&v==='waiting')return ['assigned','accepted'].includes(r.stage);
    return r[k==='day'?'when':k]===v;
  }
  function view(shift,scope,filters={},owner='mine'){
    const own=scope==='history'?shift.history:scope==='today'?shift.today:shift.active;
    const shared=scope==='history'?[]:scope==='today'?shift.previewsToday:shift.previews;
    const free=shared.filter(r=>r.pool.scope==='free');
    const counts={mine:own.length,free:free.length,all:own.length+shared.length};
    const base=scope==='history'||!shift.courierPoolEnabled?own:owner==='free'?free:owner==='all'?own.concat(shared):own;
    const found=filters.q?base.filter(matcher(filters.q)):base;
    const pass=(r,except)=>keys.every(k=>except===k||matches(r,k,filters[k]));
    const list=found.filter(r=>pass(r));
    const pins=scope==='history'?[]:list.filter(r=>r.pt);
    return {base,list,pins,route:pins.filter(mine),counts,
      count:(k,v)=>found.filter(r=>pass(r,k)&&matches(r,k,v)).length};
  }
  function totals(list){
    list=list.filter(mine);
    const sum=fn=>list.reduce((n,r)=>n+(fn(r)||0),0);
    const exact=fn=>list.length&&list.every(r=>fn(r)>0)?sum(fn):null;
    const knownKg=sum(r=>r.load.kg),knownSqm=sum(r=>r.load.sqm);
    const missing={kg:list.filter(r=>!r.load.kg).length,sqm:list.filter(r=>!r.load.sqm).length};
    return {kg:exact(r=>r.load.kg),sqm:exact(r=>r.load.sqm),cash:sum(r=>r.collect),
      knownKg,knownSqm,missing,pay:exact(r=>r.pay),heavy:knownKg>1500};
  }
  globalThis.CourierShift={build,view,point,routeUrl,phone,totals,dateInMoscow,mine,warehouse,canDepart};
})();
