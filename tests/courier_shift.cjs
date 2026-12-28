'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
require('../unified/order-cue.js');
require('../unified/courier-shift.js');
const {build,view,point,routeUrl,phone,totals,dateInMoscow}=globalThis.CourierShift;
const day='2026-12-31';
const row=(id,data={})=>({id,number:id,active:true,delivery:true,channel:'Дилеры',day,
  address:'Один дом',status:'Новый',pt:[37.61,55.75],...data});
const shift=(rows,opts={})=>build({rows,day,userId:'me',...opts});
const ids=items=>items.map(r=>r.id);
const cases=[
  row('a',{day:'2026-12-30',trip024:{cash:'5200'}}),
  row('b',{pt:[38,55.75],day:'2027-01-01',channel:'Ozon'}),
  row('c-R1',{pt:[37.65,55.75],courier026:{stage:'arrived'}}),
  row('d',{day:'',pt:null}),
  row('e',{active:false,status:'Отменён'}),
  row('g',{courier026:{stage:'delivered'}}),
  row('f',{active:false,status:'Доставлен',trip024:{closedAt:'31.12.2026 10:50'}})
];
test('today includes overdue and undated stops, map excludes history, even while delivery sync is pending',()=>{
  const s=shift(cases);
  assert.deepEqual(ids(view(s,'today').list),['a','c-R1','d']);
  assert.deepEqual(ids(view(s,'all').list),['a','c-R1','b','d']);
  assert.deepEqual(ids(view(s,'all').pins),['a','c-R1','b']);
  assert.deepEqual(ids(view(s,'history').list).sort(),['e','f','g']);
  assert.equal(view(s,'history').pins.length,0);
  assert.deepEqual(ids(view(s,'history',{stage:'cancelled'}).list),['e']);
  assert.deepEqual(ids(view(s,'history',{stage:'delivered'}).list).sort(),['f','g']);
  assert.equal(view(shift([cases[5]]),'today').list.length,0);
  assert.equal(view(shift([]),'all').list.length,0);
});
test('numbers from the full route survive date, status, store, cash and return filters',()=>{
  const s=shift(cases);
  const a=view(s,'all',{day:'tomorrow',source:'Ozon'});
  assert.equal(a.list[0].stop,3);
  assert.deepEqual(ids(a.pins),['b']);
  assert.equal(routeUrl(a.pins),'https://yandex.ru/maps/?rtext=~55.75,38&rtt=auto');
  assert.deepEqual(ids(view(s,'all',{kind:'cash'}).list),['a']);
  assert.deepEqual(ids(view(s,'all',{kind:'return',stage:'arrived'}).list),['c-R1']);
  assert.equal(view(s,'all',{day:'tomorrow',kind:'return'}).list.length,0);
  assert.equal(routeUrl(view(s,'all',{day:'none'}).list),'');
  assert.deepEqual(ids(view(shift(cases,{origin:[38,55.74]}),'all').list),['b','c-R1','a','d']);
  assert.equal(dateInMoscow(new Date('2026-12-31T21:15:00Z')),'2027-01-01');
});
test('multi-day Ozon window is still current, invalid deadline stays undated',()=>{
  const s=shift([row('a',{day:'2026-12-29',window:'29.12.2026 10:00 — 02.01.2027 20:00'}),
    row('b',{day:'2027-02-31'}),row('c',{day:'2026-12-29',window:'29.12.2026 — 30.12.2026'})]);
  assert.deepEqual(ids(view(s,'today',{day:'past'}).list),['c']);
  assert.deepEqual(ids(view(s,'today',{day:'none'}).list),['b']);
  assert.deepEqual(ids(view(s,'today',{day:'today'}).list),['a']);
});
test('search handles padded invoice, words, formatted Russian phones, and foreman',()=>{
  const s=shift([row('a',{phone:'+7 (999) 000 11 22',cb:'УУЦБ-0000081',trip024:{foreman:'8 999 333 22 11'}}),row('b',{cb:'ЦБ-02',address:'Дом 81'})]);
  for(const q of ['ууцб 81','цб-81','89990001122','79993332211','Один 81 333']){
    assert.deepEqual(ids(view(s,'all',{q}).list),['a'],q);
  }
  assert.equal(view(s,'all',{q:'112281'}).list.length,0);
  assert.equal(phone('8 999 333-22-11'),'+79993332211');
  assert.equal(phone('javascript:1'),'');
});
test('duplicates collapse only on actual keys, own split shipments stay accessible',()=>{
  const sh=(id,by='me')=>({id,order_id:'o',courier_id:by,method:'courier',recipient:'Тест',address:'Один дом',state:'planned'});
  const data=shift([row('a',{crmShipmentId:'s1'}),row('a'),row('a2'),row('shop',{fbs:true}),
    row('portal',{channel:'Заявки'}),row('no',{delivery:false})],
    {shipments:[sh('s1'),sh('s2'),sh('s2'),sh('foreign','other'),sh('unassigned',null)]});
  assert.deepEqual(ids(data.active),['a','a2','native-s2']);
  assert.equal(data.active[0].nativeId,'s1');
  assert.deepEqual(data.active.map(r=>r.stop),[1,2,3]);
  assert.equal(data.active[2].nativeId,'s2');
});
test('coordinates are validated without treating zero or empty pairs as a customer',()=>{
  for(const x of [undefined,['',''],[null,55],[37,null],[false,1],[0,0],[12,105],[190,55],[Infinity,0],'1,2'])assert.equal(point(x),null);
  assert.deepEqual(point(['37.5','55.7']),[37.5,55.7]);
  assert.deepEqual(point([0,31]),[0,31]);
});
test('no fabricated total if one invoice or rate missing, collected cash excluded',()=>{
  const arr=[row('a',{trip024:{pay:'1200',cash:'3000'}}),row('b',{trip024:{cash:'400',cashDone:'да'}})];
  const s=shift(arr,{cargo:r=>r.id==='a'?{kg:1580,sqm:30}:{kg:0,sqm:10}});
  const t=totals(s.active);
  assert.equal(t.kg,null);
  assert.deepEqual(t.missing,{kg:1,sqm:0});
  assert.equal(t.knownKg,1580);
  assert.equal(t.heavy,true);
  assert.equal(t.sqm,40);
  assert.equal(t.pay,null);
  assert.equal(t.cash,3000);
  assert.equal(totals(s.active.slice(0,1)).pay,1200);
});
test('courier pool uses separate previews and never inflates the driver route, history or shift',()=>{
  const preview=(id,scope,data={})=>row(id,{pool:{scope,ownerName:scope==='other'?'Михаил':null,canClaim:scope==='free',version:3},
    weight:1500,phone:'9999999999',name:'Private',doc:{name:'1.pdf'},trip024:{pay:700,cash:800},
    courier026:{stage:'assigned',actions:['depart']},...data});
  const s=shift([preview('free','free'),preview('other','other',{day:'2027-01-01'}),preview('closed','other',{active:false}),
    preview('bad','unexpected'),row('a',{trip024:{pay:100}}),row('b',{pool:{scope:'mine'},pt:[38,56]})],
    {courierPoolEnabled:true,cargo:()=>({kg:33,sqm:2})});
  assert.deepEqual(ids(s.active),['a','b']);
  assert.deepEqual(ids(view(s,'today').list),['a','b']);
  assert.deepEqual(ids(view(s,'all',{},'free').list),['free']);
  assert.deepEqual(ids(view(s,'today',{},'all').list),['a','b','free']);
  const all=view(s,'all',{},'all');
  assert.deepEqual(ids(all.list),['a','b','free','other']);
  assert.deepEqual(ids(all.route),['a','b']);
  assert.equal(routeUrl(all.pins),routeUrl(s.active));
  assert.equal(totals(all.list).kg,66);
  assert.equal(totals(all.list).cash,0);
  assert.deepEqual(ids(view(s,'history',{},'all').list),[]);
  assert.deepEqual(ids(view(s,'all',{q:'Михаил'},'all').list),['other']);
  assert.deepEqual(ids(view(s,'all',{q:'9999999999'},'all').list),[]);
  for(const item of all.list.slice(2)){
    assert.equal(item.load.kg,1500);
    for(const k of ['name','phone','trip024','doc','courier026','stop'])assert.ok(!item[k]);
  }
  assert.equal(view(shift([preview('f','free')]),'all',{},'all').list.length,0);
});
test('packing allows collection, departure requires shipment and current ownership',()=>{
  const {warehouse,canDepart}=CourierShift;
  for(const scope of ['free','other','mine']){
    for(const warehouseState of ['new','accepted','picking','packed','shipped','issue']){
      const r={warehouseState,pool:{scope},courier026:{assembly:'shipped'}};
      assert.equal(warehouse(r),warehouseState);
      assert.equal(canDepart(r),scope==='mine'&&warehouseState==='shipped');
    }
  }
  assert.equal(canDepart({pool:{scope:'mine'},courier026:{assembly:'shipped'}}),false);
  assert.equal(canDepart({courier026:{assembly:'packed'}}),true);
});
