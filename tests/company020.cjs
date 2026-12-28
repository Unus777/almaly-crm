// Started only by tests/company020_ui.py with disposable credentials on stdin.
'use strict';
const assert = require('node:assert/strict');
const {randomBytes} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {chromium,webkit} = require('playwright');
const host = process.argv[2];
assert.match(host, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const access = JSON.parse(readFileSync(0, 'utf8'));
const accounts = ['director','operations','sales','sales2','tel','yunus','office','coordinator',
  'warehouse','warehouse2','courier','courier2','tver','lyublino','yauza'];
assert.deepEqual(Object.keys(access).sort(), [...accounts].sort());
const issues = [];
const rememberCookie = '__Host-almaly-crm';

async function checkRememberedSession(page) {
  const cookie = (await page.context().cookies()).find(c=>c.name===rememberCookie);
  assert.ok(cookie?.value && cookie.secure && cookie.httpOnly && cookie.path==='/' &&
    cookie.domain==='127.0.0.1' && cookie.expires>Date.now()/1000, 'Missing protected persistent cookie');
  // Compare in Node, keeping the HttpOnly value out of page scripts and assertion output.
  const storage = await page.evaluate(()=>JSON.stringify(localStorage));
  assert.ok(!storage.includes(cookie.value) && !storage.includes('almaly_crm_api_token'),
    'Session credentials leaked to localStorage');
}

async function reopen(page, authenticated) {
  const context = page.context();
  await page.close();
  const fresh = await context.newPage();
  await fresh.goto(host);
  if (authenticated) {
    await fresh.waitForFunction(()=>state.live && state.me?.board && !state.loading);
    await fresh.waitForSelector('#entry020',{state:'hidden',timeout:8000});
    assert.equal(await fresh.evaluate(()=>state.me.login),'yunus');
    assert.equal(await fresh.isVisible('#loginOverlay'),false);
    await checkRememberedSession(fresh);
  } else {
    await fresh.waitForSelector('#entry020.docked-login #lgUser');
    assert.equal(await fresh.evaluate(()=>!!state.live),false);
    assert.ok(!(await context.cookies()).some(c=>c.name===rememberCookie));
  }
  return fresh;
}

async function login(page, login) {
  await page.goto(host);
  assert.equal(await page.getAttribute('body','data-training'), '0');
  const animated = ['director','yunus'].includes(login);
  if(animated){
    await page.waitForSelector('#entry020.run .hero-logo-rig');
    assert.equal(await page.locator('#entry020 .let-top, #entry020 .let-bot').count(),13);
    assert.equal(await page.isVisible('#lgUser'),false);
  }else if(login==='operations'){
    await page.keyboard.press('Escape');
  }
  await page.waitForSelector('#entry020.docked-login #lgUser');
  assert.equal(await page.locator('#loginForm').count(),1);
  assert.equal(await page.isVisible('#almalySplash'),false);
  if(!animated)assert.equal(await page.locator('#entry020.instant').count(),1);
  await page.fill('#lgUser',login);
  await page.fill('#lgPass',access[login]);
  if(login==='yunus'){
    assert.equal(await page.isChecked('#loginForm #lgRemember'),false);
    await page.check('#loginForm #lgRemember');
  }
  await page.click('#lgSubmitBtn');
  await page.waitForSelector('#entry020.docked-login #pwChangeOverlay');
  const next = randomBytes(['director','lana'].includes(login)?6:24).toString('base64url');
  if(login==='director'){
    assert.match(await page.locator('#pwUserHint').innerText(),/8 символов/);
    await page.fill('#pwNew',next.slice(1));
    assert.ok(await page.locator('#pwNew').evaluate(input=>input.validity.tooShort));
  }
  await page.fill('#pwCur',access[login]);
  await page.fill('#pwNew',next);
  await page.fill('#pwNew2',next);
  await page.click('#pwSubmitBtn');
  await page.waitForFunction(() => state.live && state.me?.board && !state.loading);
  await page.waitForSelector('#sideNav [data-company]', {state:'attached'});
  if(animated){
    await page.waitForSelector('#entry020.arrival-glint');
    const delta=await page.evaluate(()=>{
      const pos=sel=>document.querySelector(sel).getBoundingClientRect();
      const a=pos('.hero-logo-rig'), b=pos(innerWidth<1024?'.entry-mobile-slot':'#brandReplayBtn .entry-mark');
      return Math.max(Math.abs(a.x-b.x), Math.abs(a.y-b.y), Math.abs(a.width-b.width));
    });
    assert.ok(delta<1,'Logo did not align to its destination');
  }
  await page.waitForSelector('#entry020',{state:'hidden'});
  assert.equal(await page.evaluate(() => state.me.login), login);
  assert.equal(await page.evaluate(() => state.me.must_change_password), false);
  if(login==='yunus')await checkRememberedSession(page);
  if(login==='director'||login==='yunus'){
    const profile=login==='director'?'#sideAccountBtn':'#mobAccountBtn';
    await page.click(profile);
    await page.evaluate(()=>window.AlmalyNotifications.refreshPushState());
    assert.equal(await page.locator('#apiUrl').count(),0);
    assert.equal(await page.locator('#changePwBtn').count(),1);
    await page.click('#changePwBtn');
    await page.fill('#vpwCur',next);
    await page.evaluate(()=>window.AlmalyNotifications.refreshPushState());
    await page.click('#modalBody .xbtn');
    assert.ok(await page.evaluate(()=>!document.querySelector('#vpwCur')?.value),'Password retained after closing form');
    await page.click(profile);
    await page.click('#changePwBtn');
    const updated=randomBytes(6).toString('base64url');
    await page.fill('#vpwCur',next);
    await page.fill('#vpwNew',updated);
    await page.fill('#vpwNew2',next);
    await page.click('#vpwSubmitBtn');
    await page.getByText('Пароли не совпадают',{exact:true}).waitFor();
    await page.fill('#vpwNew2',updated);
    const change=page.waitForResponse(r=>r.url()===host+'api/auth/change-password' && r.request().method()==='POST');
    await page.click('#vpwSubmitBtn');
    assert.equal((await change).status(),204);
    await page.locator('#modal').waitFor({state:'hidden'});
    assert.equal(await page.evaluate(async()=> (await Api.me()).login),login);
  }
}
async function nav(page, key) {
  const target=page.locator('#sideNav [data-company="' + key + '"]');
  if(!await target.isVisible() && await page.locator('#sideNav [data-more]').isVisible())await page.click('#sideNav [data-more]');
  await target.click();
  await page.waitForSelector('#pane-' + (key === 'clients' ? 'deals' : key) + '.active');
}
async function narrow(page) {
  await page.setViewportSize({width:390,height:844});
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.equal(overflow,0,'Horizontal overflow at 390px');
}
async function count(page, selector, expected) {
  await page.waitForFunction(([selector,n]) => document.querySelectorAll(selector).length === n, [selector,expected]);
}
async function cabinets(page, director) {
  await page.setViewportSize({width:1390,height:860});
  await nav(page,'staff');
  const pane = page.locator('#pane-staff.active');
  const actions = pane.locator('[data-cabinet]');
  await actions.first().waitFor();
  const currentPoints=!!process.env.TEST_CABINETS_ONLY;
  assert.equal(await actions.count(),(process.env.TEST_YUNUS_DIRECTOR?12:13)-(currentPoints?2:0));
  if(currentPoints)assert.doesNotMatch(await pane.innerText(),/Яуза|Люблино/i);
  assert.equal(await pane.locator('[data-admin-list]').count(),Number(director));
  assert.equal(await pane.locator('[onclick^=toggleStaffActive]').count(),0);
  const own = await page.evaluate(()=>state.me.id);
  const id = name => actions.filter({hasText:name}).first().getAttribute('data-cabinet');
  const driver = await id('Михаил'), office = await id('Марьям'), warehouse = await id('Нусрат');
  const other=await id('Нурид');
  assert.notEqual(other,warehouse);
  const root = page.locator('#cabinetView');
  const requests = [];
  const track = req => {
    const path = new URL(req.url()).pathname;
    if(path.startsWith('/api/')&&(req.frame().parentFrame()||req.headers()['x-crm-preview']))
      requests.push([req.method(),path,!!req.headers()['x-crm-preview']]);
  };
  page.on('request',track);
  try{
    await pane.locator('#coStaff').fill('мил');
    await page.locator('[data-cabinet]:visible').filter({hasText:'Эмиль'}).click();
    await root.getByText('Только просмотр').waitFor();
    const inside = page.frameLocator('#cabinetView iframe');
    await inside.locator('#pane-deals.active').waitFor();
    assert.equal(await inside.locator('#sideName').innerText(),'Эмиль');
    assert.equal(await inside.locator('#topPrimaryAct button:visible').count(),0);
    assert.equal(await inside.locator('#sideNav [data-company=staff]').count(),0);
    assert.equal(await inside.locator('body').evaluate(()=>state.rawClients.length),2);
    assert.ok(await inside.locator('body').evaluate(()=>Api.token==='read-only' && !state.me.login));
    const pick = root.locator('select');
    // Hold a real response from the first warehouse until the second one is visible.
    await page.evaluate(id=>{
      const send=window.fetch;
      window.fetch=async (path,options)=>{
        const reply=await send(path,options);
        if(path==='/api/company/board'&&options?.headers?.['X-CRM-Preview']===id){
          window.fetch=send;
          await new Promise(resolve=>window.releaseWarehouse=resolve);
        }
        return reply;
      };
    },warehouse);
    await pick.selectOption(warehouse);
    await page.waitForFunction(()=>typeof window.releaseWarehouse==='function');
    await pick.selectOption(other);
    await inside.locator('#pane-warehouse.active').waitFor();
    await page.evaluate(()=>{window.releaseWarehouse();delete window.releaseWarehouse});
    assert.equal(await inside.locator('body').evaluate(()=>state.me.id),other);
    // Both extras use the projected identity. A failed attachment must not remove the whole board.
    const extras = await inside.locator('body').evaluate(async () =>
      Promise.all(['/api/company/warehouse/upload-orders','/api/company/transfers/upload-meta']
        .map(async path=>(await fetch(path)).status)));
    assert.deepEqual(extras,[200,200]);
    const denyAttachment = revoked => page.evaluate(async revoked => {
      const current = document.querySelector('#cabinetView iframe');
      const send = window.fetch;
      const path='/api/company/warehouse/upload-files/00000000-0000-0000-0000-000000000000';
      window.fetch = (url,opts) => url===path || (revoked && url==='/api/company/access')
        ? Promise.resolve(Response.json({detail:'forbidden'},{status:403})) : send(url,opts);
      try { return (await current.readCabinet(path)).status; }
      finally { window.fetch=send; }
    },revoked);
    assert.equal(await denyAttachment(false),403);
    assert.equal(await root.locator('iframe').count(),1);
    assert.equal(await inside.locator('#toast').textContent(),'Файлы склада недоступны');
    assert.equal(await inside.locator('body').evaluate(()=>state.me.id),other);
    assert.equal(await denyAttachment(true),403);
    assert.equal(await root.locator('iframe').count(),0);
    await root.getByText('Просмотр недоступен.',{exact:false}).waitFor();
    await pick.selectOption(driver);
    await inside.locator('#pane-routes.active [data-id]').first().waitFor();
    assert.equal(await inside.locator('#sideName').innerText(),'Михаил');
    assert.ok(await inside.locator('body').evaluate(()=>state.me.board.rows.every(r=>r.driver==='Михаил')));
    await narrow(page);
    await inside.locator('#pane-routes [data-id]').first().click();
    await inside.locator('#modal.show .oc-heading').waitFor();
    assert.equal(await inside.locator('#modal .c26-controls button:enabled:visible').count(),0);
    assert.equal(await inside.locator('body').evaluate(async()=>{
      const reply=await fetch('/api/auth/logout',{method:'POST'});
      return reply.status;
    }),403);
    await inside.locator('#modal.show .xbtn').click();
    await inside.locator('#pane-routes [data-cs-tab=map]').click();
    const chart=inside.locator('#pane-map.active');
    await chart.locator('.zpin').first().click();
    await chart.locator('.cs-focus .cs-card').waitFor();
    assert.equal(await chart.locator('[data-cs-action],#atLocate,#atRoad024,a[href^="tel:"],[data-cs-route]').count(),0);
    await chart.locator('[data-cs-tab=today]').click();
    await inside.locator('#pane-routes.active').waitFor();
    await pick.selectOption(office);
    await inside.locator('#pane-dash.active').waitFor();
    // Order and task controls are inserted asynchronously after the initial render.
    const activeWrites=await inside.locator('body').evaluate(async body=>{
      const box=document.createElement('section');
      box.innerHTML='<div data-shipment-id="mock"><select onchange="if(this.value) assignShipmentCourier()"></select></div>'+
        '<label class="sub-row"><input type="checkbox" onchange="toggleSub()"></label>'+
        '<button data-tu-create></button><button data-tu-add-file></button><button data-wu-create></button>'+
        '<button data-wu-edit></button><button data-wu-card-handoff></button><button data-tu-open></button>'+
        '<button data-related="sale"></button><button data-pay-at="office"></button>'+
        '<button data-related="cash"></button><button data-pdf></button>';
      body.append(box);
      await Promise.resolve();
      const count=box.querySelectorAll('select:enabled,input:enabled,[data-related=sale]:enabled,[data-pay-at]:enabled,[data-wu-create]:enabled,[data-wu-edit]:enabled,[data-wu-card-handoff]:enabled,[data-tu-create]:enabled,[data-tu-add-file]:enabled').length;
      const reads=box.querySelectorAll('[data-related=cash]:enabled,[data-pdf]:enabled,[data-tu-open]:enabled').length;
      box.remove();
      return [count,reads];
    });
    assert.deepEqual(activeWrites,[0,3]);
    await inside.locator('#mobNav [data-more]').click();
    await inside.locator('#coMenu [data-company=dealerFeed]').click();
    await inside.locator('#pane-dealerFeed.active [data-id]').first().waitFor();
    assert.equal(await inside.locator('#sideName').innerText(),'Марьям');
    assert.equal(await inside.locator('body').evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.ok(await root.evaluate(el=>el.scrollWidth<=el.clientWidth));
    if(process.env.UI_TEST_SHOTS && director)
      await page.screenshot({path:process.env.UI_TEST_SHOTS+'/cabinet-phone.png'});
    await pick.selectOption(warehouse);
    await inside.locator('#pane-warehouse.active').waitFor();
    assert.equal(await inside.locator('#sideName').innerText(),'Нусрат');
    await root.locator('[data-end-view]').click();
    await root.waitFor({state:'hidden'});
    assert.equal(await page.locator('#cabinetView iframe').count(),0);
    assert.equal(await page.evaluate(()=>state.me.id),own);
    assert.equal(await pane.locator('#coStaff').inputValue(),'мил');
    assert.equal(await page.evaluate(async()=> (await Api.me()).id),own);
    assert.ok(requests.length>10);
    assert.deepEqual(requests.filter(([method,path,preview])=>method!=='GET'||!preview||/notifications|push|admin/.test(path)),[]);
  }finally{page.off('request',track)}
  await pane.locator('#coStaff').fill('');
  if(director&&process.env.UI_TEST_SHOTS)await page.screenshot({path:process.env.UI_TEST_SHOTS+'/staff-phone.png'});
  await page.setViewportSize({width:1390,height:860});
  if(director) {
    if(process.env.UI_TEST_SHOTS)await page.screenshot({path:process.env.UI_TEST_SHOTS+'/staff.png',animations:'disabled'});
    await pane.locator('[data-admin-list]').click();
    assert.ok(await pane.locator('[onclick^=toggleStaffActive]').count()>0);
    if(currentPoints)assert.doesNotMatch(await pane.innerText(),/Яуза|Люблино/i);
    await page.locator('[onclick="openStaffModal()"]:visible').first().click();
    const form=page.locator('#modal.show');
    const bookCodes=()=>form.locator('input[name="stCb"]').evaluateAll(els=>els.map(e=>e.value).sort());
    if(currentPoints)assert.deepEqual(await bookCodes(),['balashikha','office','tver']);
    const lead=form.locator('input[value="director"]');
    const assistant=form.locator('input[value="director_assistant"]');
    await assistant.check();
    await lead.check();
    assert.ok(!await assistant.isChecked());
    await assistant.check();
    assert.ok(!await lead.isChecked());
    assert.match(await form.innerText(),/Помощница генерального директора/);
    await narrow(page);
    assert.ok(await form.locator('#modalBody').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await form.locator('input[value="sales"]').uncheck();
    await form.locator('#stName').fill('Лана');
    await form.locator('#stLogin').fill('lana');
    access.lana=randomBytes(6).toString('base64url');
    await form.locator('#stPass').fill(access.lana);
    const creating=page.waitForResponse(r=>r.url()===host+'api/admin/staff'&&r.request().method()==='POST');
    await form.getByRole('button',{name:'Создать',exact:true}).click();
    assert.equal((await creating).status(),201);
    await form.waitFor({state:'hidden'});
    const row=pane.locator('.row-i').filter({hasText:'Лана'});
    assert.match(await row.innerText(),/Помощница генерального директора/);
    assert.match(await row.innerText(),/Все склады и кассы/);
    await row.getByRole('button',{name:'Изменить'}).click();
    if(currentPoints)assert.deepEqual(await bookCodes(),['balashikha','office','tver']);
    assert.ok(await assistant.isChecked());
    assert.ok(!await lead.isChecked());
    assert.equal(await form.locator('#stPass').inputValue(),'');
    await form.locator('.xbtn').click();
    const worker=await page.context().newPage();
    try {
      await worker.emulateMedia({reducedMotion:'reduce'});
      await narrow(worker);
      await login(worker,'lana');
      assert.ok(await worker.evaluate(()=>getCaps().isDirector && getCaps().canSeeStaff));
      assert.ok(await worker.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await worker.setViewportSize({width:1280,height:840});
      for (const selector of ['#sideSub','#topPresence span']) {
        const label=worker.locator(selector);
        assert.match(await label.textContent(),/Помощница/);
        assert.ok(await label.evaluate(el=>el.scrollWidth<=el.clientWidth+1),selector+' truncated');
      }
      await nav(worker,'staff');
      await worker.locator('#pane-staff [data-admin-list]').click();
      await worker.locator('#pane-staff .row-i').filter({hasText:'Лана'}).waitFor();
      if(process.env.UI_TEST_SHOTS)await worker.screenshot({path:process.env.UI_TEST_SHOTS+'/assistant.png'});
    } finally {delete access.lana; await worker.close()}
    await page.setViewportSize({width:1390,height:860});
    await pane.locator('[data-view-list]').click();
    await actions.first().waitFor();
  }
}
async function managers(page, director) {
  await nav(page,'managers');
  const pane = page.locator('#pane-managers');
  await pane.locator('.m20-row').first().waitFor();
  assert.deepEqual(await pane.locator('.m20-name b').allTextContents(), ['Эмиль','Чингиз']);
  if(director && process.env.UI_TEST_SHOTS) {
    await pane.screenshot({path:process.env.UI_TEST_SHOTS+'/management.png'});
  }
  const names = () => pane.locator('.m20-row > span:first-child b').allTextContents();
  assert.deepEqual(await names(),['Клиент Б','Клиент В']);
  await pane.locator('[data-code=sales]').click();
  await count(page,'.m20-row',1);
  assert.deepEqual(await names(),['Клиент А']);
  if (!director) return;
  await pane.locator('[data-code=sales2]').click();
  await count(page,'.m20-row',2);
  const input = pane.locator('input');
  await input.fill('кЛИенТ а');
  await pane.getByText('По вашему запросу ничего не найдено').waitFor();
  await input.fill('000002');
  await count(page,'.m20-row',1);
  assert.deepEqual(await names(),['Клиент Б']);
  const first = pane.locator('.m20-row').first();
  const client = await first.getAttribute('data-key');
  await first.click();
  await page.waitForSelector('#pane-deals.active .m20-strip');
  assert.equal(await page.evaluate(() => state.selectedClientId),client);
  await page.click('.m20-strip [data-code=sales2]');
  await page.waitForSelector('#pane-managers.active .m20-row');
  await pane.locator('[data-m-tab=delivery]').click();
  await pane.locator('[data-delivery-id]').click();
  await page.waitForSelector('#modal.show .oc-heading');
  await page.click('#modal .oc-facts summary');
  await page.waitForSelector('#modal.show .s20-fields');
  await page.click('#modal .xbtn');
  page.once('dialog',dialog=>dialog.accept());
  await pane.locator('[data-unlink="0"]').click();
  await pane.locator('[data-unlink="1"]').waitFor();
  page.once('dialog',dialog=>dialog.accept());
  await pane.locator('[data-unlink="1"]').click();
  await pane.locator('[data-unlink="0"]').waitFor();
  await pane.locator('[data-m-tab=activity]').click();
  await pane.getByText('Добавил сделку').waitFor();
  assert.equal(await pane.locator('.m20-row').count(),1,'Import must not create personal actions');
  await pane.locator('[data-m-tab=orders]').click();
  const order = await pane.locator('[data-m-order]').getAttribute('data-m-order');
  await first.click();
  await page.waitForSelector('#orderSheet.show');
  assert.equal(await page.evaluate(() => state.selectedOrderId),order);
  await page.locator('#orderSheet .xbtn').first().click();
  await page.waitForSelector('#orderSheet.show',{state:'hidden'});
  await narrow(page);
  await pane.locator('[data-m-tab=deals]').click();
  await pane.getByText('Переговоры').waitFor();
  const deal = await first.getAttribute('data-key');
  await first.click();
  await page.waitForSelector('#pane-deals.active');
  assert.equal(await page.evaluate(() => state.selectedDealId),deal);
}
async function marketplaces(page, shots=false) {
  await nav(page,'orders');
  const all = page.locator('#pane-orders.active [data-all-orders]');
  if(await all.locator('[data-filters]').isVisible())await all.locator('[data-filters]').click();
  await all.locator('[data-field=channel]').selectOption({label:'Ozon'});
  await all.locator('input').fill('тестовый адрес oz 01');
  assert.deepEqual(await all.locator('.s20-row b').allTextContents(),['OZ-01']);
  await all.locator('.s20-row').click();
  await page.locator('#modal.show').getByText('№ OZ-01').waitFor();
  await page.click('#modal .xbtn');
  if(!await all.locator('[data-reset]').isVisible())await all.locator('[data-filters]').click();
  await all.locator('[data-reset]').click();
  await page.reload();
  await page.waitForSelector('#pane-orders.active [data-all-orders] [data-id="OZ-01"]');
  assert.ok(await all.locator('[data-id="YM-01"]').isVisible());
  assert.equal(await all.locator('[data-id="DL-02"]').count(),0);
  const keys=await all.locator('article.oc-tile [data-id]').evaluateAll(els=>els.map(el=>el.dataset.id));
  assert.equal(new Set(keys).size,keys.length);
  assert.ok(keys.includes('YM-01')&&keys.includes('OZ-01'));
  if(shots&&process.env.UI_TEST_SHOTS){
    await page.locator('#entry020').waitFor({state:'hidden'});
    const initial=page.viewportSize();
    const mode=await page.evaluate(()=>document.documentElement.dataset.theme);
    for(const [width,theme] of [[1440,'dark'],[1280,'light'],[390,'dark'],[390,'light']]){
      await page.setViewportSize({width,height:width===390?844:900});
      await page.evaluate(t=>{document.documentElement.dataset.theme=t},theme);
      assert.equal(await all.locator('.oc-preview').count(),0);
      if(width===390)assert.ok((await all.locator('.oc-tile').first().boundingBox()).y<300);
      assert.ok(await all.locator('.oc-tile').evaluateAll(nodes=>nodes.every(el=>el.scrollWidth<=el.clientWidth+1&&el.getBoundingClientRect().right<=innerWidth+1)));
      await page.screenshot({path:process.env.UI_TEST_SHOTS+'/orders-'+width+'-'+theme+'.png',animations:'disabled'});
    }
    await page.evaluate(t=>{document.documentElement.dataset.theme=t},mode);
    await page.setViewportSize(initial);
  }
  if(await all.locator('[data-internal]').count()){
    await all.locator('[data-internal]').first().click();
    await page.waitForSelector('#orderSheet.show');
    await page.click('#orderSheet .xbtn');
    await page.locator('#pane-orders .co-order-mode button').last().click();
    await page.waitForSelector('#ordSearch-all');
    await page.locator('#pane-orders .co-order-mode button').first().click();
    await all.locator('[data-id="OZ-01"]').waitFor();
  }
  await nav(page,'ozonFeed');
  assert.equal(await page.locator('.pane.active .s20-row b').innerText(),'OZ-01');
  await nav(page,'yandex');
  const pane = page.locator('#pane-yandex');
  const ids = async (...values) => assert.deepEqual((await pane.locator('.s20-row b').allTextContents()).sort(),values);
  await ids('YM-01','YM-02','YM-03');
  const mode = pane.locator('[data-field=mode]');
  if(await pane.locator('[data-filters]').isVisible())await pane.locator('[data-filters]').click();
  await mode.selectOption('active');
  await ids('YM-01','YM-03');
  await mode.selectOption('free');
  await ids('YM-03');
  for(const key of ['check','pdf']){
    await mode.selectOption(key);
    await ids('YM-01');
  }
  await pane.locator('[data-field=driver]').selectOption('Михаил');
  await ids();
  await mode.selectOption('all');
  await ids('YM-02');
  await pane.locator('[data-reset]').click();
  await ids('YM-01','YM-02','YM-03');
  await pane.locator('input').fill('цб-111');
  await ids('YM-01');
  await narrow(page);
  if(process.env.UI_TEST_SHOTS) await page.screenshot({path:process.env.UI_TEST_SHOTS+'/phone.png'});
  await pane.locator('.s20-row').click();
  const modal = page.locator('#modal.show');
  await modal.getByText('№ YM-01').waitFor();
  // The drawer keeps the marketplace read-only notice under order facts.
  const facts=modal.locator('details.oc-facts');
  if(await facts.count() && !await facts.evaluate(el=>el.open))await facts.locator('summary').click();
  assert.match(await modal.innerText(),/Только чтение/);
  assert.match(await modal.innerText(),/Тестовый адрес YM-01/);
  assert.equal(await modal.locator('button[data-pdf]').count(),1);
  assert.equal(await modal.locator('input,textarea,select').count(),0);
  await modal.locator('.xbtn').click();
  await page.click('#quickSections [data-company=ozonFeed]');
  await page.waitForSelector('#pane-ozonFeed.active .s20-row');
  await page.click('#quickSections [data-company=yandex]');
  await page.waitForSelector('#pane-yandex.active .s20-row');
  await ids('YM-01');
  if(!await pane.locator('[data-reset]').isVisible())await pane.locator('[data-filters]').click();
  await pane.locator('[data-reset]').click();
  await ids('YM-01','YM-02','YM-03');
}
async function check(page, user) {
  const tabs = await page.locator('#sideNav [data-company]').evaluateAll(btns=>btns.map(b=>b.dataset.company));
  if(user==='yunus' && process.env.TEST_YUNUS_DIRECTOR){
    for (const key of ['managers','orders','ozonFeed','yandex','dealerFeed','avito','portal','map','assembly','moves','dash','journal','staff']){
      assert.ok(tabs.includes(key), 'missing director tab '+key);
    }
    assert.equal(await page.evaluate(()=>state.me.board.profile),'director');
    await marketplaces(page);
    await page.setViewportSize({width:1390,height:860});
    await managers(page,false);
    await nav(page,'orders');
    await page.click('#topPrimaryAct button');
    await page.waitForSelector('#modal.show #noChan');
    const choices=await page.locator('#noChan option').allTextContents();
    for(const ch of ['Дилер','Авито','Ozon','Яндекс Маркет'])assert.ok(choices.includes(ch),ch);
    return;
  }
  const lead = ['director','operations'].includes(user);
  const dealers = lead || ['office','coordinator'].includes(user);
  if(user==='coordinator'){
    await page.setViewportSize({width:375,height:812});
    const height=await page.evaluate(()=>{
      const fixture=document.createElement('section'),current=AlmalyViews.coordQueue;
      fixture.style.width='340px';
      fixture.innerHTML=AlmalyViews.buildCoordinatorQueuesHtml({handoffs:[],orders:[{
        id:'long',client:'Тест',number:'12',warehouses:[],docs:[],picks:[],shipments:[],
        itemsSummary:'Плитка 60×120 · 3 уп. '.repeat(60),amount:5000
      }]});
      AlmalyViews.coordQueue=current;
      document.body.append(fixture);
      const height=fixture.querySelector('.ocard-main span').offsetHeight;
      fixture.remove();
      return height;
    });
    assert.ok(height>0&&height<65,'coordinator item preview height '+height);
    await page.setViewportSize({width:1390,height:860});
  }
  assert.equal(tabs.includes('staff'),lead);
  assert.equal(tabs.includes('managers'),lead);
  assert.equal(tabs.includes('dealerFeed'),dealers);
  assert.equal(tabs.includes('portal'),dealers);
  for (const key of ['ozonFeed','yandex']) assert.equal(tabs.includes(key), lead || user==='yunus');
  if (lead) {
    await cabinets(page,user==='director');
    assert.ok(tabs.includes('freeOrders'));
    await nav(page,'freeOrders');
    await page.locator('#pane-freeOrders.active .s20-bar').waitFor();
    assert.equal(await page.locator('#pane-freeOrders .oc-tile [data-id="OZ-01"]').count(),0);
    await marketplaces(page,user==='director');
    await page.setViewportSize({width:1390,height:860});
    await managers(page,user==='director');
    if(user==='director'){
      await page.setViewportSize({width:1390,height:860});
      await nav(page,'dispatch');
      const dispatch = page.frameLocator('#pane-dispatch iframe');
      await dispatch.locator('#dispatchSource').selectOption({label:'Яндекс Маркет'});
      await dispatch.locator('#find').fill('YM-01');
      await dispatch.locator('[data-card]').first().click();
      await page.waitForSelector('#modal.show [data-location]');
      await page.click('#modal [data-location]');
      await page.waitForSelector('#atMapHost .zpin[data-pin="ext-YM-01"]');
      await page.click('#atReset');
      await page.selectOption('#atChannel',{label:'Яндекс Маркет'});
      await count(page,'#atMapHost .zpin',1);
      await page.click('#atMapHost .zpin[data-pin="ext-YM-01"]');
      await page.click('#atCard .btn');
      await page.locator('#modal.show').getByText('№ YM-01').waitFor();
      await page.click('#modal .xbtn');
    }
    return;
  }
  const numbers = await page.evaluate(()=>state.me.board.rows.map(r=>r.number).sort());
  if (user==='yunus') {
    assert.deepEqual(numbers,['OZ-01','YM-01','YM-02','YM-03']);
    await marketplaces(page);
    await page.setViewportSize({width:1390,height:860});
    await nav(page,'orders');
    await page.click('#topPrimaryAct button');
    await page.waitForSelector('#modal.show #noChan');
    assert.deepEqual(await page.locator('#noChan option').allTextContents(),['Ozon','Яндекс Маркет']);
    await page.selectOption('#noChan','Яндекс Маркет');
    await page.fill('#noItemsWrap [data-f=sku]','YM-SKU');
    await page.fill('#noItemsWrap [data-f=qty]','2');
    await page.uncheck('#noCreateShip');
    await page.click('#noSaveBtn');
    await page.waitForSelector('#modal.show',{state:'hidden'});
    await page.waitForFunction(()=>state.orders.some(o=>o.channel==='Яндекс Маркет'&&o.amount===null));
    assert.equal(await page.evaluate(()=>state.tab),'orders');
  } else if (dealers) {
    assert.deepEqual(numbers,['DL-01','DL-02']);
    for (const [tab,order] of [['dealerFeed','DL-01'],['portal','DL-02']]){
      await nav(page,tab);
      assert.equal(await page.locator('.pane.active .s20-row b').innerText(),order);
    }
  } else if (user.startsWith('courier')) {
    assert.deepEqual(numbers,user==='courier'?['OZ-01','YM-01']:['DL-01','YM-02']);
    await nav(page,'routes');
    const stops=()=>page.locator('#pane-routes .cs-card .cs-ref b').allTextContents();
    assert.equal(await page.locator('#sideNav [data-company=courier]').count(),0);
    if(user==='courier2')assert.deepEqual(await stops(),['DL-01']);
    await page.click('#pane-routes [data-cs-tab=all]');
    const active=await stops();
    assert.deepEqual(active.slice().sort(),user==='courier2'?['DL-01']:numbers);
    await page.click('#pane-routes [data-cs-tab=history]');
    assert.deepEqual((await stops()).concat(active).sort(),numbers);
    await page.click('#pane-routes [data-cs-tab=today]');
    await narrow(page);
    if(user==='courier2'){
      await page.setViewportSize({width:360,height:800});
      await page.locator('#pane-routes .cs-head').filter({hasText:'DL-01'}).click();
      const card=page.locator('#modal.show');
      await card.locator('[data-c26=accept]').click();
      await card.locator('[data-c26=agree]').waitFor();
      assert.equal(await card.getByText('В Доставке',{exact:true}).count(),1);
      assert.equal(await card.locator('a[href^="tel:"]').first().getAttribute('href'),'tel:+79990000002');
      await card.locator('[data-c26=note]').click();
      await card.locator('textarea').fill('Вход со двора');
      await card.locator('[data-save26]').click();
      await card.getByText('Вход со двора',{exact:true}).waitFor();
      assert.ok(await card.locator('[data-location]').isVisible());
      assert.ok(await card.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
      await card.locator('.xbtn').click();
      await page.evaluate(async()=>{
        const id=state.me.board.rows.find(r=>r.number==='DL-01').id;
        await AlmalyNotifications.navigateToNotice({kind:'courier.assigned',entity_id:id,link_tab:'routes'});
      });
      await card.locator('[data-c26=agree]').waitFor();
      assert.ok(await page.evaluate(async()=>!!(await navigator.serviceWorker.getRegistration('/'))));
      if(process.env.TEST_ONLY_026) await page.screenshot({path:process.env.TEST_ONLY_026});
      await card.locator('.xbtn').click();
    }
  } else {
    assert.deepEqual(numbers,[]);
    if (user.startsWith('sales')) {
      await nav(page,'clients');
      const mine=user==='sales'?['Клиент А']:['Клиент Б','Клиент В'];
      assert.deepEqual(await page.evaluate(()=>state.clients.map(c=>c.name).sort()),mine);
      const text=await page.locator('#pane-deals').innerText();
      assert.ok(mine.every(name=>text.includes(name)));
      assert.ok(!text.includes(user==='sales'?'Клиент Б':'Клиент А'));
      assert.equal(await page.locator('.m20-person').count(),0);
    }
    if(user==='tel'){
      assert.ok(tabs.includes('avito'));
      await nav(page,'avito');
      assert.deepEqual(await page.evaluate(()=>state.me.channels),['Авито']);
    }
    if(user.startsWith('warehouse')) {
      await nav(page,user==='warehouse'?'shiplog':'stock');
      assert.ok((await page.locator('.pane.active tbody tr').count())>0);
    }
  }
  const book={office:'Офис',tel:'Балашиха',tver:'Тверь',yauza:'Яуза',lyublino:'Люблино'}[user];
  assert.equal(tabs.includes('journal'),Boolean(book));
  if (book) {
    await nav(page,'journal');
    assert.deepEqual(await page.locator('.pane.active [data-field=branch] option').allTextContents(),[book]);
    assert.match(await page.locator('.pane.active tbody').innerText(),/Продажа/);
  }
}
async function run(){
  const previewOnly=process.env.TEST_CABINETS_ONLY;
  const browser=previewOnly==='webkit'?await webkit.launch():await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    for(const user of previewOnly ? ['director','operations'] : process.env.TEST_ONLY_026 ? ['courier2'] : accounts){
      const reducedMotion = ['director','operations','yunus'].includes(user)?'no-preference':'reduce';
      const context=await browser.newContext({viewport:{width:1390,height:860},serviceWorkers:user==='courier2'?'allow':'block',reducedMotion});
      context.setDefaultTimeout(5000);
      context.on('page',p=>p.on('pageerror',err=>issues.push(user+' '+err.message)));
      context.on('response',resp=>{
        if(resp.status()>=400)issues.push(user+' '+resp.status()+' '+new URL(resp.url()).pathname);
      });
      // These tests never need a document download or a non-local connection.
      await context.route('**/*',route=>{
        const url=route.request().url();
        if(url.startsWith(host)&&!url.startsWith(host+'api/company/documents/'))return route.continue();
        // Simulate unavailable MapLibre CDN. Never send coordinates or access the network.
        if(/^https:\/\/unpkg\.com\/maplibre-gl@5\.24\.0\/dist\/maplibre-gl\.(css|js)$/.test(url))return route.abort();
        issues.push(user+' unexpected request blocked '+new URL(url).origin);
        return route.abort();
      });
      try {
        let page=await context.newPage();
        if(user==='yunus')await page.setViewportSize({width:390,height:860});
        try { await login(page,user); } catch (error) { throw Error('Login or password form failure at '+error.stack.split('\n').filter(l=>l.includes('company020.cjs:')).join(' ')); }
        if(previewOnly){
          await cabinets(page,user==='director');
          console.log('OK preview',user);
          continue;
        }
        if(user==='yunus'){
          await checkRememberedSession(page);
          page=await reopen(page,true);
        }
        await check(page,user);
        if(user==='yunus'){
          if(process.env.TEST_YUNUS_DIRECTOR)await page.click('#modal.show .xbtn');
          await page.click('#sideAccountBtn');
          await page.click('#logoutBtn');
          await page.waitForSelector('#entry020.docked-login #lgUser');
          await reopen(page,false);
        }
        if(user==='director'){
          await page.click('#atBack');
          await page.reload();
          await page.waitForSelector('#entry020.entered-crm',{state:'attached'});
          await page.waitForSelector('#entry020',{state:'hidden'});
          await page.waitForFunction(()=>state.live && !state.loading && document.querySelector('#entry020.entered-crm'));
          assert.equal(await page.isVisible('#loginOverlay'),false);
          await page.click('#sideAccountBtn');
          await page.click('#logoutBtn');
          await page.waitForSelector('#entry020.docked-login #lgUser');
        }
        console.log('OK',user);
      } catch (error) {
        issues.push(user+' '+error.stack);
      } finally {
        await context.close();
      }
    }
  } finally { await browser.close(); }
  assert.deepEqual(issues,[]);
  if(!previewOnly)console.log(process.env.TEST_ONLY_026?'026 · phone and push passed':'020 · 15 first logins, scoped feeds, CRM links, desktop and mobile passed');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
