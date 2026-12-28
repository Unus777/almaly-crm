// Offline UI coverage. Routes, people and amounts are synthetic.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium,webkit}=require('playwright');
const read=file=>fs.readFileSync(path.resolve(__dirname,'..',file),'utf8');

async function check(engine){
  const browser=await engine.launch({executablePath:engine===chromium?process.env.CHROMIUM_PATH:process.env.WEBKIT_PATH});
  try{
    const errors=[];
    const page=await browser.newPage({serviceWorkers:'block',viewport:{width:390,height:844},reducedMotion:'reduce'});
    page.setDefaultTimeout(3000);
    page.on('pageerror',err=>errors.push(err.message));
    const shell=read('web/index.html').replace(/<script\b[^>]*>[\s\S]*?<\/script>|<(?:link|img)\b[^>]*>/gi,'');
    await page.route('**/*',route=>route.request().isNavigationRequest()
      ?route.fulfill({contentType:'text/html',body:shell}):route.abort());
    // WebKit requires a document before switching into offline mode.
    await page.goto('http://127.0.0.1/');
    await page.context().setOffline(true);
    for(const style of ['web/app.css',...Array.from(read('unified/head.html').matchAll(/href="\/company\/([\w-]+\.css)"/g),m=>'unified/'+m[1])]){
      await page.addStyleTag({content:read(style)});
    }
    for(const name of ['api','cashbook','views','operations','notifications','app']){
      await page.addScriptTag({content:read('web/'+name+'.js')});
    }
    await page.evaluate(()=>{
      closeLoginScreen();
      document.getElementById('almalySplash').hidden=true;
      document.getElementById('mainTop').insertAdjacentHTML('beforeend','<button class="co-refresh"></button>');
      Object.assign(state,{live:true,mode:'live',me:{id:'me',roles:['director']},tab:'deals',dealsMode:'clients'});
      state.rawClients=Array.from({length:22},(_,i)=>({id:'c'+i,manager_id:'me',name:'Клиент '+i,kind:'Дилер',
        phone:'+70000000'+String(i).padStart(3,'0'),comment:'Т'.repeat(1500)}));
      state.rawDeals=[{id:'d',client_id:'c17',manager_id:'me',stage:'confirmed',amount_rub:8800,requirement:'Плитка'}];
      state.rawOrders=[{id:'o',client_id:'c17',number:810,channel:'Авито',state:'open',payment_state:'partial',
        total_rub:8800,paid_rub:5000,remaining_rub:3800,items_summary:'Т'.repeat(1500)},
        {id:'p',number:811,channel:'Авито',state:'open',total_rub:null,paid_rub:0,has_unpriced:true}];
      rebuildViewModels();
      Api.req=async()=>[{id:'manager',code:'sales',name:'Менеджер',active:true,clients:22}];
      loadClientExtras=async()=>{};
      window.loads=0;
      loadOrderDetail=async()=>{window.loads++};
      window.show=tab=>{
        state.tab=tab;document.body.dataset.tab=tab;
        document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('active',p.id==='pane-'+tab));
        if(tab==='deals')renderDeals();else renderOrders();
      };
      switchTab=window.show;
    });
    for(const file of ['order-cue','links','desk','guide','managers'])await page.addScriptTag({content:read('unified/'+file+'.js')});
    await page.evaluate(()=>show('deals'));
    assert.deepEqual(errors,[]);
    await page.locator('.m20-strip .m20-person').waitFor();
    const client='#pane-deals [data-entity-id="c17"]';
    const sheet=page.locator('#pane-deals [role=dialog]');
    await page.locator(client).evaluate(el=>el.scrollIntoView({block:'center'}));
    const offset=await page.evaluate(()=>window.scrollY);
    assert.ok(offset>0);
    await page.click(client);
    await sheet.waitFor();
    assert.equal(await sheet.locator('h2').innerText(),'Клиент 17');
    assert.equal(await page.locator('#pane-deals .crm-left').isVisible(),false);
    assert.equal(await page.locator('#pane-deals .detail-card').count(),1);
    await sheet.locator('.cl-tab').filter({hasText:'История'}).click();
    await page.fill('#clCommInp','Черновик');
    await page.evaluate(()=>renderDeals());
    assert.equal(await page.inputValue('#clCommInp'),'Черновик');
    await sheet.locator('.co-return').click();
    assert.ok(Math.abs((await page.evaluate(()=>window.scrollY))-offset)<3);
    await page.fill('#dealSearch','0000017');
    await page.click(client);
    await sheet.locator('.cl-tab').filter({hasText:'Сделки'}).click();
    await sheet.locator('.row-i').click();
    await sheet.getByText('Плитка',{exact:true}).waitFor();
    await sheet.locator('.co-return').click();
    await sheet.locator('.cl-tab[aria-selected=true]').filter({hasText:'Сделки'}).waitFor();
    await page.keyboard.press('Escape');
    await sheet.waitFor({state:'hidden'});
    assert.equal(await page.inputValue('#dealSearch'),'0000017');
    await page.click(client);
    await sheet.locator('.cl-tab').filter({hasText:'Заказы'}).click();
    await sheet.locator('.row-i').click();
    await page.waitForSelector('#orderSheet.show');
    await page.click('#orderSheet .xbtn');
    await sheet.locator('.sales-close').click();
    await page.evaluate(()=>{state.dealsQuery='';state.dealsMode='list';renderDeals()});
    await page.click('#pane-deals .ocard');
    await sheet.getByText('Плитка',{exact:true}).waitFor();
    await page.mouse.click(10,10);
    await sheet.waitFor({state:'hidden'});
    for(const width of [390,1280]){
      await page.setViewportSize({width,height:844});
      for(const tab of ['avito','orders']){
        await page.evaluate(t=>{show(t);window.loads=0},tab);
        const cards=page.locator('.pane.active .native-orders article.ocard');
        assert.equal(await cards.count(),2);
        assert.equal(await page.locator('.pane.active .crm-right').count(),0);
        const toggle=page.locator('.pane.active .native-filters');
        const panel=page.locator('.pane.active .native-filterpanel');
        assert.equal(await toggle.isVisible(),width===390);
        if(width===390){
          const input=page.locator('.pane.active .search input');
          assert.equal(await panel.isVisible(),false);
          assert.ok(Math.abs((await input.boundingBox()).y-(await toggle.boundingBox()).y)<18);
          await toggle.click();
          await panel.getByText('Без 1С',{exact:true}).click();
          await panel.getByText('Частично',{exact:true}).click();
          assert.equal(await cards.count(),1);
          await panel.locator('.native-results').click();
          assert.equal(await panel.isVisible(),false);
          await input.fill('810');
          assert.match(await toggle.innerText(),/Фильтры · 2/);
          await toggle.click();
          assert.equal(await panel.locator('[aria-pressed=true]:not(:first-child)').count(),2);
          await panel.locator('.co-clear').click();
          assert.equal(await input.inputValue(),'');
          assert.equal(await cards.count(),2);
          assert.equal(await panel.isVisible(),false);
        }else assert.equal(await panel.locator('.chip').first().isVisible(),true);
        assert.match((await cards.first().innerText()).replace(/\s/g,''),/Остаток.*3800/);
        assert.doesNotMatch(await cards.last().innerText(),/₽/);
        await cards.first().getByRole('button',{name:'Открыть заказ',exact:true}).click();
        await page.waitForSelector('#orderSheet.show');
        assert.equal(await page.evaluate(()=>window.loads),1);
        assert.equal(await page.locator('#sheetBody [data-order-total=o]').count(),1);
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
        await page.click('#orderSheet .xbtn');
      }
    }
    await page.evaluate(()=>{state.dealsMode='clients';show('deals')});
    await page.click(client);
    await page.locator('#pane-deals .crm-right .cl-tabs').waitFor();
    assert.equal(await sheet.count(),0);
    await page.evaluate(()=>{state.me.roles=['sales'];show('avito')});
    assert.match((await page.locator('.pane.active .native-foot').first().innerText()).replace(/\s/g,''),/3800/);
    await page.evaluate(()=>{state.clients[17].manager_id='elsewhere';renderOrders()});
    assert.doesNotMatch(await page.locator('.pane.active').innerText(),/₽/);
    assert.equal(await page.locator('.pane.active .native-action').count(),0);
    await page.evaluate(()=>{state.me.roles=['warehouse'];show('avito')});
    assert.equal(await page.locator('.pane.active .ocard').count(),0);
    assert.deepEqual(errors,[]);
    console.log(engine.name(),'mobile clients, deals, orders and desktop passed');
  }finally{await browser.close()}
}
(async()=>{for(const engine of [chromium,webkit])await check(engine)})().catch(err=>{console.error(err);process.exitCode=1});
