// Real local viewer. Never print customer data, tickets, or URLs. Rotates staff test sessions.
const { chromium }=require('playwright');
const { readdirSync }=require('node:fs');
const { pathToFileURL }=require('node:url');
const path=require('node:path');
const assert=require('node:assert/strict');
const folder=path.resolve('.local/company-read/Кабинеты');
const host='http://127.0.0.1:8818/';
let browser,step='startup',errors=0;
(async()=>{
 browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
 const files=readdirSync(folder).filter(n=>n.endsWith('.html'));
 assert.equal(files.length,15);
 const people=new Set();
 for(const file of files) {
   const url=pathToFileURL(path.resolve(folder,file)).href;
   const page=await browser.newPage({viewport:{width:1376,height:840}});
   page.setDefaultTimeout(4500);
   page.on('pageerror',()=>errors++);
   await page.route('**/*',r=>{
     const u=r.request().url();
     if(r.request().method()==='GET'&&(u===url||u.startsWith(host)&&!u.includes('/refresh')&&!u.includes('/pdf/')))return r.continue();
     errors++;return r.abort();
   });
   step='sign in';
   await page.goto(url,{waitUntil:'commit'});
   await page.waitForSelector('#desk:visible');
   assert.equal(page.url(),host);
   const id=await page.locator('#profile').inputValue();
   people.add(id);
   step=id+'/scope';
   assert.equal(await page.locator('#profile option').count(),1);
   assert(await page.locator('#profile').isDisabled());
   assert.equal(await page.evaluate(async()=> (await fetch('/data?profile=owner',{headers:{Authorization:'Bearer '+sessionStorage.getItem('access')}})).status),403);
   const views=await page.locator('#mobile option').evaluateAll(opts=>opts.map(o=>o.value));
   assert(views.length>0);
   if(['sales','sales2'].includes(id)) assert(views.includes('База клиентов'));
   if(['tver','warehouse2'].includes(id)) assert(views.includes('Остатки'));
   if(['courier','courier2','yunus','sales','sales2'].includes(id)) assert(!views.some(v=>v.startsWith('Касса')));
   for(const v of views) {
     step=id+'/nav';
     await page.locator('nav button').nth(views.indexOf(v)).click();
     if(await page.locator('#journal').isVisible()){
       if(v==='База клиентов'||v==='Остатки')assert(await page.locator('tbody tr').count()>0);
       await page.fill('#query','NO-RESULT-019');
       assert.equal(await page.locator('tbody tr').count(),0);
       await page.fill('#query','');
     }
   }
   step=id+'/mobile';
   await page.setViewportSize({width:390,height:844});
   await page.selectOption('#mobile',views[0]);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=390));
   if(await page.locator('.row').first().isVisible()){
     await page.locator('.row').first().click();
     await page.locator('#back').click();
     if(await page.locator('#map').isEnabled()){
       await page.locator('#map').click();
       await page.waitForSelector('.zpin');
       await page.locator('#closeMap').click();
     }
   }
   await page.locator('#lock').click();
   await page.waitForSelector('#gate:visible');
   await page.close();
   console.log(id,views.length);
 }
 assert.equal(people.size,15);assert.equal(errors,0);
 console.log('PASS 15 profiles');
})().catch(err=>{console.error('FAIL',step,err.name);process.exitCode=1;}).finally(()=>browser?.close());
