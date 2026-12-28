/* Regression for a hidden second Ozon filter. Synthetic board, no live requests. */
const {chromium,webkit}=require('playwright');
const assert=require('node:assert/strict'),fs=require('node:fs');
const read=f=>fs.readFileSync(f,'utf8');
(async()=>{
 const kind=process.env.WEBKIT?webkit:chromium;
 const b=await kind.launch(kind===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
 try{
 const page=await b.newPage({viewport:{width:1440,height:900},reducedMotion:'reduce'});
 page.setDefaultTimeout(3000);
 await page.clock.setFixedTime(new Date('2026-12-27T00:05:00Z'));
 const errors=[];
 page.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
 page.on('pageerror',e=>errors.push(String(e)));
 await page.route('**/*',r=>{
  const file=new URL(r.request().url()).pathname;
  if(file==='/')return r.fulfill({contentType:'text/html',body:'<html lang="ru"></html>'});
  if(/^\/company\/tiles037\/V[A-Z]+\d{6}\.webp$/.test(file))return r.fulfill({contentType:'image/webp',body:fs.readFileSync(file.replace('/company','unified'))});
  return r.abort();
 });
 await page.goto('http://127.0.0.1/');
 await page.setContent('<body data-tab="ozonFeed"><main class="main"><section class="pane active" id="pane-ozonFeed"></section></main><div id="modal" class="modal"><div id="modalBody" class="modal-card"></div></div></body>');
 for(const f of ['web/app.css','unified/shell.css','unified/sources.css','unified/order-cue.css','unified/order-drawer.css'])await page.addStyleTag({content:read(f)});
 await page.evaluate(()=>{
  const rows=Array.from({length:262},(_,i)=>({id:'i'+i,active:i<4,number:'OZ-'+i,channel:'Ozon',name:'Образец',delivery:true,
    address:'Адрес '.repeat(24),has_cb:i>2,cb:i>2?'ЦБ-'+i:'',driver:i>2?'Курьер':'',status:i<4?'delivering':'delivered',
    window:'00:00–00:00',items:[{art:'VHF600501',name:'Бетон Лайт 60×60',packs:4,kg:144,sqm:7.2}]}));
  Object.assign(rows[0],{window:'25.12.2026, 00:00 — 29.12.2026, 23:59',day:'2026-12-25'});
  Object.assign(rows[1],{day:'2026-12-30',items:[{art:'VHF612998',name:'Керамогранит '.repeat(16)+'60×120'}, {art:'VHF600501'}, {}, {}, {}]});
  Object.assign(rows[2],{day:'2026-12-24',warehouseState:'picking'});
  Object.assign(rows[3],{warehouseState:'shipped',crmOrderId:'ord'});
  window.state={orders:[{id:'ord',shipments:[]}],live:true,tab:'ozonFeed',me:{board:{rows,profile:'director',courierPoolEnabled:true}}};
  window.getCaps=()=>({tabs:['ozonFeed'],isLead:true});
  window.esc=s=>String(s??'');
  window.openWarehouseDispatch027=()=>{};
  window.mountExchange021=()=>{};
  window.closeModal=()=>document.getElementById('modal').classList.remove('show');
 });
 for(const f of ['order-cue','sources','order-drawer','delivery-badges'])await page.addScriptTag({content:read('unified/'+f+'.js')});
 await page.evaluate(()=>renderFeed020('ozonFeed'));
 const loc=s=>page.locator(s), mode=loc('[data-field=mode]');
 assert.equal(await mode.inputValue(),'active');
 assert.equal(await loc('.oc-tile').count(),4);
 assert.equal(await loc('.db28-strip').count(),0);
 assert.deepEqual(await loc('.s20-quick [data-scope] span').allTextContents(),['4','1','3','1','3']);
 for(const [scope,count] of Object.entries({today:1,other:1,nocb:3,free:3,active:4})){
   await loc('[data-scope='+scope+']').click();
   assert.equal(await mode.inputValue(),scope);
   assert.equal(await loc('.oc-tile').count(),count);
 }
 assert.equal(await loc('[data-id=i1] .oc-sample').getAttribute('data-format'),'60×120');
 assert.equal(await loc('[data-id=i1] .oc-sample img').count(),0);
 assert.equal(await loc('[data-id=i1] .oc-more').textContent(),'+4');
 assert.equal(await loc('[data-id=i1] .oc-sample').evaluate(el=>el.offsetWidth),44);
 assert.equal(await loc('[data-id=i1] .oc-product').evaluate(el=>el.offsetHeight<=39),true);
 assert.equal(await loc('.oc-tile .oc-missing').count(),6);
 assert.equal(await loc('[data-db28-assign]').count(),3);
 for(const [i,t] of ['Сегодня','Другая дата','Просрочен'].entries())
   assert.ok((await loc('[data-id=i'+i+'] .oc-when').innerText()).includes(t));
 assert.match(await loc('[data-id=i0] .oc-when').innerText(),/25–29.12/);
 assert.equal(await loc('.oc-tile').first().evaluate(el=>getComputedStyle(el,'::after').bottom),'12px');
 assert.equal(await mode.locator('[value=nocb]').count(),1);
 await mode.selectOption('nocb');assert.equal(await loc('.oc-tile').count(),3);
 await loc('[data-reset]').click();assert.equal(await loc('.oc-tile').count(),50);
 assert.equal(await loc('.db28-hide').count(),0);assert.match(await loc('.s20-page').innerText(),/262/);
 await mode.selectOption('active');assert.equal(await loc('.oc-tile').count(),4);
 assert.doesNotMatch(await loc('.s20-content').innerText(),/00:00–00:00/);
 assert.equal(await loc('.oc-tile img[src*="VHF600501"]').count(),3);
 await loc('[data-id=i3]').click();
 assert.doesNotMatch(await loc('#modalBody').innerText(),/На склад \(PDF\)|Передать на склад|Открыть в CRM/);
 assert.equal(await loc('#modalBody [data-warehouse-upload]').count(),0);
 await page.setViewportSize({width:390,height:844});
 assert.ok(await loc('#modalBody').evaluate(e=>e.scrollWidth<=e.clientWidth+1&&e.getBoundingClientRect().right<=innerWidth+1));
 if(process.env.SHOTS)await page.screenshot({path:process.env.SHOTS+'/detail-390.png'});
 await page.evaluate(()=>closeModal());
 await page.setViewportSize({width:1440,height:900});
 await mode.selectOption('all');
 for(const width of [1440,1280,390,360,320])for(const theme of ['light','dark']){
  await page.setViewportSize({width,height:844});
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);
  assert.ok(await loc('.s20-quick [data-scope]').evaluateAll(nodes=>nodes.length===5&&nodes.every(n=>n.offsetHeight>=40&&n.scrollWidth<=n.clientWidth+1&&n.getBoundingClientRect().right<=innerWidth+1)));
  assert.ok(await loc('[data-id=i0] .oc-when').evaluate(e=>e.scrollWidth<=e.clientWidth+1&&e.clientHeight<30));
  assert.ok(await loc('.oc-address strong').evaluateAll(nodes=>nodes.every(e=>e.clientHeight<40)));
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.ok(await loc('.oc-tile').evaluateAll(nodes=>nodes.every(n=>n.scrollWidth<=n.clientWidth+1&&n.offsetHeight<391)),String(width));
  assert.ok(await loc('.oc-tile img').first().evaluate(async e=>{await e.decode();return e.naturalWidth===112}));
  if(process.env.SHOTS)await page.screenshot({path:process.env.SHOTS+'/orders-'+width+'-'+theme+'.png'});
 }
 assert.deepEqual(errors,[]);console.log('OK',kind.name(),'262 rows, reset, delivery, responsive');
 }finally{await b.close()}
})()
