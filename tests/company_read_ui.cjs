// Private local smoke test. Never log URLs with fragments, responses or customer data.
const {chromium}=require('playwright');
const {pathToFileURL}=require('node:url');
const path=require('node:path');
const assert=require('node:assert/strict');
const host='http://127.0.0.1:8818/';
const entry=pathToFileURL(path.resolve('.local/company-read/Открыть заказы.html')).href;
let step='setup',browser;
(async()=>{
 browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
 const ctx=await browser.newContext({viewport:{width:1376,height:840},acceptDownloads:false});
 let errors=0,blocked=0;
 await ctx.route('**/*',route=>{
   const req=route.request();
   if(req.method()!=='GET'||(!req.url().startsWith(host)&&req.url()!==entry)||req.url().includes('/refresh')||req.url().includes('/pdf/')){
     blocked++;return route.abort();
   }
   return route.continue();
 });
 const p=await ctx.newPage();
 p.setDefaultTimeout(5000);
 p.on('pageerror',()=>errors++);
 const count=()=>p.locator('.row').count();
 const click=s=>p.locator(s).click();
 const wide=()=>p.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth);
 step='lock';
 await p.goto(host);
 assert(await p.locator('#gate').isVisible());
 assert.equal(await p.evaluate(async()=>(await fetch('/data')).status),401);
 step='private file';
 await p.goto(entry,{waitUntil:'commit'});
 await p.waitForSelector('#desk:visible');
 assert.equal(p.url(),host);
 assert(!(await wide()));
 const n=await count();
 assert(n>0);
 console.log('orders',n);
 step='selection';
 await p.locator('.row').nth(1).click();
 assert(await p.evaluate(()=>document.querySelector('.row[aria-pressed=true] b').textContent===document.querySelector('#detail h2').textContent));
 await p.evaluate(()=>{const q=document.querySelector('#query');q.value=document.querySelector('#detail h2').textContent;q.dispatchEvent(new Event('input'))});
 assert.equal(await count(),1);
 await click('#clear');
 assert.equal(await count(),n);
 step='filters';
 for(const key of ['В доставке','Дилеры','Ozon','Заявки портала','Сверить','Все заказы']){
   const selector='[data-section="'+key+'"]';
   await click(selector);
   const v=await count();
   assert.equal(v,Number(await p.locator(selector+' span').textContent()));
   console.log(key,v);
 }
 await click('[data-mode=doc]');
 assert(await p.locator('#pdf').isVisible());
 console.log('PDF',await count());
 await click('#clear');
 await p.selectOption('#driver',{index:2});
 assert((await count())>0 && (await count())<n);
 await click('#clear');
 await p.fill('#day','2001-01-01');
 assert.equal(await count(),0);
 await click('#clear');
 step='map';
 await click('#map');
 await p.waitForSelector('.zpin');
 const pins=await p.locator('.zpin').count();
 console.log('pins',pins);
 assert(pins>0);
 await click('#plus');
 await click('#fit');
 await p.waitForTimeout(350);
 await p.locator('.zpin').first().evaluate(b=>b.click());
 await click('#pin');
 assert(await p.locator('#pane-map').isHidden());
 step='iphone';
 await p.setViewportSize({width:390,height:844});
 if(await p.locator('#back').isVisible()) await click('#back');
 await p.selectOption('#mobile','Заявки портала');
 assert(!(await wide()));
 await p.locator('.row').first().click();
 assert(await p.locator('#detail').isVisible());
 assert(!(await wide()));
 await click('#back');
 await p.selectOption('#mobile','Все заказы');
 await click('#map');
 await click('#closeMap');
 await p.reload();
 await p.waitForSelector('#desk:visible');
 step='owner views';
 const profiles=await p.locator('#profile option').evaluateAll(options=>options.map(x=>x.value));
 assert.equal(profiles.length,15);
 for(const profile of profiles){
   await p.selectOption('#profile',profile);
   await p.waitForFunction(()=>document.querySelector('#mobile').options.length>0);
   assert(!(await wide()));
   if(profile==='courier'||profile==='courier2'){
     assert.equal(await p.locator('#driver option').count(),3);
     assert.equal(await p.locator('#mobile option').count(),1);
   }
   if(profile==='sales'||profile==='sales2'){
     assert.equal(await count(),0);
     assert(await p.locator('#journal').isVisible());
   }
 }
 console.log('owner previews',profiles.length);
 step='separate tab';
 const other=await ctx.newPage();
 await other.goto(host);
 assert(await other.locator('#gate').isVisible());
 step='logout';
 await click('#lock');
 await p.waitForSelector('#gate:visible');
 assert.equal(await count(),0);
 console.log({errors,blocked});
 assert.equal(errors+blocked,0);
 console.log('PASS');
})().catch(e=>{console.error('FAIL',step,e.name);process.exitCode=1;}).finally(()=>browser?.close());
