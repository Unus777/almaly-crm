// The browser uses only local assets and synthetic roles, never a CRM session.
'use strict';
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
const {chromium,webkit,devices}=require('playwright');
const file=name=>path.join(__dirname,'..',name);

async function check(engine,phone){
  const browser=await engine.launch(phone?{}:{executablePath:process.env.CHROMIUM_PATH});
  try{
    const page=await browser.newPage({...(phone?devices['iPhone 13']:{viewport:{width:1280,height:800}}),deviceScaleFactor:1,serviceWorkers:'block'});
    const errors=[];
    page.on('pageerror',err=>errors.push(err.message));
    page.setDefaultTimeout(3000);
    await page.route('**/*',route=>{
      const {pathname}=new URL(route.request().url());
      const name=pathname==='/'?'index.html':pathname.slice(1);
      if(/^(?:[a-z]+\.(?:js|css|html)|assets\/[\w.-]+)$/.test(name)&&fs.existsSync(file('web/'+name)))
        return route.fulfill({path:file('web/'+name)});
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({path:file('unified/shell.css')});
    await page.addStyleTag({content:'#almalySplash{display:none!important}'});
    await page.evaluate(()=>{
      Api.restoreSession=()=>{};
      window.external020=()=>({orders:[],shipments:[]});
      window.countFeed020=key=>({ordersFeed:16,ozonFeed:12,yandex:1,portal:3})[key];
      renderAll=()=>renderNav();
      closeLoginScreen();
    });
    await page.addScriptTag({path:file('unified/workspace.js')});
    const enter=(login,roles,hash='')=>page.evaluate(({login,roles,hash})=>{
      history.replaceState(null,'','/'+hash);
      const office=login==='office',lead=roles.includes('director');
      state.live=true;state.mode='live';
      state.me={login,id:login,roles,display_name:'Сотрудник',channels:office?['Дилер','Обычный']:[],
        dedicated:{yunus:'Ozon'},board:{profile:lead?'director':login,books:{office:[]},tasks:[[]],stock:[[]],warehouse:[[]]}};
      renderNav();
      return state.tab;
    },{login,roles,hash});
    assert.equal(await enter('yunus',['director','coordinator']),'ozonFeed');
    assert.equal(await page.locator('#sideNav [data-company=staff]').count(),1);
    assert.doesNotMatch(await page.innerText('#pageSub'),/Данные источника|CRM.*CRM/);
    if(process.env.MENU_TEST_SHOTS)await page.locator(phone?'#quickSections':'#sideNav').screenshot({path:process.env.MENU_TEST_SHOTS+'/nav-'+engine.name()+'.png'});
    if(phone){
      assert.deepEqual(await page.locator('#quickSections [data-company]').evaluateAll(ls=>ls.map(b=>b.dataset.company)),['ozonFeed','yandex']);
      await page.click('#quickSections [data-company=yandex]');
      await page.click('#mobNav [data-more]');
      if(process.env.MENU_TEST_SHOTS)await page.screenshot({path:process.env.MENU_TEST_SHOTS+'/menu.png'});
      assert.equal(await page.locator('#coMenu').evaluate(el=>el.scrollWidth<=el.clientWidth),true);
      await page.click('dialog[open] [data-company=orders]');
      assert.equal(await page.isVisible('#quickSections'),false);
      assert.equal(await page.isVisible('dialog[open]'),false);
      await page.click('#mobNav [data-section=logistics]');
      await page.click('dialog[open] [data-close]');
      await page.click('#mobNav [data-more]');
      await page.click('dialog[open] [data-company=staff]');
    }else{
      assert.equal(await page.isVisible('#sideNav [data-company=staff]'),false);
      await page.click('#sideNav [data-more]');
      assert.equal(await page.getAttribute('#sideNav [data-more]','aria-expanded'),'true');
      await page.click('#sideNav [data-company=staff]');
      assert.equal(await page.isVisible('#sideNav [data-company=staff][aria-current]'),true);
    }
    assert.equal(await page.textContent('#pageTitle'),'Сотрудники');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.equal(await enter('director',['director']),'dispatch');
    assert.equal(await enter('yunus',['director','coordinator'],'#orders'),'orders');
    assert.equal(await enter('office',['coordinator'],'#staff'),'dash');
    assert.equal(await page.locator('#sideNav [data-company=staff]').count(),0);
    if(phone){
      await page.click('#mobNav [data-more]');
      assert.equal(await page.locator('dialog[open] [data-company=ozonFeed]').count(),0);
      await page.click('dialog[open] [data-company=portal]');
    }else{
      await page.click('#sideNav [data-company=portal]');
    }
    assert.equal(await page.evaluate(()=>state.tab),'portal');
    assert.equal(await enter('courier',['courier']),'courier');
    assert.equal(await page.locator('#sideNav [data-more],#mobNav [data-more]').count(),0);
    assert.deepEqual(errors,[]);
    console.log(engine.name(),'role navigation OK');
  }finally{await browser.close()}
}
(async()=>{await check(chromium,false);await check(webkit,true)})().catch(err=>{console.error(err);process.exitCode=1});
