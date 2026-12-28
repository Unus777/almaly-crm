/* node tests/max_pool_gas.cjs — GAS entry points, no network/Google services. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const script = fs.readFileSync(path.resolve(__dirname, "../deploy/MaxPool.gs"), "utf8");
const root = "https://crm.example.test/api/integrations/max/";
const key = "test-key-not-real-".repeat(3);
const doc = {name:"ЦБ-5100.pdf",blob:{getBytes: () => Buffer.from("%PDF-test")}};
const number = "51000-0101-1", cb = "ЦБ-5100";

function setup() {
  const calls = [], legacy = [];
  const settings = {ALMALY_CRM_ORIGIN:"https://crm.example.test", ALMALY_CRM_MAX_KEY:key, ALMALY_CRM_POOL_ON:"1"};
  const cfg = {
    order: {status:"awaiting_packaging"}, built:{missing:[]},
    body:{ok:true, outcome:"stored", attached:true, pooled:true, warehouse_linked:true},
    http:200, dry:false,
  };
  const ctx = vm.createContext({
    MB_prop_: k => settings[k] || "", MB_dry_: () => cfg.dry,
    MB_srcOf_: o => o.src || "ozon_almaly",
    MB_k_: (src,id) => src === "ozon_almaly" ? id : src + ":" + id,
    MB_rowsMap_: () => {legacy.push(["rows"]);return {...cfg.rows};},
    MB_cbSame_: (a,b) => a && b && a.replace(/^УУ/,"") === b.replace(/^УУ/,""),
    MB_get_: (src,posting) => ({...cfg.order,posting_number:posting}),
    MB_buildRow_: () => cfg.built, MB_isPickup_: p => !!p.pickup,
    MB_deliver_: (...args) => { legacy.push(["deliver",...args]); return {ok:true,text:"old"}; },
    MB_changeCb_: (...args) => { legacy.push(["change",...args]); return "old"; },
    MB_findByCb_: (...args) => { legacy.push(["find",...args]); return null; },
    MB_parseCb_: () => cfg.parsed || {items:[{offer:"SKU",qty:2}]},
    MB_verify_: () => ({ok:false}), MB_cbFromText_: () => cfg.cbs || [cb],
    Utilities: { base64Encode: b => Buffer.from(b).toString("base64") },
    UrlFetchApp: {fetch(url, opts) {
      calls.push({url, opts});
      if(cfg.throw) throw new Error("transport exposed " + key);
      const data = opts.payload ? JSON.parse(opts.payload) : {};
      const response = {order_number:data.order_number,channel:data.source==="ym_remi"?"Яндекс Маркет":"Ozon",...cfg.body};
      return {getResponseCode:()=>cfg.http,getContentText:()=>cfg.malformed?"not json":JSON.stringify(response)};
    }},
  });
  vm.runInContext(script,ctx);
  const o = {src:"ozon_almaly",cb,items:[{offer:"SKU",qty:1}]};
  const st = {orders:{[number]:o},chg:{[cb]:{}},rets:{},cx:{}};
  const send = () => ctx.MB_poolDeliver_(number,cb,doc,o);
  const change = (who=null) => ctx.MB_poolChange_(st,{posting:number,o},cb,"PDF","mid",who,doc.blob,doc.name);
  return {ctx,settings,cfg,calls,legacy,o,st,send,change};
}

function checkCall(call, action, method) {
  assert.equal(call.url,root+action);
  assert.equal(call.opts.method.toLowerCase(),method);
  assert.equal(call.opts.headers.Authorization,"Bearer "+key);
  assert.equal(call.opts.followRedirects,false);
  assert.notEqual(call.opts.validateHttpsCertificates,false);
  assert.equal(call.opts.muteHttpExceptions,true);
}
{
  const {ctx,calls,settings,legacy} = setup();
  settings.ALMALY_CRM_POOL_ON = "0";
  ctx.maxPoolCheck();
  assert.equal(calls.length,1);
  checkCall(calls[0],"status","get");
  assert.equal(calls[0].opts.payload,undefined);
  assert.equal(legacy.length,0);
}
for (const [src,posting] of [["ozon_almaly",number],["ym_remi","YM-51001"]]) {
  const {ctx,calls,o,legacy} = setup();
  o.src=src;
  const result=ctx.MB_poolDeliver_(posting,cb,doc,o);
  assert.equal(result.ok,true);
  assert.match(result.text,/склад|сборк/i);
  assert.doesNotMatch(result.text,/Рашад|Михаил|^✅/);
  assert.equal(o.crmPool,true);
  assert.equal(calls.length,1);
  checkCall(calls[0],"documents","post");
  const p=JSON.parse(calls[0].opts.payload);
  assert.equal(p.source,src);
  assert.equal(p.order_number,posting);
  assert.equal(p.cb_number,cb);
  assert.equal(p.file_name,doc.name);
  assert.equal(p.pdf_base64,doc.blob.getBytes().toString("base64"));
  assert.ok(!p.replace);
  assert.ok(!calls[0].opts.payload.includes(key));
  assert.equal(legacy.length,0);
}
{
  const {ctx,cfg,settings,send,o,change,st,legacy,calls} = setup();
  assert.equal(ctx.MB_poolFind_(st,cb),null);
  cfg.body={ok:true,outcome:"pending",attached:false,pooled:false,warehouse_linked:false};
  const pending=send();
  assert.equal(pending.ok,true);
  assert.match(pending.text,/жд|ожида|появ/i);
  o.done=true;
  assert.equal(ctx.MB_poolFind_(st,"УУЦБ-5100").posting,number);
  o.cb="ЦБ-5201"; // The original handler sets this before calling MB_poolDeliver_.
  assert.equal(ctx.MB_poolDeliver_(number,o.cb,doc,o).ok,false);
  assert.equal(o.cb,cb);
  st.orders.second={cb,done:true};
  assert.equal(ctx.MB_poolFind_(st,cb).ambiguous.length,2);
  delete st.orders.second;
  assert.match(change({posting:"other"}),/заказ/i);
  assert.equal(calls.length,1);
  cfg.body={ok:true,outcome:"replaced",attached:true,warehouse_linked:true,pooled:true};
  assert.match(change(),/склад|обнов|сборк/i);
  assert.equal(JSON.parse(calls[1].opts.payload).replace,true);
  assert.equal(o.cbItems[0].qty,2);
  assert.equal(st.chg[cb],undefined);
  settings.ALMALY_CRM_POOL_ON="0";
  assert.equal(ctx.MB_poolFind_(st,cb).posting,number);
  assert.match(change(),/CRM/);
  assert.equal(calls.length,2);
  assert.equal(legacy.length,0);
}
for (const fields of [{http:409},{http:422},{http:429},{http:503},{http:307},{throw:true},{malformed:true},
                      {body:{ok:true,order_number:"other"}},{body:{ok:false}}]) {
  const {cfg,send,o,settings,legacy}=setup();
  Object.assign(cfg,fields);
  if(fields.http===409 || fields.http===422) assert.equal(send().ok,false);
  else assert.throws(send,e => !String(e).includes(key) && /CRM/.test(String(e)));
  assert.notEqual(o.crmPool,true);
  settings.ALMALY_CRM_POOL_ON="0";
  assert.equal(send().ok,false);
  assert.equal(legacy.length,0);
}
for (const fields of [{dry:true},{order:{pickup:true}},{order:{status:"cancelled"}},
                      {order:{status:"delivered"}},{built:{excluded:true,missing:[]}}]) {
  const {cfg,send,calls,legacy,o} = setup();
  Object.assign(cfg,fields);
  const res=send();
  if(fields.order?.pickup) assert.equal(res.hold,true);
  assert.notEqual(o.crmPool,true);
  assert.equal(calls.length,0);
  assert.equal(legacy.length,0);
}
for (const origin of ["", "http://crm.example.test", "https://crm.example.test/path"]) {
  const {send,settings,calls,legacy}=setup();
  settings.ALMALY_CRM_ORIGIN=origin;
  assert.throws(send,/адрес сервера/);
  assert.equal(calls.length+legacy.length,0);
}
{
  const {send,settings,calls,legacy}=setup();
  settings.ALMALY_CRM_MAX_KEY="";
  assert.throws(send,/CRM/);
  assert.equal(calls.length+legacy.length,0);
}
{
  const {ctx,settings,st,send,change,calls,legacy,o}=setup();
  settings.ALMALY_CRM_POOL_ON="0";
  ctx.MB_poolFind_(st,cb);
  assert.equal(send().text,"old");
  assert.equal(change(),"old");
  settings.ALMALY_CRM_POOL_ON="1";
  o.src="ozon_remi";
  assert.equal(send().text,"old");
  assert.deepEqual(legacy.map(x=>x[0]),["find","deliver","change","deliver"]);
  assert.equal(calls.length,0);
}
{
  const {ctx,settings,cfg,o,send,change,calls,legacy}=setup();
  assert.equal(ctx.MB_poolOwn_(o),true);
  assert.equal(ctx.MB_poolOwn_({src:"ozon_remi"}),false);
  assert.equal(ctx.MB_poolOwn_({done:true}),false);
  assert.match(change({posting:"other"}),/заказ/);
  cfg.built.missing=["стоимость доставки (delivery_price)","телефон","адрес"];
  assert.equal(send().ok,false);
  cfg.built.missing.pop();
  cfg.throw=true;
  assert.throws(send,/CRM/);
  assert.equal(o.crmPending,true);
  cfg.throw=false;
  cfg.order.status="cancelled";
  assert.equal(send().ok,false);
  assert.equal(calls.length,1);
  settings.ALMALY_CRM_POOL_ON="0";
  assert.equal(ctx.MB_poolOwn_(o),true);
  assert.equal(ctx.MB_poolOwn_({}),false);
  assert.equal(legacy.length,0);
}
{
  const {ctx,st,calls,legacy,cfg,o,change}=setup();
  o.crmPool=true;
  o.done=true;
  assert.equal(ctx.MB_poolOwn_(o),true);
  cfg.body={ok:true,outcome:"recorded",event:"cancelled"};
  const cx={posting_number:number}, old={posting_number:"other"};
  const watch=(xs=[cx])=>ctx.MB_poolWatch_(st,o.src,xs,false);
  assert.equal(watch().list.length,1);
  assert.equal(watch().list.length,1);
  assert.equal(legacy.length,0);
  checkCall(calls[0],"events","post");
  assert.deepEqual(JSON.parse(calls[0].opts.payload),{
    order_number:number,source:o.src,event:"cancelled",event_id:o.src+":"+number+":cancelled"
  });
  assert.match(change(),/статус/);
  cfg.rows={[number]:{status:"Новый"},other:{status:"Новый"}};
  const mixed=watch([cx,old]);
  assert.equal(mixed.rows[number],undefined);
  assert.equal(mixed.rows.other.status,"Новый");
  assert.equal(mixed.list.length,2);
  assert.equal(legacy.length,1);
  assert.equal(calls.length,1);
}
for(const bad of [{http:409},{http:500},{throw:true},{body:{ok:true,event:"returned",outcome:"recorded"}}]){
  const {ctx,st,calls,legacy,cfg,o,settings}=setup();
  o.crmPending=true;
  const watch=()=>ctx.MB_poolWatch_(st,o.src,[{posting_number:number}],false);
  settings.ALMALY_CRM_POOL_ON="0";
  assert.equal(watch().list.length,0);
  settings.ALMALY_CRM_POOL_ON="1";
  cfg.dry=true;
  watch();
  assert.equal(calls.length,0);
  cfg.dry=false;
  Object.assign(cfg,bad);
  assert.equal(watch().list.length,0);
  assert.equal(o.crmEvent,undefined);
  Object.assign(cfg,{throw:false,http:200,body:{ok:true,outcome:"pending",event:"cancelled"}});
  assert.equal(watch().list.length,1);
  assert.equal(calls.length,2);
  assert.equal(calls[0].opts.payload,calls[1].opts.payload);
  assert.equal(legacy.length,0);
}
{
  const {ctx,st,calls,legacy,cfg}=setup();
  const posting="YM-1234",src="ym_remi";
  st.orders[posting]={src,crmPool:true};
  const watch=(...ids)=>{
    const records=ids.map(id=>({key:src+":ym:1234:"+id,posting}));
    records.errors=["upstream"];
    return ctx.MB_poolWatch_(st,src,records,true).list;
  };
  watch("PROCESSING:0");
  assert.equal(calls.length,0);
  cfg.body={ok:true,outcome:"recorded",event:"partially_returned"};
  assert.equal(watch("PARTIALLY_RETURNED").errors[0],"upstream");
  cfg.body.event="returned";
  assert.equal(watch("RETURNED:0","RETURNED:1").length,2);
  watch("PARTIALLY_RETURNED");
  assert.deepEqual(calls.map(x=>JSON.parse(x.opts.payload).event),["partially_returned","returned"]);
  assert.equal(legacy.length,0);
}
{
  const {ctx,st,calls,legacy,cfg,o}=setup();
  o.crmPool=true;
  const watch=()=>ctx.MB_poolWatch_(st,o.src,[{posting:number,key:"rfbs:12",reason:"Заявка на возврат"}],true);
  cfg.order.status="delivered";
  assert.equal(watch().list.length,1);
  assert.equal(calls.length,0);
  cfg.order.status="returned";
  cfg.body={ok:true,outcome:"recorded",event:"returned"};
  watch();
  assert.equal(calls.length,0);
  o.crmRecheckAt=Date.now()-1;
  watch();
  assert.equal(calls.length,1);
  assert.equal(legacy.length,0);
}
{
  const {cfg,o,calls,legacy,change}=setup();
  o.crmPool=true;
  cfg.cbs=["ЦБ-5101"];
  assert.match(change(),/номер/);
  assert.equal(calls.length+legacy.length,0);
}
console.log("MaxPool GAS — OK");
