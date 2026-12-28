// Offline only. Exercise the real renderers and native writes with a fake transport.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium, webkit} = require('playwright');
const source = name => fs.readFileSync(path.resolve(__dirname, '..', name), 'utf8');

function fixture() {
  const me = {id:'self',display_name:'Сотрудник',warehouses:['balashikha'],roles:['warehouse']};
  const state = window.state = {me,live:true,tab:'warehouse',rawDocs:[]};
  window.getCaps = () => ({isPureWarehouse:me.roles.includes('warehouse'),isPureCourier:me.roles.includes('courier')});
  window.todayIso = () => '2026-03-01';
  window.tomorrowIso = () => '2026-03-02';
  window.esc = s => String(s ?? '').replace(/[<>"'&]/g,c=>'&#'+c.charCodeAt(0)+';');
  window.showToast = s => {window.toast = s};
  window.writes = [];
  window.epoch = 1;
  const base = {warehouse_id:'w',order_id:'order',items:[{item_id:'item',name:'Плитка',planned:2,unit:'уп.'}]};
  const jobs = window.jobs = [
    {...base,id:'problem',state:'issue',issue_comment:'Бой',document_version_id:'problem-doc'},
    {...base,id:'job',state:'new',document_version_id:'doc'},
    {...base,id:'other',state:'new',warehouse_id:'other'}
  ];
  state.rawDocs = [{id:'doc',number_1c:'УУЦБ-42',version:1}];
  const trips = [
    {...base,id:'trip',courier_id:me.id,number_1c:'ЦБ-23',phone:'+70000000000',state:'ready',address:'Пункт А'},
    {...base,id:'other',courier_id:'other',state:'ready'}
  ];
  const write = async (rows,id,step,comment) => {
    writes.push(comment?[id,step,comment]:[id,step]);
    await new Promise(resolve=>setTimeout(resolve,30));
    if(window.rejectStep) throw new Error('warehouse_dispatch_required');
    rows.find(r=>r.id===id).state=step;
  };
  window.Api = window.AlmalyApi = {
    getSessionEpoch:()=>epoch, friendlyError:e=>e.message,
    getWarehouseJob:async id=>jobs.find(r=>r.id===id), listHistory:async()=>[], listFiles:async()=>[],
    getShipment:async id=>trips.find(r=>r.id===id),
    patchWarehouseJob:(id,next,comment)=>write(jobs,id,next,comment),
    departShipment:id=>write(trips,id,'in_transit'),
    receiptShipment:(id,amounts)=>write(trips,id,amounts.item==='2.000'?'delivered':'incorrect')
  };
  window.hooks = {
    getMe:()=>me,isLive:()=>true,getRawDocs:()=>state.rawDocs,getStaff:()=>[],toast:showToast,
    getWarehouses:()=>[{id:'w',code:'balashikha',name:'Балашиха'},{id:'other',code:'tver',name:'Тверь'}],
    getRawOrders:()=>[],getRawJobs:()=>jobs,getRawShipments:()=>trips,getRawTransfers:()=>[],
    syncLive:async()=>window.draw(state.tab)
  };
  window.draw = role => {
    state.tab=role;
    me.roles=[role];
    document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('active',p.id==='pane-'+role));
    if(role==='warehouse') AlmalyViews.renderWarehouse();
    else AlmalyViews.renderCourier();
  };
}

async function check(browser,width) {
  const mobile = width <= 390;
  const page = await browser.newPage({viewport:{width,height:width===360?800:844},isMobile:mobile,hasTouch:mobile,reducedMotion:'reduce'});
  const errors = [];
  page.on('pageerror',err=>errors.push(err.message));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text())});
  page.setDefaultTimeout(4000);
  await page.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<html lang="ru"></html>'});
    if(url.pathname==='/company/tiles037/VHF600501.webp')return route.fulfill({
      contentType:'image/webp',path:path.resolve(__dirname,'..','unified/tiles037/VHF600501.webp')
    });
    return route.abort();
  });
  await page.goto('http://127.0.0.1/');
  await page.setContent('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><main class="main"><section class="pane" id="pane-warehouse"></section><section class="pane" id="pane-courier"></section></main><nav class="mob-nav"><div class="mob-nav-in"><button>Меню</button></div></nav>');
  for(const name of ['web/app.css','unified/shell.css','unified/tables.css','unified/field.css','unified/sources.css','unified/order-cue.css','unified/warehouse-upload.css']) await page.addStyleTag({content:source(name)});
  await page.evaluate(fixture);
  await page.addScriptTag({content:source('web/views.js')});
  await page.evaluate(()=>AlmalyViews.init(hooks));
  await page.addScriptTag({content:source('unified/order-cue.js')});
  await page.addScriptTag({content:source('unified/field.js')});
  const card = id=>page.locator('.pane.active article[data-entity-id="'+id+'"]');
  const step = (id,key)=>card(id).locator('[data-field-step="'+key+'"]');
  const press = btn=>mobile?btn.tap():btn.click();
  const read = ()=>page.evaluate(()=>writes);
  const confirm = async value=>{
    await press(page.locator('.field-confirm [value="'+value+'"]'));
    await page.locator('.field-confirm').waitFor({state:'detached'});
  };
  const layout = async () => {
    assert.equal(await page.locator('.pane.active .detail-card:visible').count(),mobile?0:1);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.equal(await card('other').count(),0);
  };
  await page.evaluate(()=>draw('warehouse'));
  await step('job','accepted').waitFor();
  assert.deepEqual(await card('job').locator('[data-wh-act]').allTextContents(),['Проблема','Отмена']);
  assert.deepEqual(await card('problem').locator('[data-wh-act]').allTextContents(),['Отмена']);
  assert.equal(await card('job').getAttribute('data-cue'),'new');
  assert.equal(await card('problem').getAttribute('data-cue'),'problem');
  await layout();
  assert.equal(await step('job','accepted').textContent(),'Принять');
  await page.evaluate(()=>{state.me.warehouses=['other']});
  await press(step('job','accepted'));
  assert.deepEqual(await read(),[]);
  await page.evaluate(()=>{state.me.warehouses=['w'];AlmalyViews.renderWarehouse()});
  await step('job','accepted').evaluate(b=>{b.click();b.click();AlmalyViews.renderWarehouse();document.querySelector('[data-field-step="accepted"]')?.click()});
  // Quick cards go straight to packed. The optional picking step lives in the job detail.
  await step('job','packed').waitFor();
  assert.equal(await step('job','packed').textContent(),'Собран');
  await press(card('job').locator('.field-open-card'));
  const picking=page.locator('.pane.active .detail-card [data-wh-act="picking"]');
  assert.equal(await picking.textContent(),'В сборке');
  await press(picking);
  await picking.waitFor({state:'detached'});
  if(mobile)await press(page.locator('.pane.active .field-back'));
  await press(step('job','packed'));
  await press(step('job','shipped'));
  assert.match(await page.locator('.field-confirm').innerText(),/УУЦБ-42/);
  await confirm('cancel');
  await press(step('job','shipped'));
  await page.evaluate(()=>AlmalyViews.renderWarehouse());
  await confirm('ok');
  assert.deepEqual(await read(),[['job','accepted'],['job','picking'],['job','packed']]);
  await press(step('job','shipped'));
  await confirm('ok');
  await step('job','shipped').waitFor({state:'detached'});
  await layout();
  assert.equal(await card('problem').locator('.field-quick').textContent(),'Лист 1С');
  await press(step('problem','review'));
  assert.equal(await page.locator('.pane.active .detail-card:visible').count(),1);
  assert.match(await page.locator('.pane.active .detail-card').innerText(),/Бой/);
  if(mobile) await press(page.locator('.pane.active .field-back'));
  await page.evaluate(()=>{window.rejectStep=true;draw('courier')});
  assert.deepEqual(await page.evaluate(async()=>{
    const shipment=hooks.getRawShipments()[0];
    const base={order_id:shipment.order_id,kind:'packing',number_1c:shipment.number_1c,document_key:'a',version:1};
    window.readPages=fn=>fn({});
    Api.listDocuments=async()=>[{...base,id:'old'},{...base,id:'latest',version:2},
      {...base,id:'other',number_1c:'Другая',version:3},{...base,id:'unrelated',order_id:'other',version:4}];
    Api.listFiles=async(type,id)=>[{id,mime:'application/pdf'},{id:'photo',mime:'image/png'}];
    const btn=document.querySelector('[data-entity-id=trip] .field-quick');
    const files=await courierPackingFiles(shipment,btn);
    Api.listFiles=async()=>{epoch++;return [{id:'stale',mime:'application/pdf'}]};
    const stale=await courierPackingFiles(shipment,btn);
    Api.listFiles=async()=>[];
    return [files,stale];
  }),[[{id:'latest',label:'PDF · ЦБ-23 · v2'}],[]]);
  assert.equal(await card('trip').getAttribute('data-cue'),'route');
  await page.evaluate(()=>{
    hooks.getRawTransfers=()=>[{shipment_id:'trip',state:'pending'}];
    draw('courier');
  });
  assert.match(await card('trip').innerText(),/Запрос передачи/);
  assert.equal(await card('trip').getAttribute('data-cue'),'problem');
  await page.evaluate(()=>{hooks.getRawTransfers=()=>[];draw('courier')});
  await layout();
  await press(step('trip','depart'));
  await page.waitForFunction(()=>window.toast==='warehouse_dispatch_required');
  await page.evaluate(()=>{window.rejectStep=false});
  await press(step('trip','depart'));
  await press(step('trip','delivered'));
  assert.match(await page.locator('.field-confirm').innerText(),/ЦБ-23.*Пункт А/);
  await confirm('ok');
  await step('trip','delivered').waitFor({state:'detached'});
  assert.deepEqual((await read()).slice(3),[['job','shipped'],['trip','in_transit'],['trip','in_transit'],['trip','delivered']]);
  await layout();
  await page.evaluate(()=>{
    state.rawDocs[0].number_1c='УУЦБ-9907';
    const job=jobs.find(j=>j.id==='job');
    delete job.items;
    AlmalyViews.jobDetailCache={};
    Api.getWarehouseJob=async id=>({...jobs.find(j=>j.id===id),items:[{sku:'VHF600501',name:'BETON LIGHT 60×60',planned:'4.000',unit:'уп.'}]});
    AlmalyViews.selectedJobId='job';
    draw('warehouse');
  });
  const detail=page.locator('#pane-warehouse .detail-card');
  await page.waitForFunction(()=>!AlmalyViews.jobDetailLoading.size);
  assert.match(await detail.textContent(),/VHF600501\s+4 уп\./);
  const exception=(id,act)=>card(id).locator('[data-wh-act="'+act+'"]');
  const reason=page.locator('.field-confirm textarea');
  assert.deepEqual(await card('job').locator('[data-wh-act]').allTextContents(),['Возврат']);
  await press(exception('job','returned'));
  assert.match(await page.locator('.field-confirm').innerText(),/УУЦБ-9907/);
  await reason.fill('  ');
  assert.ok(await page.locator('.field-confirm [value=ok]').isDisabled());
  await confirm('cancel');
  assert.equal((await read()).length,7);
  await press(exception('job','returned'));
  await reason.fill('  Бой  ');
  await confirm('ok');
  await exception('job','returned').waitFor({state:'detached'});
  assert.deepEqual((await read()).at(-1),['job','returned','Бой']);
  await page.evaluate(()=>{jobs.find(j=>j.id==='job').state='new';AlmalyViews.jobDetailCache={};draw('warehouse')});
  await press(exception('job','issue'));
  await reason.fill('Недостача');
  await page.evaluate(()=>jobs.find(j=>j.id==='job').document_version_id='different');
  await confirm('ok');
  assert.equal((await read()).length,8);
  await page.evaluate(()=>{jobs.find(j=>j.id==='job').document_version_id='doc';draw('warehouse')});
  await press(exception('job','issue'));
  await reason.fill('Недостача');
  await confirm('ok');
  await exception('job','issue').waitFor({state:'detached'});
  assert.deepEqual((await read()).at(-1),['job','issue','Недостача']);
  await press(card('job').locator('.field-open-card'));
  await press(detail.locator('[data-wh-act="cancelled"]'));
  await reason.fill('Повторная сборка');
  await confirm('ok');
  await exception('job','cancelled').waitFor({state:'detached'});
  assert.deepEqual((await read()).at(-1),['job','cancelled','Повторная сборка']);
  assert.equal((await read()).length,10);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  if(mobile)await press(page.locator('.pane.active .field-back'));
  await page.evaluate(()=>{
    const job=jobs.find(j=>j.id==='job');
    job.state='new';
    state.rawJobs=jobs;
    state.rawDocs[0].packs_text='—';
    window.parsed={total_packs:4};
    Api.req=async()=>({items:{job:{job_id:'job',cb_number:'УУЦБ-9907',parsed,files:[]}}});
    AlmalyViews.selectedJobId='job';
    AlmalyViews.jobDetailCache={};
  });
  await page.addScriptTag({content:source('unified/sources.js')});
  const tables=source('unified/tables.js');
  await page.addScriptTag({content:tables.slice(tables.indexOf('window.companyAssembly='))});
  await page.addScriptTag({content:source('unified/warehouse-upload.js')});
  await page.evaluate(()=>draw('warehouse'));
  await press(card('job').locator('.field-open-card'));
  await detail.locator('.wu-detail-box').waitFor();
  assert.match(await detail.innerText(),/VHF600501/);
  await page.evaluate(()=>{
    state.rawJobs=jobs.slice();
    window.parsed={total_packs:4,total_m2:7.2,total_weight_kg:144,formats:['60×60'],
      items:[{sku:'VHF600501',name:'BETON LIGHT',format:'60×60',packs:4}]};
    draw('warehouse');
  });
  await detail.locator('.wu-item-row').waitFor();
  assert.match(await detail.innerText(),/VHF600501/);
  assert.match(await detail.innerText(),/7,2 м²/);
  assert.match(await detail.innerText(),/144 кг/);
  assert.match(await detail.locator('.wu-item-row').innerText(),/4 уп/);
  assert.equal(await detail.locator('.detail-box:visible').count(),0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  if(mobile)await press(page.locator('.pane.active .field-back'));
  assert.match(await card('job').innerText(),/VHF600501/);
  assert.match(await card('job').innerText(),/BETON LIGHT/);
  await card('job').locator('.wu-card-strip .oc-sample img').evaluate(img=>img.decode());
  assert.equal(await card('job').locator('.field-cargo:visible').count(),0);
  const checkPalette = async section=>{
    for (const theme of ['light','dark']) {
      await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      assert.ok(await page.locator('.pane.active .wu-job-actions button:visible').evaluateAll(buttons=>
        !!buttons.length && buttons.every(b=>b.getBoundingClientRect().height>=40 && b.scrollWidth<=b.clientWidth+1)));
      if (process.env.WH_SHOTS) await page.screenshot({path:[process.env.WH_SHOTS,section,browser.browserType().name(),width,theme].join('-')+'.png'});
    }
  };
  await checkPalette('worker');
  await page.evaluate(()=>{
    Api.preview='worker';
    document.querySelector('[data-entity-id=job] [data-wh-act=issue]').click();
    delete Api.preview;
  });
  assert.equal(await page.locator('.field-confirm').count(),0);
  await page.evaluate(()=>{
    state.me.roles=['director'];
    state.tab='assembly';
    state.staff=[];
    state.warehouses=hooks.getWarehouses();
    state.orders=[{id:'order',number:1,itemsSummary:'—'}];
    state.rawJobs=jobs.filter(j=>j.id==='job');
    state.rawJobs[0].ship_on='2026-03-01';
    window.getCaps=()=>({tabs:['assembly']});
    window.channelLabel=()=>'Дилеры';
    document.getElementById('pane-warehouse').classList.remove('active');
    const pane=document.createElement('section');
    pane.id='pane-assembly';
    pane.className='pane active';
    document.querySelector('.main').append(pane);
    companyAssembly(pane);
  });
  const office=page.locator('#pane-assembly .oc-job[data-job-id=job]');
  await office.locator('.wu-card-items').waitFor();
  assert.match(await office.innerText(),/VHF600501/);
  assert.equal(await office.locator('.wu-source-summary:visible').count(),0);
  assert.deepEqual(await office.locator('[data-wh-act]').allTextContents(),['Отмена']);
  await checkPalette('office');
  await press(office.locator('[data-wh-act]'));
  await confirm('cancel');
  assert.equal((await read()).length,10);
  await page.evaluate(()=>{
    state.me.roles=['coordinator'];
    companyAssembly(document.getElementById('pane-assembly'));
  });
  assert.equal(await office.locator('[data-wh-act]').count(),0);
  assert.deepEqual(errors,[]);
  await page.close();
}

(async()=>{
  for(const engine of [chromium,webkit]){
    const browser = await engine.launch({executablePath:engine===chromium?process.env.CHROMIUM_PATH:process.env.WEBKIT_PATH});
    try {
      for(const width of [1440,390,360]){
        await check(browser,width);
        console.log('PASS',engine.name(),width);
      }
    } finally {await browser.close()}
  }
})().catch(err=>{console.error(err);process.exitCode=1});
