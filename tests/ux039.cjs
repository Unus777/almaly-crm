/* Run TEST_UX039=1 python -m tests.company020_ui on a disposable DB. No public calls. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {randomBytes}=require('node:crypto');
const {chromium,webkit,devices}=require('playwright');
const host=process.argv[2],access=JSON.parse(fs.readFileSync(0,'utf8'));
assert.match(host,/^http:\/\/127\.0\.0\.1:\d+\/$/);
const screens=process.env.UI_TEST_SHOTS;
const failures=[];
async function login(page,login) {
  await page.goto(host);
  await page.fill('#lgUser',login);
  await page.fill('#lgPass',access[login]);
  await page.click('#lgSubmitBtn');
  if(access[login].startsWith('ux039-')) {
    await page.waitForFunction(()=>state.live&&state.me?.board&&!state.loading);
  } else {
    await page.waitForSelector('#pwChangeOverlay:not([hidden])');
    const next='ux039-'+randomBytes(20).toString('base64url');
    await page.fill('#pwCur',access[login]);
    await page.fill('#pwNew',next);
    await page.fill('#pwNew2',next);
    await page.click('#pwSubmitBtn');
    await page.waitForFunction(()=>state.live&&state.me?.board&&!state.loading);
    access[login]=next;
  }
  await page.waitForSelector('#entry020',{state:'hidden'});
  await page.evaluate(()=>{
    const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Moscow'}).format(new Date());
    const rows=state.me.board.rows;
    for(const [i,r] of rows.entries()){
      if(!r.active)continue;
      r.day=today;
      r.window='00:00–23:59';
      if(!r.pt)r.pt=[37.53+i*.06,55.78-i*.04];
      r.address='Москва, проспект Вернадского, дом 103, корпус 3, подъезд со стороны двора, позвонить за час';
      r.items=[{name:'Бетон Лайт 60×60',art:'VHF600501',qty:4,packs:4,kg:144,sqm:7.2,wh:'Балашиха'}];
      if(r.channel==='Ozon'){
        r.items.unshift({name:'Керамогранит под натуральный камень белого цвета, ректифицированный 60×120',art:'VHF612999',qty:2,packs:2,kg:68});
        r.driver=''; r.has_courier=false;r.cb='';r.has_cb=false;
      }
    }
    renderAll();
  });
}
async function inspect(target) {
  return target.evaluate(()=>{
    const issues=[];
    const visible=e=>e.getClientRects().length&&e.offsetWidth&&e.offsetHeight;
    if(document.documentElement.scrollWidth>innerWidth+1)issues.push('page overflow '+document.documentElement.scrollWidth);
    const selectors=['.top-in','.top h1','.mob-nav-in','#quickSections','.s20-quick button','.s20-quick','.s20-row','.oc-tile',
      '.nc-days','#pane-journal .s20-table','#pane-reports .ct-scroll','#pane-reports .ct-books','.cs-work .cs-actions','.cs-work .cs-nav','.cs-card','.bar .chips','.dispatch-today','#otabs button','.dispatch-tools','.dispatch-actions','#dispatchMetrics button','.co-bottlenecks button'];
    for(const el of document.querySelectorAll(selectors.join(','))){
      if(!visible(el))continue;
      const b=el.getBoundingClientRect();
      if(b.left< -1||b.right>innerWidth+1||el.scrollWidth>el.clientWidth+1||el.scrollHeight>el.clientHeight+1)
        issues.push(el.className+' overflow '+[el.scrollWidth,el.clientWidth,el.scrollHeight,el.clientHeight,b.right].join('/'));
      if(el.tagName==='BUTTON'&&innerWidth<=390&&(b.width<39.9||b.height<39.9))issues.push('tap '+el.textContent+' '+b.width+'x'+b.height);
    }
    return [...new Set(issues)];
  });
}
async function test(browser,width,height,user) {
  const name=user+'-'+width;
  const context=await browser.newContext({...(width===390?devices['iPhone 13']:width===360?devices['Pixel 5']:{}),
    viewport:{width,height},locale:'ru-RU',timezoneId:'Europe/Moscow',reducedMotion:'reduce',deviceScaleFactor:1,serviceWorkers:'block'});
  const page=await context.newPage();
  let label=name;
  page.setDefaultTimeout(7500);
  page.on('pageerror',err=>failures.push(label+' JS '+err.message));
  page.on('console',m=>{if(m.type()==='error')failures.push(label+' console '+m.text().slice(0,170))});
  page.on('response',r=>{if(r.status()>=400)failures.push(label+' HTTP '+r.status()+' '+new URL(r.url()).pathname)});
  await context.route('**/*',r=>{
    const url=r.request().url();
    if(url.startsWith(host))return r.continue();
    if(url.startsWith('https://unpkg.com/maplibre-gl@'))return r.fulfill({contentType:url.endsWith('css')?'text/css':'text/javascript',body:''});
    failures.push(label+' external '+new URL(url).origin);
    return r.abort();
  });
  await login(page,user);
  if(user==='director'&&await page.evaluate(()=>!!document.querySelector('[src*="staff-map.js"]'))){
    const members=await page.evaluate(async()=>{
      const data=await Api.req('GET','/api/company/staff-locations');
      return [...data.staff,...data.without_location].map(member=>member.name).sort();
    });
    assert.deepEqual(members,['Рашад','Михаил','Чингиз','Эмиль'].sort());
  }
  const tabs=user==='director'?['dispatch','ozonFeed','orders','assembly','moves','dash','clients','deals','tasks','journal','reports','analytics','notes']:user==='courier2'?['routes']:['warehouse'];
  for(const theme of ['light','dark']){
    await page.evaluate(t=>{if(document.documentElement.dataset.theme!==t)toggleTheme()},theme);
    for(const tab of tabs) {
      label=name+'-'+theme+'-'+tab;
      await page.evaluate(k=>companyNavigate(k),tab);
      await page.waitForSelector('#pane-'+(tab==='clients'?'deals':tab)+'.active');
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      const frame=tab==='dispatch'?page.frames().find(f=>f.url().endsWith('/dispatch/')):null;
      if(tab==='dispatch'){
        assert.ok(frame,'missing dispatch frame');
        await frame.waitForSelector('#dispatchMetrics button');
        for(const issue of await inspect(frame))failures.push(label+' iframe '+issue);
      }
      const check=await page.evaluate(()=>{
        const top=document.querySelector('.top'),side=document.querySelector('.side');
        return {theme:document.documentElement.dataset.theme,color:document.querySelector('meta[name=theme-color]').content,
          side:getComputedStyle(side).backgroundColor,header:getComputedStyle(top).backgroundColor,
          first:document.querySelector('#pane-ozonFeed [data-field=mode]')?.value};
      });
      assert.equal(check.theme,theme);
      assert.equal(check.color,theme==='light'?'#f4f5f7':'#111318');
      assert.equal(check.header,theme==='light'?'rgb(244, 245, 247)':'rgb(17, 19, 24)');
      if(width>1000&&theme==='light')assert.equal(check.side,'rgb(248, 249, 251)');
      if(width>1000){
        const deskChrome=await page.evaluate(()=>({
          presHidden:document.getElementById('topPresence')?.offsetWidth===0,
          presText:(document.querySelector('#topPresence span')?.textContent||'').trim().length>0,
          helpW:document.querySelector('.co-help')?.getBoundingClientRect().width||0
        }));
        assert.equal(deskChrome.presHidden,true);
        assert.equal(deskChrome.presText,true);
        assert.ok(deskChrome.helpW>=34&&deskChrome.helpW<=44,'compact help button');
      }
      if(tab==='ozonFeed')assert.equal(check.first,'active');
      if(tab==='dash'&&user==='director')assert.equal(await page.locator('#coBottlenecks [data-bottleneck]').count(),4);
      if(tab==='clients'&&user==='director')assert.equal(await page.locator('#pane-deals .bar .seg').count(),0);
      if(tab==='deals'&&user==='director')assert.equal(await page.locator('#pane-deals .bar .seg button').count(),2);
      if(tab==='orders'&&user==='director'&&theme==='light'){
        if(width<=740)await page.click('#pane-orders [data-filters]');
        await page.click('#pane-orders [data-print-feed]');
        await page.waitForSelector('#printReg039[open] .pr039-table tbody tr');
        await page.click('#printReg039 [data-pr-close]');
        assert.equal(await page.locator('#printReg039[open]').count(),0);
        if(width<=740)await page.click('#pane-orders [data-filters]');
      }
      for(const issue of await inspect(page))failures.push(label+' '+issue);
      // A WebKit screenshot inserts a stylesheet into every subframe, violating dispatch CSP.
      // Keep diagnostic screenshots separate from the console pass for that engine.
      if(screens && (width!==390 || !frame&&user!=='director')) {
        await page.screenshot({path:path.join(screens,label+'.png'),caret:'initial'});
      }
      if(tab==='notes'){
        const month=page.locator('.nc-side .nc-month');
        const before=await month.innerText();
        await page.click('.nc-side [data-nc-nav="1"]');
        assert.notEqual(await month.innerText(),before);
        await page.click('.nc-side [data-nc-nav="-1"]');
        assert.equal(await month.innerText(),before);
        await page.click('.nc-side [data-nc-today]');
        await page.waitForSelector('.nc-today-btn:visible');
        assert.equal(await page.locator('.nc-side .nc-day.today.sel').count(),1);
        await page.click('.nc-side [data-nc-all]');
        assert.equal(await page.locator('.nc-side .nc-day.sel').count(),0);
      }
      if(tab==='reports'){
        await page.click('.ct-books [data-book=balashikha]');
        await page.waitForSelector('.company-ledger');
        for(const issue of await inspect(page))failures.push(label+' ledger '+issue);
        await page.click('.ct-books [data-book=all]');
      }
      if(tab==='dispatch'){
        await frame.click('[data-metric=today]');
        const showing=await frame.locator('[data-card]').count();
        assert.equal(showing,Number(await frame.locator('[data-metric=today] b').innerText()));
        await frame.click('[data-otab=active]');
      }
    }
    console.log(name,theme,tabs.length,'screens',failures.length,'issues');
  }
  await context.close();
}
(async()=>{
  for(const [width,height,engine] of [[1440,900,chromium],[390,844,webkit],[360,800,chromium]]){
    const browser=await engine.launch(engine===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
    try{
      for(const u of ['director','warehouse','courier2'])await test(browser,width,height,u);
    }finally{await browser.close()}
  }
  assert.equal(failures.length,0);
})().catch(err=>{console.error([...new Set(failures)].slice(0,45));console.error(err.message,err.stack.split('\n').filter(l=>l.includes('ux039.cjs')).slice(-4));process.exitCode=1});
