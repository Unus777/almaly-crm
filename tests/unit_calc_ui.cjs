// Run from the published Unit Calc checkout or pass "live" for Pages.
// Only requests to the matching static site are allowed. Each tab uses a clean browser context.
const {chromium}=require("playwright"),assert=require("node:assert/strict"),path=require('node:path');
const publicBuild=process.argv.includes('live'), base="https://unus777.github.io/ozon-unit-calc/";
const errors=[],attempts=[];
(async()=>{
const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
try{
for(const mode of ['owner','phone','new','dealer','classic','previous']){
 const phone=mode==='phone', macUA='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36';
 const page=await browser.newPage({serviceWorkers:"block",userAgent:phone?'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1':macUA,reducedMotion:mode==='new'?'no-preference':'reduce',viewport:phone?{width:390,height:844}:{width:1400,height:840}});
 page.setDefaultTimeout(5000);
 page.on('pageerror',err=>errors.push(err.stack.slice(0,320)));
 await page.route('**/*',r=>{
   const url=r.request().url();
   if(!url.startsWith(base)||r.request().method()!=='GET'){
     attempts.push(new URL(url).hostname);
     return r.abort();
   }
   let f=url.slice(base.length).split('?')[0].split('#')[0]||'index.html';
   if(publicBuild) return r.continue();
   if (f.includes('..') || f.startsWith('/')) return r.abort();
   return r.fulfill({path:path.resolve(f.endsWith('/')?f+'index.html':f)});
 });
 const click=selector=>page.locator(selector).first().click();
 await page.goto(base+(mode==='previous'?'crm/':mode==='dealer'?'#dealer='+'a'.repeat(30):mode==='classic'?'?classic=1':'') ,{timeout:35000});
 await page.waitForSelector('#unitIntro',{state:'detached'});
 if(mode==='previous'){
    await page.waitForSelector('dialog.unit-menu[open]');
    assert.equal(await page.locator('#demoRole').count(),0);
    assert.equal(await page.locator('.unit-menu a[data-cabinet=journal]').getAttribute('rel'),'noopener noreferrer');
 } else if(mode==='dealer'){
    assert.equal(await page.locator('body').getAttribute('data-view'),'dealers');
    assert.equal(await page.locator('[data-cabinet],.unit-links').count(),0);
    assert.equal(await page.evaluate(()=>location.hash),'');
    await page.evaluate(()=>setView('ledger'));
    assert.equal(await page.locator('body').getAttribute('data-view'),'dealers');
 } else if(mode==='classic'){
   assert.equal(await page.locator('.unit-links').count(),0);
   assert(await page.isVisible('#keys'));
 } else if(mode==='new'){
    assert(await page.isVisible('#unitWelcome'));
    assert(await page.isVisible('.unit-setup')); await click('.unit-setup summary'); assert(await page.isVisible('#keysForm')); await click('.unit-setup summary');
    assert.equal(await page.locator('#unitWelcome a').getAttribute('href'),'http://127.0.0.1:8820/#dash');
    assert.equal(await page.locator('[data-owner-panel]:visible').count(),0);
 } else {
   await page.evaluate(()=>{
     // Only browser fixture data is used. No order loading or outbound requests.
     for (const k of ['dlv_admin','ozon_cid','ozon_key'])store.set(k,'fixture');
     $('app').hidden=false; $('keys').hidden=true;
     $('ltSub').textContent='Сегодня';
     const item=(num,customer,status)=>({posting_number:num,order_number:'ord-'+num,customer:{name:customer,address:{city:'Москва'}},products:[{offer_id:'tile',name:'Керамогранит',quantity:1,price:'4800'}],status, in_process_at:new Date().toISOString(),delivery_method:{name:'Курьер'}});
     ORDERS=[item('YM-7777','Клиент 1','awaiting_deliver'),item('300-111-1','Клиент 2','delivered'),item('300-111-2','Клиент 3','cancelled')];
     DROWS=[{posting:'DL-0001',recipient:'Тестовый покупатель',address:'Москва',phone:'+7 (000) 111-22-33',cb:'ЦБ-001',status:'Новый',comment:''}];
     DELIV={'DL-0001':DROWS[0]};DL_LOADED=true;
     unitRefresh();drawOrders();
   });
   const nav=async sel=>{
     if(phone)await click('[data-unit-menu]');
     await click((phone?'dialog.unit-menu ':'aside ')+sel);
   };
   await nav('[data-market="ym_remi"]');
   assert.equal(await page.evaluate(()=>SF),'ym_remi');
   assert.equal(await page.textContent('#ltTitle'),'Яндекс Маркет');
   assert.equal(await page.locator('#orders [data-card="0"]').count(),1);
   await nav('[data-view=ledger]');
   await page.waitForSelector('#unitPanel table');
   assert.equal(await page.locator('#unitPanel tbody tr').count(),4);
   await click('[data-pl-stage="cancel"]');
   assert.equal(await page.locator('#unitPanel tbody tr').count(),1);
   await click('[data-pl-reset]');
   await page.selectOption('#unitPanel select[name=source]','dealer');
   assert.equal(await page.locator('#unitPanel tbody tr').count(),1);
   await click('[data-pl-order="DL-0001"]');
   await page.waitForSelector('#sheet');
   await click('#sheetPanel [data-close]'); await page.waitForSelector('#sheet',{state:'hidden'});
   await nav('[data-view=recipients]');
   await page.fill('#unitPanel [name=q]','ЦБ-001');
   assert.equal(await page.locator('#unitPanel details').count(),1);
   await click('#unitPanel summary');
   assert(!(await page.textContent('#unitPanel')).includes('111-22-33'));
   assert(await page.isVisible('#unitPanel .pl-link'));
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   await nav('[data-view=calc]');
   assert(await page.isVisible('#calcForm'));
   await nav('[data-payouts]');
   assert.equal(await page.evaluate(()=>CTAB),'pay');
   await nav('[data-team]');
   assert.equal(await page.evaluate(()=>CTAB),'now');
   await nav('[data-view=map]');
   assert.equal(await page.evaluate(()=>document.body.dataset.view),'map');
   await click('.m-nav [data-view=orders]');
   if(phone) {
     await click('[data-unit-menu]');
     await click('.unit-menu [data-private=clients]');
     assert(await page.isVisible('.unit-note'));
     await click('.unit-note [data-dismiss]');
   }else{
     assert.equal(await page.getAttribute('.m-side [data-cabinet=managers]','href'),'http://127.0.0.1:8820/#managers');
   }
   await nav('[data-view=ledger]');
   await page.evaluate(()=>{store.del('ozon_key');unitRefresh()});
   assert.equal(await page.textContent('#unitPanel'),'');
 }
 console.log(mode,'ok');
 await page.close();
}
}finally{
 console.log('Errors',errors.slice(0,4),'blocked hosts',Array.from(new Set(attempts)).length);
 await browser.close();
}
assert.equal(errors.length,0);
})().catch(err=>{console.error(err.message.slice(-650),err.stack.split('\n').filter(l=>l.includes('unit.cjs')).slice(-2));process.exitCode=1;});
