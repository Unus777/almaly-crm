// Real warehouse renderers with local data and an in-memory transport.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium,webkit} = require('playwright');
const source = name => fs.readFileSync(path.resolve(__dirname,'..',name),'utf8');

function fixture(){
  const me={id:'worker',roles:['warehouse'],warehouses:['w'],board:{marketplaceJobs:{
    oz:{channel:'Ozon',number:'123456789-1234-1',cb:'ЦБ-42',ownerName:null,managed:true},
    ym:{channel:'Яндекс Маркет',number:'5998',cb:'УУЦБ-78',ownerName:'Михаил',managed:false}
  }}};
  const base={warehouse_id:'w',order_id:'one',ship_on:'2026-03-01',items:[]};
  const jobs=[
    {...base,id:'oz',state:'new',document_version_id:'doc'},
    {...base,id:'ym',state:'packed',order_id:'two'},
    {...base,id:'manual',state:'packed'}
  ];
  window.state={live:true,tab:'warehouse',me,staff:[],rawJobs:jobs,
    warehouses:[{id:'w',code:'balashikha',name:'Балашиха'}],
    rawDocs:[{id:'doc',number_1c:'ЦБ-42',version:1}],orders:[{id:'one',number:1},{id:'two',number:2}]};
  window.todayIso=()=>base.ship_on;
  window.tomorrowIso=()=>'2026-03-02';
  window.channelLabel=v=>v||'Сборка';
  window.getCaps=()=>({isPureWarehouse:me.roles[0]==='warehouse',isLead:me.roles[0]==='director',tabs:['assembly']});
  window.esc=s=>String(s??'');
  window.showToast=msg=>window.toast=msg;
  window.writes=[];
  window.Api=window.AlmalyApi={
    getSessionEpoch:()=>1, friendlyError:e=>e.message,
    getWarehouseJob:async id=>jobs.find(r=>r.id===id), listHistory:async()=>[], listFiles:async()=>[],
    patchWarehouseJob:async(id,next)=>{writes.push([id,next]);jobs.find(r=>r.id===id).state=next},
    req:async(method,url)=>{
      if(method!=='GET')writes.push([url,method]);
      if(url.endsWith('/couriers'))return {couriers:[{id:'test',name:'Рашад'}]};
      return {items:{}};
    }
  };
  window.hooks={getMe:()=>me,isLive:()=>true,getRawDocs:()=>state.rawDocs,getStaff:()=>[],toast:showToast,
    getWarehouses:()=>state.warehouses,getRawOrders:()=>[],getRawJobs:()=>jobs,getRawShipments:()=>[],
    getRawTransfers:()=>[],syncLive:async()=>AlmalyViews.renderWarehouse()};
}

async function check(browser,width){
  const page=await browser.newPage({offline:true,viewport:{width,height:844},isMobile:width===390,hasTouch:width===390,reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  page.setDefaultTimeout(4000);
  await page.setContent('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><main class="main"><section class="pane active" id="pane-warehouse"></section><section class="pane" id="pane-courier"></section><section class="pane" id="pane-assembly"></section></main>');
  for(const name of ['web/app.css','unified/shell.css','unified/field.css','unified/order-cue.css','unified/sources.css','unified/warehouse-upload.css'])
    await page.addStyleTag({content:source(name)});
  await page.evaluate(fixture);
  await page.addScriptTag({content:source('web/views.js')});
  await page.evaluate(()=>AlmalyViews.init(hooks));
  const tables=source('unified/tables.js');
  await page.addScriptTag({content:tables.slice(tables.indexOf('window.companyAssembly='))});
  for(const name of ['order-cue','field','warehouse-upload'])
    await page.addScriptTag({content:source('unified/'+name+'.js')});
  await page.evaluate(()=>{AlmalyViews.selectedJobId='oz';AlmalyViews.renderWarehouse()});
  const card=page.locator('[data-entity-id="oz"]');
  const detail=page.locator('#pane-warehouse .detail-card');
  const ship=card.locator('[data-field-step="shipped"]');
  const shipDetail=detail.locator('[data-wh-act="shipped"]');
  const writes=()=>page.evaluate(()=>window.writes);
  const refresh=name=>page.evaluate(name=>{
    state.me.board.marketplaceJobs.oz.ownerName=name;
    AlmalyViews.renderWarehouse();
  },name);
  assert.match(await card.innerText(),/Ozon/);
  assert.match(await card.innerText(),/ЦБ-42/);
  assert.match(await card.innerText(),/123456789-1234-1/);
  assert.match(await page.locator('[data-entity-id="ym"]').innerText(),/Михаил/);
  assert.ok(await page.locator('[data-entity-id="ym"] [data-field-step="shipped"]').isEnabled());
  for(const step of ['accepted','packed'])await card.locator('[data-field-step="'+step+'"]').click();
  await page.waitForFunction(()=>!AlmalyViews._busy.size&&document.querySelector('[data-entity-id=oz] [data-field-step=shipped]'));
  // The field renderer's double-tap cooldown must not re-enable a blocked action.
  await page.waitForFunction(()=>!document.querySelector('[data-field-lock]'));
  assert.ok(await ship.isDisabled());
  assert.ok(await shipDetail.isDisabled());
  assert.match(await card.innerText(),/Ждём курьера/);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  if(process.env.POOL_SCREENSHOTS)await page.screenshot({path:process.env.POOL_SCREENSHOTS+'-warehouse-'+width+'.png'});
  await refresh('Рашад');
  assert.ok(await ship.isEnabled());
  assert.ok(await shipDetail.isEnabled());
  assert.match(await detail.textContent(),/Рашад/);
  await ship.click();
  assert.match(await page.locator('.field-confirm').innerText(),/Рашад/);
  await page.evaluate(()=>state.me.board.marketplaceJobs.oz.ownerName='Михаил');
  await page.locator('.field-confirm [value=ok]').click();
  await page.locator('.field-confirm').waitFor({state:'detached'});
  assert.deepEqual(await writes(),[['oz','accepted'],['oz','packed']]);
  await refresh('Михаил');
  assert.doesNotMatch(await card.innerText(),/Рашад/);
  await ship.click();
  await page.locator('.field-confirm [value=ok]').click();
  await ship.waitFor({state:'detached'});
  assert.deepEqual((await writes()).at(-1),['oz','shipped']);
  await page.evaluate(()=>state.me.board.marketplaceJobs.oz.state='shipped');
  await refresh(null);
  assert.doesNotMatch(await card.innerText(),/Ждём курьера/);
  await refresh('Михаил');
  await page.evaluate(()=>{
    state.me.roles=['director'];
    AlmalyViews.renderWarehouse();
    window.companyAssembly(document.getElementById('pane-assembly'));
  });
  const legacy='[data-wu-card-handoff],[data-wu-go-hand],[data-wu-rehand]';
  for(const key of ['oz','ym']){
    const asm=page.locator('[data-job-id="'+key+'"]');
    assert.match(await asm.textContent(),/Михаил/);
    assert.equal(await asm.locator(legacy).count(),0);
    assert.equal(await page.locator('[data-entity-id="'+key+'"]').locator(legacy).count(),0);
  }
  assert.equal(await detail.locator(legacy).count(),0);
  assert.equal(await page.locator('[data-job-id=manual]').locator(legacy).count(),1);
  assert.equal(await page.locator('[data-entity-id=manual]').locator(legacy).count(),1);
  await page.evaluate(()=>window.openWarehouseHandoffCourier('ym'));
  assert.equal(await page.locator('[data-wu-send]').count(),0);
  await page.evaluate(()=>window.openWarehouseHandoffCourier('manual'));
  await page.locator('#wuAddr').fill('Тестовый адрес');
  await page.locator('#wuPrice').fill('1500');
  await page.evaluate(()=>state.me.board.marketplaceJobs.manual=state.me.board.marketplaceJobs.ym);
  await page.locator('[data-wu-send]').click();
  assert.equal((await writes()).length,3);
  assert.deepEqual(errors,[]);
  await page.close();
}

(async()=>{
  for(const engine of [chromium,webkit]){
    const browser=await engine.launch({executablePath:engine===chromium?process.env.CHROMIUM_PATH:process.env.WEBKIT_PATH});
    try{
      for(const width of [390,1280]){
        await check(browser,width);
        console.log('Warehouse pool OK',engine.name(),width);
      }
    }finally{await browser.close()}
  }
})().catch(err=>{console.error(err);process.exitCode=1});
